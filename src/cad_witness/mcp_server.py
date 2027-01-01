"""Thin stdio MCP wrapper around CAD Witness verification.

This module only adapts MCP tool/resource calls to the existing
``cad_witness.engine.verify_step`` API and report fields. It does not
re-implement verification checks, change verdict semantics, or edit STEP files.

stdout is reserved for JSON-RPC traffic. Diagnostics and worker output stay on
stderr or are captured by the existing worker runner.
"""

import hashlib
import json
import math
import sys
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, WithJsonSchema

from . import __version__
from .cli import _output_aliases_input, _write_report_atomic
from .constants import (
    DEFAULT_WORKER_TIMEOUT_S,
    SPEC_SCHEMA_VERSION,
    VERDICT_TO_EXIT_CODE,
    CheckStatus,
    ExitCode,
)
from .engine import verify_step as engine_verify_step
from .privacy import redact_local_text
from .report_schema import (
    FiveChecks,
    MeasurementItem,
    VerificationReport,
    format_text_summary,
    serialize_report_json,
)
from .spec_schema import export_spec_json_schema

# Concurrent tool calls are serialized here: one verification runs at a time.
# The engine already isolates workers per call in fresh subprocesses; this lock
# keeps overlapping calls from competing for the same process resources and
# avoids sharing any BatchWorkers instance across requests.
_VERIFY_LOCK = threading.Lock()

_MAX_WORKER_TIMEOUT_S = 86400.0

_INSTALL_HINT = (
    "cad-witness-mcp requires the optional MCP dependency (mcp>=2.4.1,<2.5). "
    'Install it with: pip install "cad-witness[mcp]"'
)

_VERIFY_STEP_DESCRIPTION = """
Verify a delivered STEP model against a CAD Witness v0.1 engineering specification and return a structured verdict.

Inputs:
- Provide exactly one of spec_path or spec_json. If both are supplied or both are omitted,
  the tool returns a structured INPUT_ERROR result.
- step_path, spec_path, and report_output_path accept Windows or POSIX paths.
  Relative paths are resolved against the MCP server process's current working directory;
  absolute paths are recommended.
- spec_json is an inline specification object staged as a temporary inline-spec.json file
  through the same validation path; its SHA-256 is computed from those staged bytes.
- worker_timeout_s must be finite, greater than 0, and at most 86400 seconds.
- report_output_path is optional. When omitted, no report file is written.
  When supplied, the canonical report is written atomically and must not alias a STEP or
  specification input path. If the report cannot be written, the result reports an input
  error and states that the report was not written.

Result semantics:
- PASS proves the five base checks (dimensions, hole_positions, hole_diameters, topology,
  solid_validity) under the explicit tolerances in the supplied specification.
  Geometry omitted from the specification is not verified, and unsupported geometry or
  checks never count as PASS.
- completeness is the sixth check slot. With the default completeness="open" spec field,
  completeness is not_verified and the verdict uses only the five base checks. With
  completeness="closed", completeness also gates PASS by accounting every observed surface
  against the derivable specification; a FAIL there dominates an UNSUPPORTED base check.
  Completeness is single-source: it uses only Worker B (brep-witness-bench / cadquery-ocp).
- Call this tool before delivery, apply repairs from repair_hints to the model, and call
  verify_step again to re-verify.
- CAD Witness only verifies the delivered STEP file; it does not edit STEP geometry.
- PASS, FAIL, UNSUPPORTED, INPUT_ERROR, and INTERNAL_ERROR are returned as normal structured
  tool results with verdict and exit_code fields. isError is reserved for protocol or
  program errors; a geometric FAIL or UNSUPPORTED result is not a protocol error.

Output:
- Structured content contains verdict, exit_code, summary_text, checks, failures, unsupported,
  unverified_items, errors, inputs, repair_hints, and (when include_full_report is true)
  full_report.
- The text channel contains a short human-readable summary.
- include_full_report defaults to false to avoid sending the large full report into agent context.
""".strip()

_CAPABILITIES_DESCRIPTION = (
    "Return the CAD Witness MCP wrapper version, the six check slots (five base checks plus completeness), "
    "verdict-to-exit-code mapping, known limitations, and the specification schema version."
)

