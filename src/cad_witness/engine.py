"""CAD Witness v0.1 verification orchestrator.

Main process NEVER imports any OCCT bindings. It validates the specification and
STEP file container, invokes Worker A and Worker B in isolated subprocesses with
timeout, enforces exit-code priority (2 > 4 > 1 > 3 > 0), and formats reports.

"""

from __future__ import annotations

import hashlib
import importlib.metadata
import platform
import re
import time
from pathlib import Path
from stat import S_ISREG

from . import __version__
from .completeness import evaluate_completeness
from .constants import (
    DEFAULT_WORKER_TIMEOUT_S,
    CheckStatus,
    ExitCode,
    Verdict,
)
from .report_schema import (
    MULTISOLID_HOLE_CHECK_REASON,
    OPEN_COMPLETENESS_REASON,
    CompletenessCheck,
    DimensionsCheck,
    ErrorEntry,
    FiveChecks,
    HoleDiametersCheck,
    HolePositionsCheck,
    InputProvenance,
    SolidValidityCheck,
    SpecBinding,
    TopologyCheck,
    VerificationReport,
    WorkerDiagnostic,
    _report_observations,
    aggregate_verdict,
    build_bound_report,
    format_text_summary,
)
from .spec_schema import SpecificationV01, SpecValidationError, load_spec_file
from .workers import run_worker_a, run_worker_b
from .workers.reuse import BatchWorkers
from .workers.runner import redact_local_text

# Match entity names outside comments and quoted Part 21 values.
_FACETED_ENTITY = re.compile(
    rb"/\*.*?(?:\*/|\Z)|'(?:[^']++|'')*+(?:'|\Z)|\"[^\"]*(?:\"|\Z)"
    rb"|(?P<marker>\bFACETED_BREP_SHAPE_REPRESENTATION)\b(?=\s*(?:(?>/\*.*?\*/)\s*)*\()",
    re.IGNORECASE | re.DOTALL,
)
_FACETED_WARNING = (
    "faceted_geometry: This STEP contains a faceted B-Rep, a polygonal approximation. "
    "Faceted hole walls lack analytic cylindrical or conical surfaces, so the current method cannot verify "
    "their positions or diameters. Re-export as analytic B-Rep STEP or rebuild the holes with analytic "
    "cylindrical faces before verifying again. In a mixed model, rebuilt analytic holes can be checked "
    "within the usual scope, and the remaining faceted geometry is still subject to the same limits."
)


def _has_faceted_brep_representation(step: bytes) -> bool:
    return any(match["marker"] is not None for match in _FACETED_ENTITY.finditer(step))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_label(path: Path | str) -> str:
    """Return privacy-safe filename label without leaking local absolute paths."""
    return Path(path).name


def _collect_dependency_versions(extra: dict[str, str] | None = None) -> dict[str, str]:
    pkgs = (
        "cadparts-witness",
        "brep-witness-bench",
        "cadquery-ocp",
        "build123d",
        "nanocct",
        "pydantic",
        "jsonschema",
        "PyYAML",
        "scipy",
    )
    versions: dict[str, str] = {"python": platform.python_version()}
    for pkg in pkgs:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "not_installed"
    if extra:
        versions.update(extra)
    return versions


def _empty_checks(status: CheckStatus, reason: str, completeness_mode: str = "open") -> FiveChecks:
    if completeness_mode == "open":
        completeness = CompletenessCheck(
            status=CheckStatus.NOT_RUN if status == CheckStatus.NOT_RUN else CheckStatus.NOT_VERIFIED,
            mode="open",
            reason=reason if status == CheckStatus.NOT_RUN else OPEN_COMPLETENESS_REASON,
        )
    else:
        completeness = CompletenessCheck(status=status, mode="closed", reason=reason)
    return FiveChecks(
        dimensions=DimensionsCheck(status=status, reason=reason),
        hole_positions=HolePositionsCheck(status=status, reason=reason),
        hole_diameters=HoleDiametersCheck(status=status, reason=reason),
        topology=TopologyCheck(status=status, reason=reason),
        solid_validity=SolidValidityCheck(status=status, reason=reason),
        completeness=completeness,
    )