_CHECK_CAPABILITIES: tuple[tuple[str, str], ...] = (
    (
        "dimensions",
        "Outer envelope or circular-flange outer diameter, and part thickness.",
    ),
    (
        "hole_positions",
        "Hole count and XY positions, opening side, blind and counterbore depths, and countersink included angle.",
    ),
    (
        "hole_diameters",
        "Individual hole diameters, including recessed pilot and outer diameters.",
    ),
    (
        "topology",
        "Solid count, shell closure, free shells/orphan faces, and optional declared face/edge counts.",
    ),
    (
        "solid_validity",
        "OCCT B-Rep validity, strictly positive volume, and closed shells.",
    ),
    (
        "completeness",
        "Optional closed-world surface accounting from the Worker B surface manifest; spec completeness=open "
        "(default) records not_verified, completeness=closed adds the check to the verdict.",
    ),
)

_CAPABILITY_LIMITATIONS: tuple[str, ...] = (
    "PASS covers only the declared checks under the explicit coordinate system and tolerances; "
    "in the default completeness=open mode the sixth check is not_verified and PASS covers only the "
    "five base checks, while completeness=closed also requires the completeness check to pass. "
    "Design correctness, strength, manufacturability, assembly fit, GD&T compliance, and native CAD "
    "editability are outside scope.",
    "The completeness check is single-source: it reads only the Worker B (brep-witness-bench / cadquery-ocp) "
    "surface manifest; Worker A cannot expose the full face list. closed mode is UNSUPPORTED when derivation, "
    "the manifest, or unambiguous assignment is unavailable.",
    "Supported holes are restricted to the ±Z axis within the angular tolerance; side or angled holes are UNSUPPORTED.",
    "Both observation pipelines use the Open CASCADE (OCCT) kernel family in separate subprocesses; "
    "this is cross-pipeline corroboration, not two independent geometry kernels.",
    "Cold start takes seconds because the first verification launches isolated worker subprocesses; "
    "later calls in the same server process reuse in-process imports but still launch fresh workers.",
    "UNSUPPORTED never equals PASS.",
)

VerdictLiteral = Literal["PASS", "FAIL", "UNSUPPORTED", "INPUT_ERROR", "INTERNAL_ERROR"]
StatusLiteral = Literal["pass", "fail", "unsupported", "not_verified", "not_run"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CheckSummary(_Model):
    name: str
    status: StatusLiteral
    summary: str


class FailureInfo(_Model):
    check: str
    item_id: str | None = None
    issue_kind: str | None = None
    summary: str


class UnsupportedInfo(_Model):
    check: str
    item_id: str | None = None
    reason: str


class ErrorInfo(_Model):
    code: str
    message: str
    field: str | None = None


class InputInfo(_Model):
    step_file: str | None = None
    spec_file: str | None = None
    step_sha256: str | None = None
    spec_sha256: str | None = None


class RepairHint(_Model):
    check: str
    item_id: str | None = None
    expected: Any = None
    actual: Any = None
    delta_x_mm: float | None = None
    delta_y_mm: float | None = None
    radial_delta_mm: float | None = None
    delta_depth_mm: float | None = None
    delta_angle_deg: float | None = None
    delta_mm: float | None = None
    delta_outer_diameter_mm: float | None = None
    expected_outer_diameter_mm: float | None = None
    actual_outer_diameter_mm: float | None = None
    outer_diameter_tolerance_mm: float | None = None
    delta: int | float | None = None
    tolerance: int | float | None = None
    hint: str | None = None


class VerifyStepOutput(_Model):
    verdict: VerdictLiteral
    exit_code: int
    summary_text: str
    checks: list[CheckSummary]
    failures: list[FailureInfo]
    unsupported: list[UnsupportedInfo]
    unverified_items: list[str]
    errors: list[ErrorInfo]
    inputs: InputInfo
    repair_hints: list[RepairHint]
    full_report: dict[str, Any] | None = None


class CapabilityCheck(_Model):
    name: str
    description: str


class CapabilitiesOutput(_Model):
    tool_version: str
    spec_schema_version: str
    checks: list[CapabilityCheck]
    verdict_to_exit_code: dict[str, int]
    limitations: list[str]


def _status_value(status: CheckStatus | str) -> str:
    return status.value if isinstance(status, CheckStatus) else str(status)


def _safe_text(value: str | None) -> str | None:
    return redact_local_text(value)


def _check_entries(checks: FiveChecks) -> tuple[tuple[str, Any], ...]:
    return (
        ("dimensions", checks.dimensions),
        ("hole_positions", checks.hole_positions),
        ("hole_diameters", checks.hole_diameters),
        ("topology", checks.topology),
        ("solid_validity", checks.solid_validity),
        ("completeness", checks.completeness),
    )


def _one_line_check_summary(check: Any) -> str:
    reason = _safe_text(check.reason)
    if reason:
        return reason
    status = _status_value(check.status)
    if status == "pass":
        return "all required items passed"
    if status == "fail":
        return "one or more items failed"
    if status == "unsupported":
        return "unsupported; no passing verdict was issued"
    if status == "not_run":
        return "not run"
    return "not verified"


def _check_summaries(checks: FiveChecks) -> list[CheckSummary]:
    return [
        CheckSummary(name=name, status=_status_value(check.status), summary=_one_line_check_summary(check))
        for name, check in _check_entries(checks)
    ]


def _measurement_failure_summary(item: MeasurementItem) -> str:
    detail = _safe_text(item.detail)
    return detail or f"{item.name} failed"


def _build_failures(report: VerificationReport) -> list[FailureInfo]:
    failures: list[FailureInfo] = []
    checks = report.checks
    for check_name, check in _check_entries(checks):
        if check_name in {"hole_positions", "hole_diameters"}:
            for hole in check.holes:
                if hole.status == CheckStatus.FAIL:
                    summary = _safe_text(getattr(hole, "repair_hint", None)) or (
                        f"{hole.hole_id}: {getattr(hole, 'issue_kind', None) or 'failed'}"
                    )
                    failures.append(FailureInfo(
                        check=check_name,
                        item_id=hole.hole_id,
                        issue_kind=getattr(hole, "issue_kind", None),
                        summary=summary,
                    ))
        elif check_name == "completeness":
            if check.status == CheckStatus.FAIL:
                for group in check.unaccounted_groups:
                    failures.append(FailureInfo(
                        check=check_name,
                        item_id=f"group_{group.group_index}",
                        issue_kind="unaccounted_surface",
                        summary=(
                            f"{group.surface_type} surface area {group.area_mm2:g} mm^2 is unaccounted"
                        ),
                    ))
                for interval in check.intervals:
                    if interval.status == CheckStatus.FAIL:
                        failures.append(FailureInfo(
                            check=check_name,
                            item_id=interval.name,
                            issue_kind="outside_interval",
                            summary=f"{interval.name} measurement is outside the conservative interval",
                        ))
                if not check.unaccounted_groups and not any(
                    interval.status == CheckStatus.FAIL for interval in check.intervals
                ):
                    failures.append(FailureInfo(
                        check=check_name, item_id=None, issue_kind="unaccounted_surface",
                        summary=_safe_text(check.reason) or "completeness failed",
                    ))
        else:
            for item in check.items:
                if item.status == CheckStatus.FAIL:
                    failures.append(FailureInfo(
                        check=check_name,
                        item_id=item.name,
                        issue_kind=None,
                        summary=_measurement_failure_summary(item),
                    ))
        if check_name == "hole_positions":
            for extra in check.extra_holes:
                failures.append(FailureInfo(
                    check="hole_positions",
                    item_id=None,
                    issue_kind="extra_hole",
                    summary=_safe_text(extra.detail) or "unexpected extra hole",
                ))
    return failures


def _build_unsupported(report: VerificationReport) -> list[UnsupportedInfo]:
    entries: list[UnsupportedInfo] = []
    for check_name, check in _check_entries(report.checks):
        item_entries: list[UnsupportedInfo] = []
        if check_name in {"hole_positions", "hole_diameters"}:
            for hole in check.holes:
                if hole.status == CheckStatus.UNSUPPORTED:
                    reason = (
                        _safe_text(getattr(hole, "repair_hint", None))
                        or getattr(hole, "issue_kind", None)
                        or _safe_text(check.reason)
                        or "unsupported"
                    )
                    item_entries.append(UnsupportedInfo(
                        check=check_name,
                        item_id=hole.hole_id,
                        reason=reason,
                    ))
        elif check_name != "completeness":
            for item in check.items:
                if item.status == CheckStatus.UNSUPPORTED:
                    reason = _safe_text(item.detail) or _safe_text(check.reason) or "unsupported"
                    item_entries.append(UnsupportedInfo(
                        check=check_name,
                        item_id=item.name,
                        reason=reason,
                    ))
        if item_entries:
            entries.extend(item_entries)
        elif _status_value(check.status) == "unsupported":
            reason = (
                _safe_text(getattr(check, "ambiguity_detail", None))
                or _safe_text(check.reason)
                or "unsupported"
            )
            entries.append(UnsupportedInfo(check=check_name, item_id=None, reason=reason))
    return entries


def _build_repair_hints(report: VerificationReport) -> list[RepairHint]:
    hints: list[RepairHint] = []
    for hole in report.checks.hole_positions.holes:
        if hole.status != CheckStatus.FAIL:
            continue
        issue = hole.issue_kind
        if issue == "depth":
            expected, actual, tolerance = (
                hole.expected_depth_mm,
                hole.actual_depth_mm,
                hole.depth_tolerance_mm,
            )
        elif issue == "angle":
            expected, actual, tolerance = (
                hole.expected_angle_deg,
                hole.actual_angle_deg,
                hole.angle_tolerance_deg,
            )
        elif issue == "opening":
            expected, actual, tolerance = hole.expected_opening, hole.actual_opening, None
        elif issue == "kind":
            expected, actual, tolerance = hole.kind, None, None
        else:
            expected, actual, tolerance = (
                hole.expected_xy_mm,
                hole.actual_xy_mm,
                hole.position_tolerance_mm,
            )
        hints.append(RepairHint(
            check="hole_positions",
            item_id=hole.hole_id,
            expected=expected,
            actual=actual,
            delta_x_mm=hole.delta_x_mm,
            delta_y_mm=hole.delta_y_mm,
            radial_delta_mm=hole.radial_delta_mm,
            delta_depth_mm=hole.delta_depth_mm,
            delta_angle_deg=hole.delta_angle_deg,
            tolerance=tolerance,
            hint=_safe_text(hole.repair_hint),
        ))

    for hole in report.checks.hole_diameters.holes:
        if hole.status != CheckStatus.FAIL:
            continue
        hints.append(RepairHint(
            check="hole_diameters",
            item_id=hole.hole_id,
            expected=hole.expected_mm,
            actual=hole.actual_mm,
            delta_mm=hole.delta_mm,
            delta_outer_diameter_mm=hole.delta_outer_diameter_mm,
            expected_outer_diameter_mm=hole.expected_outer_diameter_mm,
            actual_outer_diameter_mm=hole.actual_outer_diameter_mm,
            outer_diameter_tolerance_mm=hole.outer_diameter_tolerance_mm,
            tolerance=hole.tolerance_mm,
            hint=_safe_text(hole.repair_hint),
        ))

    for check_name in ("dimensions", "topology", "solid_validity"):
        check = getattr(report.checks, check_name)
        for item in check.items:
            if item.status != CheckStatus.FAIL:
                continue
            hints.append(RepairHint(
                check=check_name,
                item_id=item.name,
                expected=item.expected,
                actual=item.actual,
                delta=item.delta,
                tolerance=item.tolerance,
                hint=_safe_text(item.detail),
            ))

    for extra in report.checks.hole_positions.extra_holes:
        hints.append(RepairHint(
            check="hole_positions",
            item_id=None,
            expected=None,
            actual=extra.actual_xy_mm,
            hint=_safe_text(extra.detail),
        ))
    return hints


def _build_errors(report: VerificationReport) -> list[ErrorInfo]:
    return [
        ErrorInfo(
            code=entry.code,
            message=_safe_text(entry.message) or entry.message,
            field=_safe_text(entry.field) if entry.field else None,
        )
        for entry in report.errors
    ]


def _inputs_from_report(report: VerificationReport) -> InputInfo:
    return InputInfo(
        step_file=report.inputs.step_file or None,
        spec_file=report.inputs.spec_file or None,
        step_sha256=report.inputs.step_sha256,
        spec_sha256=report.inputs.spec_sha256,
    )


def _output_from_report(
    report: VerificationReport,
    *,
    full_report: dict[str, Any] | None = None,
) -> VerifyStepOutput:
    return VerifyStepOutput(
        verdict=report.verdict.value,
        exit_code=int(report.exit_code),
        summary_text=report.summary_text or format_text_summary(report),
        checks=_check_summaries(report.checks),
        failures=_build_failures(report),
        unsupported=_build_unsupported(report),
        unverified_items=list(report.unverified_items),
        errors=_build_errors(report),
        inputs=_inputs_from_report(report),
        repair_hints=_build_repair_hints(report),
        full_report=full_report,
    )


def _safe_name(value: Any) -> str | None:
    if not isinstance(value, (str, Path)) or not str(value):
        return None
    try:
        return Path(value).name or None
    except (TypeError, ValueError):
        return None


def _best_effort_file_sha256(value: Any) -> str | None:
    if not isinstance(value, (str, Path)) or not str(value):
        return None
    try:
        path = Path(value)
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, TypeError, ValueError):
        return None