def _precheck_step_container(step_path: Path) -> tuple[bytes | None, ErrorEntry | None]:
    """Fail-fast STEP container check before spawning OCCT workers (exit code 2)."""
    try:
        if not S_ISREG(step_path.stat().st_mode):
            return None, ErrorEntry(
                code="STEP_NOT_FILE",
                message=f"STEP path is not a file: {step_path.name}",
                field="step_file",
            )
        raw = step_path.read_bytes()
    except FileNotFoundError:
        return None, ErrorEntry(
            code="STEP_NOT_FOUND",
            message=f"STEP file not found: {step_path.name}",
            field="step_file",
        )
    except OSError:
        return None, ErrorEntry(
            code="STEP_READ_ERROR",
            message="Cannot read STEP file",
            field="step_file",
        )
    if not raw:
        return raw, ErrorEntry(
            code="STEP_EMPTY_FILE",
            message="STEP file is empty (0 bytes)",
            field="step_file",
        )
    if not raw[:256].lstrip().startswith(b"ISO-10303-21;"):
        return raw, ErrorEntry(
            code="STEP_INVALID_HEADER",
            message="STEP file missing required Part 21 header 'ISO-10303-21;'",
            field="step_file",
        )
    if not raw[-4096:].rstrip().endswith(b"END-ISO-10303-21;"):
        return raw, ErrorEntry(
            code="STEP_TRUNCATED",
            message="STEP file missing required Part 21 end marker 'END-ISO-10303-21;'",
            field="step_file",
        )
    return raw, None


def load_spec_binding(path: Path | str) -> SpecBinding:
    spec, raw = load_spec_file(path)
    binding = SpecBinding(spec=spec, spec_sha256=_sha256_bytes(raw), spec_file=_safe_label(path))
    binding._source_path = str(Path(path).resolve())
    return binding


def verify_step(
    step_path: Path | str,
    spec_path: Path | str,
    *,
    deterministic: bool = False,
    worker_timeout_s: float = DEFAULT_WORKER_TIMEOUT_S,
    spec_binding: SpecBinding | None = None,
    batch_workers: BatchWorkers | None = None,
) -> VerificationReport:
    """Verify a STEP model against an explicit v0.1 specification."""
    t0 = time.perf_counter()
    step_p = Path(step_path)
    spec_p = Path(spec_path)

    idle_workers: dict[str, WorkerDiagnostic] = {
        "worker_a": WorkerDiagnostic(worker="worker_a_cadparts", ran=False, status="not_run"),
        "worker_b": WorkerDiagnostic(worker="worker_b_brep_ocp", ran=False, status="not_run"),
    }

    # Priority 1: Validate specification BEFORE any geometry evaluation (exit code 2).
    spec: SpecificationV01 | None = None
    step_raw, step_err = _precheck_step_container(step_p)
    step_sha256 = _sha256_bytes(step_raw) if step_raw is not None else None

    try:
        binding = spec_binding if spec_binding is not None else load_spec_binding(spec_p)
        if binding.spec_file != _safe_label(spec_p) or binding._source_path != str(spec_p.resolve()):
            error = SpecValidationError("Specification binding does not match the supplied spec path",
                                        code="SPEC_BINDING_PATH_MISMATCH")
            try:
                error.spec_sha256 = _sha256_bytes(spec_p.read_bytes())
            except OSError:
                pass
            raise error
        spec, spec_sha256 = binding.spec, binding.spec_sha256
    except SpecValidationError as exc:
        report = VerificationReport(
            deterministic=deterministic,
            tool_version=__version__,
            dependency_versions=_collect_dependency_versions(),
            inputs=InputProvenance(
                step_file=_safe_label(step_p),
                step_sha256=step_sha256,
                spec_file=_safe_label(spec_p),
                spec_sha256=exc.spec_sha256,
            ),
            verdict=Verdict.INPUT_ERROR,
            exit_code=int(ExitCode.INPUT_ERROR),
            checks=_empty_checks(CheckStatus.NOT_RUN, "Skipped due to specification/input error"),
            worker_diagnostics=idle_workers,  # type: ignore[arg-type]
            errors=[ErrorEntry(code=exc.code, message=redact_local_text(exc.message) or "Invalid specification",
                               field=redact_local_text(exc.field))],
            timing_ms=None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2),
        )
        report.summary_text = format_text_summary(report)
        return report

    # Priority 1b: STEP container pre-check (exit code 2).
    if step_err is not None:
        report = VerificationReport(
            deterministic=deterministic,
            tool_version=__version__,
            dependency_versions=_collect_dependency_versions(),
            inputs=InputProvenance(
                step_file=_safe_label(step_p),
                step_sha256=step_sha256,
                spec_file=_safe_label(spec_p),
                spec_sha256=spec_sha256,
                part_id=redact_local_text(spec.part_id),
            ),
            verdict=Verdict.INPUT_ERROR,
            exit_code=int(ExitCode.INPUT_ERROR),
            checks=_empty_checks(
                CheckStatus.NOT_RUN, "Skipped due to invalid/corrupt STEP input", spec.completeness,
            ),
            worker_diagnostics=idle_workers,  # type: ignore[arg-type]
            errors=[step_err],
            timing_ms=None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2),
        )
        report.summary_text = format_text_summary(report)
        return report

    # The one-shot runner owns each subprocess and its own timeout. Threads
    # only overlap the two subprocess launches/waits; neither imports OCCT.
    # Keep A/B result collection ordered, regardless of which child finishes
    # first. Existing batch channels continue to process sequentially.
    worker_options = {"timeout_s": worker_timeout_s, "deterministic": deterministic}
    if batch_workers is None:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cad-witness-worker") as pool:
            future_a = pool.submit(run_worker_a, step_p, **worker_options)
            future_b = pool.submit(run_worker_b, step_p, **worker_options)
            # Geometry-independent Python setup can overlap child startup,
            # and early input failures never need NumPy/SciPy.
            from .checks import evaluate_checks
            res_a = future_a.result()
            res_b = future_b.result()
    else:
        res_a = run_worker_a(step_p, batch_workers=batch_workers, **worker_options)
        res_b = run_worker_b(step_p, batch_workers=batch_workers, **worker_options)
        from .checks import evaluate_checks

    worker_versions: dict[str, str] = {}
    if res_a.payload_a:
        worker_versions.update(res_a.payload_a.runtime_versions)
    if res_b.payload_b:
        worker_versions.update(res_b.payload_b.runtime_versions)

    worker_diags = {
        "worker_a": res_a.diagnostic,
        "worker_b": res_b.diagnostic,
    }

    step_schema = res_b.payload_b.step_schema if res_b.payload_b else None
    step_unit = res_b.payload_b.step_length_unit if res_b.payload_b else None

    inputs = InputProvenance(
        step_file=_safe_label(step_p),
        step_sha256=step_sha256,
        spec_file=_safe_label(spec_p),
        spec_sha256=spec_sha256,
        part_id=redact_local_text(spec.part_id),
        step_schema=redact_local_text(step_schema),
        step_length_unit=step_unit,
    )

    observed_digests = {
        diag.observed_step_sha256 for diag in worker_diags.values() if diag.observed_step_sha256 is not None
    }
    sha_mismatch = bool(observed_digests - {step_sha256})
    input_errors: list[ErrorEntry] = []
    if not sha_mismatch:
        for payload in (res_a.payload_a, res_b.payload_b):
            if payload is not None and payload.status == "input_error":
                input_errors.append(ErrorEntry(
                    code=redact_local_text(payload.error_code) or "STEP_LOAD_ERROR",
                    message=redact_local_text(payload.reason) or "Worker could not load STEP input",
                    field="step_file",
                ))
        if res_b.payload_b and res_b.payload_b.status == "ok" and step_unit != "mm":
            input_errors.append(ErrorEntry(
                code="STEP_UNSUPPORTED_UNIT", message="STEP requires an explicit millimetre length unit",
                field="step_length_unit",
            ))

    if input_errors:
        for diag in worker_diags.values():
            diag.observation = None
            diag.observed_hole_count = diag.observed_solid_count = None
        report = VerificationReport(
            deterministic=deterministic,
            tool_version=__version__,
            dependency_versions=_collect_dependency_versions(worker_versions),
            inputs=inputs,
            verdict=Verdict.INPUT_ERROR,
            exit_code=int(ExitCode.INPUT_ERROR),
            checks=_empty_checks(CheckStatus.NOT_RUN, "Skipped due to STEP input/unit error", spec.completeness),
            worker_diagnostics=worker_diags,  # type: ignore[arg-type]
            errors=input_errors,
            timing_ms=None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2),
        )
        report.summary_text = format_text_summary(report)
        return report

    # Worker crash/timeout -> unsupported (NEVER silently retry to pass).
    unverified_items: list[str] = []
    unverified_warnings: list[str] = []
    if spec.topology.face_count is None:
        unverified_items.append("topology.face_count")
        unverified_warnings.append("topology.face_count not declared in spec (not_verified).")
    if spec.topology.edge_count is None:
        unverified_items.append("topology.edge_count")
        unverified_warnings.append("topology.edge_count not declared in spec (not_verified).")

    worker_issues = []
    if (
        res_b.payload_b and res_b.payload_b.supplement
        and res_b.payload_b.supplement.non_z_cylindrical_face_count
    ):
        worker_issues.append("Measured cylindrical axis exceeds the supported ±Z angular threshold")
    if sha_mismatch:
        worker_issues.append("STEP SHA-256 mismatch (TOCTOU): a worker read different bytes from the main process")
    for label, diag in worker_diags.items():
        if diag.status != "ok":
            worker_issues.append(f"{label} {diag.status}: {diag.error_summary or 'no observation available'}")

    reason = (
        ". ".join(worker_issues)
        if worker_issues else "No supported surface or solid geometry was transferred"
    )
    checks = _empty_checks(CheckStatus.UNSUPPORTED, reason, spec.completeness)
    if worker_issues:
        unverified_warnings.extend(worker_issues)
    if spec.topology.solid_count > 1:
        checks.hole_positions.reason = MULTISOLID_HOLE_CHECK_REASON
        checks.hole_diameters.reason = MULTISOLID_HOLE_CHECK_REASON
    raw_a = raw_b = None
    if not sha_mismatch:
        raw_a, raw_b = _report_observations(inputs, worker_diags)
        if raw_b is not None:
            evaluate_checks(spec, inputs, worker_diags, raw_a, raw_b, checks)
    checks.completeness = evaluate_completeness(spec, raw_b, worker_diags)
    statuses = (
        checks.dimensions.status,
        checks.hole_positions.status,
        checks.hole_diameters.status,
        checks.topology.status,
        checks.solid_validity.status,
    )
    if spec.completeness == "closed":
        statuses += (checks.completeness.status,)
    verdict, exit_code = aggregate_verdict(statuses)
    if verdict == Verdict.UNSUPPORTED and step_raw is not None and _has_faceted_brep_representation(step_raw):
        unverified_warnings.append(_FACETED_WARNING)

    report = build_bound_report(
        binding,
        deterministic=deterministic,
        tool_version=__version__,
        dependency_versions=_collect_dependency_versions(worker_versions),
        inputs=inputs,
        verdict=verdict,
        exit_code=int(exit_code),
        checks=checks,
        unverified_items=unverified_items,
        unverified_warnings=unverified_warnings,
        worker_diagnostics=worker_diags,  # type: ignore[arg-type]
        timing_ms=None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2),
    )
    report.summary_text = format_text_summary(report)
    return report