def _inline_spec_bytes(spec_json: Any) -> bytes:
    if not isinstance(spec_json, dict):
        raise ValueError(f"spec_json must be a JSON object (got {type(spec_json).__name__})")
    text = json.dumps(spec_json, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def _wire_arguments(ctx: Any) -> Mapping[str, Any]:
    """Read the raw JSON-RPC tool arguments before the SDK pre-parses strings."""
    try:
        params = ctx.request_context.params
    except Exception:  # noqa: BLE001 - direct calls outside a request have no wire params
        return {}
    if not isinstance(params, Mapping):
        return {}
    arguments = params.get("arguments")
    return arguments if isinstance(arguments, Mapping) else {}


def _best_effort_inputs(
    step_path: Any = None,
    spec_path: Any = None,
    spec_json: Any = None,
    inline_bytes: bytes | None = None,
) -> InputInfo:
    step_file = _safe_name(step_path)
    step_sha256 = _best_effort_file_sha256(step_path)
    if spec_path is not None:
        spec_file = _safe_name(spec_path)
        spec_sha256 = _best_effort_file_sha256(spec_path)
    elif spec_json is not None:
        spec_file = "inline-spec.json"
        if inline_bytes is None:
            try:
                inline_bytes = _inline_spec_bytes(spec_json)
            except (TypeError, ValueError):
                inline_bytes = None
        spec_sha256 = hashlib.sha256(inline_bytes).hexdigest() if inline_bytes is not None else None
    else:
        spec_file = None
        spec_sha256 = None
    return InputInfo(
        step_file=step_file,
        spec_file=spec_file,
        step_sha256=step_sha256,
        spec_sha256=spec_sha256,
    )


def _not_run_checks(summary: str) -> list[CheckSummary]:
    return [
        CheckSummary(name=name, status="not_run", summary=summary)
        for name in (
            "dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity", "completeness",
        )
    ]


def _input_error_output(
    code: str,
    message: str,
    inputs: InputInfo,
    *,
    field: str | None = None,
) -> VerifyStepOutput:
    safe_message = _safe_text(message) or message
    return VerifyStepOutput(
        verdict="INPUT_ERROR",
        exit_code=int(ExitCode.INPUT_ERROR),
        summary_text=(
            f"CAD Witness v{__version__} | Verdict: INPUT_ERROR (exit {int(ExitCode.INPUT_ERROR)})\n"
            f"Error: {safe_message}"
        ),
        checks=_not_run_checks("Skipped due to MCP input error"),
        failures=[],
        unsupported=[],
        unverified_items=[],
        errors=[ErrorInfo(code=code, message=safe_message, field=field)],
        inputs=inputs,
        repair_hints=[],
    )


def _internal_error_output(
    exc: BaseException,
    inputs: InputInfo,
    *,
    report_output_path: str | None = None,
) -> VerifyStepOutput:
    exc_type = type(exc).__name__ or "Exception"
    raw = _safe_text(str(exc)) or ""
    short = " ".join(raw.split())
    if len(short) > 300:
        short = short[:297] + "..."
    summary_lines = [
        f"CAD Witness v{__version__} | Verdict: INTERNAL_ERROR (exit {int(ExitCode.INTERNAL_ERROR)})",
        f"Internal error: {exc_type}" + (f": {short}" if short else ""),
    ]
    if report_output_path is not None:
        summary_lines.append("Report was not written to report_output_path.")
    return VerifyStepOutput(
        verdict="INTERNAL_ERROR",
        exit_code=int(ExitCode.INTERNAL_ERROR),
        summary_text="\n".join(summary_lines),
        checks=_not_run_checks("Not run due to internal error"),
        failures=[],
        unsupported=[],
        unverified_items=[],
        errors=[ErrorInfo(code=exc_type, message=short or exc_type)],
        inputs=inputs,
        repair_hints=[],
    )


def _execute_verify_step(
    step_path: str,
    spec_path: str | None = None,
    spec_json: dict[str, Any] | None = None,
    deterministic: bool = False,
    worker_timeout_s: float | None = None,
    include_full_report: bool = False,
    report_output_path: str | None = None,
) -> VerifyStepOutput:
    inline_bytes: bytes | None = None
    temporary: tempfile.TemporaryDirectory[str] | None = None
    try:
        if (spec_path is None) == (spec_json is None):
            if spec_path is not None:
                code, message = "SPEC_INPUT_CONFLICT", "Provide either spec_path or spec_json, not both"
            else:
                code, message = "SPEC_INPUT_REQUIRED", "Provide exactly one of spec_path or spec_json"
            return _input_error_output(
                code,
                message,
                _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
            )

        if spec_json is not None:
            try:
                inline_bytes = _inline_spec_bytes(spec_json)
            except (TypeError, ValueError) as exc:
                message = str(exc) or "spec_json must be a finite JSON object"
                if not message.startswith("spec_json"):
                    message = f"spec_json must be a finite JSON object: {message}"
                return _input_error_output(
                    "INVALID_SPEC_JSON",
                    message,
                    _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                    field="spec_json",
                )

        timeout = DEFAULT_WORKER_TIMEOUT_S if worker_timeout_s is None else worker_timeout_s
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            timeout = math.nan
        if not math.isfinite(timeout) or timeout <= 0 or timeout > _MAX_WORKER_TIMEOUT_S:
            return _input_error_output(
                "INVALID_WORKER_TIMEOUT",
                f"worker_timeout_s must be finite, > 0, and <= {_MAX_WORKER_TIMEOUT_S:g}",
                _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                field="worker_timeout_s",
            )

        if spec_path is not None:
            effective_spec = Path(spec_path)
        else:
            assert inline_bytes is not None
            temporary = tempfile.TemporaryDirectory(prefix="cad-witness-mcp-")
            effective_spec = Path(temporary.name) / "inline-spec.json"
            effective_spec.write_bytes(inline_bytes)

        input_paths = [Path(step_path), effective_spec]
        output_path = Path(report_output_path) if report_output_path is not None else None
        if output_path is not None:
            try:
                if _output_aliases_input(output_path, input_paths):
                    return _input_error_output(
                        "OUTPUT_INPUT_COLLISION",
                        "report_output_path must not refer to a STEP or specification input file; "
                        "report was not written.",
                        _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                        field="report_output_path",
                    )
            except OSError:
                return _input_error_output(
                    "OUTPUT_WRITE_ERROR",
                    "Cannot access report_output_path or an input path; report was not written.",
                    _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                    field="report_output_path",
                )
            if not output_path.parent.is_dir():
                return _input_error_output(
                    "OUTPUT_WRITE_ERROR",
                    "Cannot write report_output_path: parent directory does not exist; report was not written.",
                    _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                    field="report_output_path",
                )
            if output_path.is_dir():
                return _input_error_output(
                    "OUTPUT_WRITE_ERROR",
                    "Cannot write report_output_path: path is a directory; report was not written.",
                    _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
                    field="report_output_path",
                )

        with _VERIFY_LOCK:
            report = engine_verify_step(
                Path(step_path),
                effective_spec,
                deterministic=deterministic,
                worker_timeout_s=timeout,
            )

        json_text = None
        if output_path is not None or include_full_report:
            json_text = serialize_report_json(report, spec_binding=report.spec_binding)

        if output_path is not None:
            assert json_text is not None
            try:
                written = _write_report_atomic(output_path, json_text, input_paths)
            except OSError:
                return _input_error_output(
                    "OUTPUT_WRITE_ERROR",
                    "Cannot write report_output_path; report was not written.",
                    _inputs_from_report(report),
                    field="report_output_path",
                )
            if not written:
                return _input_error_output(
                    "OUTPUT_INPUT_COLLISION",
                    "report_output_path must not refer to a STEP or specification input file; "
                    "report was not written.",
                    _inputs_from_report(report),
                    field="report_output_path",
                )

        full_report = json.loads(json_text) if include_full_report and json_text is not None else None
        return _output_from_report(report, full_report=full_report)
    except Exception as exc:  # noqa: BLE001 - convert unexpected failures into structured INTERNAL_ERROR
        return _internal_error_output(
            exc,
            _best_effort_inputs(step_path, spec_path, spec_json, inline_bytes),
            report_output_path=report_output_path,
        )
    finally:
        if temporary is not None:
            temporary.cleanup()


def _build_capabilities() -> CapabilitiesOutput:
    return CapabilitiesOutput(
        tool_version=__version__,
        spec_schema_version=SPEC_SCHEMA_VERSION,
        checks=[CapabilityCheck(name=name, description=description) for name, description in _CHECK_CAPABILITIES],
        verdict_to_exit_code={verdict.value: int(code) for verdict, code in VERDICT_TO_EXIT_CODE.items()},
        limitations=list(_CAPABILITY_LIMITATIONS),
    )


def _call_tool_result(
    result_type: Any,
    text_type: Any,
    model: BaseModel,
    text: str,
) -> Any:
    payload = model.model_dump(mode="json")
    if isinstance(model, VerifyStepOutput) and payload.get("full_report") is None:
        payload.pop("full_report", None)
    return result_type(
        content=[text_type(type="text", text=text)],
        structured_content=payload,
        is_error=False,
    )


def create_server() -> Any:
    """Build the stdio MCP server. Importing mcp stays lazy for the missing-extra path."""
    from mcp.server.mcpserver import Context, MCPServer
    from mcp.types import CallToolResult, TextContent

    # Accept any raw JSON value for spec_json/worker_timeout_s so the wrapper can
    # reject wrong types as structured INPUT_ERROR instead of an SDK validation error.
    # The raw wire arguments are read below because the SDK pre-parses JSON strings.
    spec_json_arg = Annotated[
        Any,
        WithJsonSchema({
            "type": "object",
            "description": (
                "Inline CAD Witness v0.1 specification object. "
                "Provide exactly one of spec_path or spec_json."
            ),
        }),
    ]
    timeout_arg = Annotated[
        Any,
        WithJsonSchema({
            "type": "number",
            "description": (
                f"Per-worker subprocess timeout in seconds (default {DEFAULT_WORKER_TIMEOUT_S:g}; "
                f"must be > 0 and <= {_MAX_WORKER_TIMEOUT_S:g})."
            ),
        }),
    ]

    server = MCPServer(
        "cad-witness",
        title="CAD Witness",
        description="Independent STEP geometric verification for CAD delivery loops.",
        version=__version__,
        log_level="WARNING",
    )

    @server.tool(name="verify_step", description=_VERIFY_STEP_DESCRIPTION)
    def verify_step(
        step_path: str,
        spec_path: str | None = None,
        spec_json: spec_json_arg = None,
        deterministic: bool = False,
        worker_timeout_s: timeout_arg = None,
        include_full_report: bool = False,
        report_output_path: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, VerifyStepOutput]:
        wire_args = _wire_arguments(ctx)
        if "spec_json" in wire_args:
            spec_json = wire_args["spec_json"]
        if "worker_timeout_s" in wire_args:
            worker_timeout_s = wire_args["worker_timeout_s"]
        output = _execute_verify_step(
            step_path=step_path,
            spec_path=spec_path,
            spec_json=spec_json,
            deterministic=deterministic,
            worker_timeout_s=worker_timeout_s,
            include_full_report=include_full_report,
            report_output_path=report_output_path,
        )
        return _call_tool_result(CallToolResult, TextContent, output, output.summary_text)

    @server.tool(name="get_capabilities", description=_CAPABILITIES_DESCRIPTION)
    def get_capabilities() -> Annotated[CallToolResult, CapabilitiesOutput]:
        capabilities = _build_capabilities()
        mapping = ", ".join(f"{verdict}={code}" for verdict, code in capabilities.verdict_to_exit_code.items())
        text = (
            f"CAD Witness v{capabilities.tool_version} | spec schema {capabilities.spec_schema_version} | "
            f"checks: {', '.join(check.name for check in capabilities.checks)} | {mapping}"
        )
        return _call_tool_result(CallToolResult, TextContent, capabilities, text)

    @server.resource(
        "cad-witness://spec-schema",
        name="spec-schema",
        title="CAD Witness specification JSON Schema",
        description="Current CAD Witness v0.1 specification JSON Schema.",
        mime_type="application/json",
    )
    def spec_schema_resource() -> str:
        return json.dumps(export_spec_json_schema(), ensure_ascii=False, indent=2)

    return server


def main() -> int:
    try:
        server = create_server()
    except ModuleNotFoundError:
        sys.stderr.write(_INSTALL_HINT + "\n")
        sys.stderr.flush()
        return 2
    try:
        server.run("stdio")
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
