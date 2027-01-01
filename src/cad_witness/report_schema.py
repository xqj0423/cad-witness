"""Verification Report Schema v0.2, deterministic serializer, and text summary formatter."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Context, Decimal, localcontext
from itertools import combinations
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from . import __version__
from .constants import (
    DUAL_SOURCE_CONFLICT_THRESHOLD_MM,
    FLOAT_GUARD_MM,
    FULL_CYLINDER_MAX_GAP_DEG,
    REPORT_SCHEMA_VERSION,
    SHA256_PATTERN,
    V01_LIMITATIONS,
    VERDICT_TO_EXIT_CODE,
    WORKER_VERSIONS,
    CheckStatus,
    ExitCode,
    Verdict,
    is_measured_z_axis,
)
from .observations import (
    RECESSED_KINDS,
    RawHoleObservation,
    WorkerAHole,
    WorkerAObservation,
    WorkerBObservation,
    recess_agrees,
    rectangular_cap_profiles,
)
from .privacy import redact_local_text
from .spec_schema import SpecificationV01
from .surface_match import (
    TINY_FACE_COUNT_LIMIT,
    TINY_FACE_TOTAL_AREA_MM2,
    UNACCOUNTED_AREA_ABS_MM2,
    UNACCOUNTED_AREA_REL,
)

MULTISOLID_HOLE_CHECK_REASON = "v0.1 single-solid hole checks do not support solid_count > 1"
CHECK_NAMES = ("dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity")
OPEN_COMPLETENESS_REASON = (
    "Open mode: completeness is not verified; the overall verdict uses the original five checks."
)
COMPLETENESS_SOURCE_LIMITATION = (
    "Completeness is single-source: Worker B (brep-witness-bench / cadquery-ocp) only."
)
PASS_DEPENDENCIES = ("python", "cadparts-witness", "brep-witness-bench", "cadquery-ocp", "build123d", "nanocct")
OPTIONAL_TOPOLOGY_ITEMS = ("face_count", "edge_count")
BOOLEAN_MEASUREMENTS = ("closed_shell", "occt_valid")
TOPOLOGY_ITEMS_WITHOUT_TOLERANCE = ("closed_shell",)
VALIDITY_ITEMS_WITHOUT_TOLERANCE = (*BOOLEAN_MEASUREMENTS, "positive_volume")
# Zero remains valid for reports that explicitly encoded an exact comparison.
EXACT_TOLERANCE_VALUES = (None, 0)
BATCH_PRIORITY = (Verdict.INTERNAL_ERROR, Verdict.INPUT_ERROR, Verdict.FAIL, Verdict.UNSUPPORTED, Verdict.PASS)
BATCH_COUNT_FIELDS = dict(zip(BATCH_PRIORITY, ("internal_errors", "input_errors", "failed", "unsupported", "passed")))


WORKER_NAMES = {"worker_a": "worker_a_cadparts", "worker_b": "worker_b_brep_ocp"}
GUARD = Decimal("1e-9")


def _strict_number(value: Any) -> int | float:
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise ValueError("Expected a finite number without coercion")
    return value


ReportFloat = Annotated[float, BeforeValidator(_strict_number), Field(allow_inf_nan=False)]


class SpecBinding(BaseModel):
    """The parsed specification and SHA-256 of the exact bytes supplied to the verifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    spec: SpecificationV01
    spec_sha256: str = Field(pattern=SHA256_PATTERN)
    spec_file: str = Field(min_length=1, pattern=r"^[^/\\:]+$")
    _source_path: str | None = PrivateAttr(default=None)


class PolicyInfo(BaseModel):
    """Explicit tolerance comparison and dual-source cross-check policy recorded in every report."""

    model_config = ConfigDict(extra="forbid")

    boundary_rule: Literal["closed_interval"] = "closed_interval"
    float_guard_mm: Literal[1e-9] = FLOAT_GUARD_MM
    float_guard_note: str = (
        "Closed-interval rule |delta| <= tolerance + 1e-9 mm eliminates IEEE 754 binary "
        "rounding only; not an engineering tolerance relaxation. Reported deltas are raw "
        "unadjusted measurements."
    )
    dual_source_conflict_threshold_mm: Literal[0.001] = DUAL_SOURCE_CONFLICT_THRESHOLD_MM


    @field_validator("float_guard_mm", "dual_source_conflict_threshold_mm", mode="before")
    @classmethod
    def _strict_policy_values(cls, value: Any) -> int | float:
        return _strict_number(value)


class InputProvenance(BaseModel):
    """Input file hashes and privacy-safe relative/basename labels (never raw absolute paths)."""

    model_config = ConfigDict(extra="forbid")

    step_file: str
    step_sha256: str | None = None
    spec_file: str
    spec_sha256: str | None = None
    part_id: str | None = None
    step_schema: str | None = None
    step_length_unit: str | None = None


class WorkerDiagnostic(BaseModel):
    """Execution diagnostic for an isolated OCCT subprocess worker."""

    model_config = ConfigDict(extra="forbid")

    worker: Literal["worker_a_cadparts", "worker_b_brep_ocp"]
    ran: StrictBool = False
    status: Literal["ok", "not_run", "unsupported", "input_error", "timeout", "crash", "error"] = "not_run"
    exit_code: StrictInt | None = None
    timed_out: StrictBool = False
    stderr_sha256: str | None = None
    error_summary: str | None = None
    elapsed_ms: ReportFloat | None = None
    observed_step_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    observed_hole_count: StrictInt | None = Field(default=None, ge=0)
    observed_solid_count: StrictInt | None = Field(default=None, ge=0)
    runtime_versions: dict[str, str] = Field(default_factory=dict)
    observation: dict[str, Any] | None = None


class MeasurementItem(BaseModel):
    """Single scalar/vector verification item with raw unadjusted delta."""

    model_config = ConfigDict(extra="forbid")

    name: str
    status: CheckStatus
    expected: Any = None
    actual: Any = None
    delta: ReportFloat | None = Field(
        default=None,
        description="Raw unadjusted measured difference (never adjusted by float_guard_mm).",
    )
    tolerance: ReportFloat | None = None
    unit: str | None = None
    evidence_source: str | None = None
    detail: str | None = None


    @model_validator(mode="before")
    @classmethod
    def _strict_observation_value_types(cls, data: Any) -> Any:
        if isinstance(data, dict):
            is_boolean = data.get("name") in BOOLEAN_MEASUREMENTS
            for key in ("expected", "actual"):
                value = data.get(key)
                if value is not None:
                    if is_boolean:
                        if type(value) is not bool:
                            raise ValueError(f"{key} requires a boolean for {data['name']}")
                    else:
                        _strict_number(value)
        return data


class DimensionsCheck(BaseModel):
    """Check 1: Outer envelope / flange OD and thickness."""

    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    items: list[MeasurementItem] = Field(default_factory=list)
    reason: str | None = None

    outer_cylinder_is_full_360: StrictBool | None = None
    outer_cylinder_continuous_cap_to_cap: StrictBool | None = None
    worker_b_outer_cylinder_index: StrictInt | None = Field(default=None, ge=0)


class HolePositionEvidence(BaseModel):
    """Per-hole position, opening, depth and angle evidence with actionable repair direction."""

    model_config = ConfigDict(extra="forbid")

    hole_id: str
    status: CheckStatus
    worker_a_hole_index: StrictInt | None = Field(default=None, ge=0)
    worker_b_hole_index: StrictInt | None = Field(default=None, ge=0)
    kind: Literal["through", "blind", "counterbore", "countersink"]
    expected_axis: tuple[ReportFloat, ReportFloat, ReportFloat] | None = None
    actual_axis: tuple[ReportFloat, ReportFloat, ReportFloat] | None = None
    expected_opening: Literal["+Z", "-Z"] | None = None
    actual_opening: Literal["+Z", "-Z"] | None = None
    expected_xy_mm: tuple[ReportFloat, ReportFloat]
    actual_xy_mm: tuple[ReportFloat, ReportFloat] | None = None
    delta_x_mm: ReportFloat | None = None
    delta_y_mm: ReportFloat | None = None
    radial_delta_mm: ReportFloat | None = None
    position_tolerance_mm: ReportFloat
    expected_depth_mm: ReportFloat | None = None
    actual_depth_mm: ReportFloat | None = None
    delta_depth_mm: ReportFloat | None = None
    depth_tolerance_mm: ReportFloat | None = None
    expected_angle_deg: ReportFloat | None = None
    actual_angle_deg: ReportFloat | None = None
    delta_angle_deg: ReportFloat | None = None
    angle_tolerance_deg: ReportFloat | None = None
    issue_kind: str | None = None
    evidence_source: str | None = None
    repair_hint: str | None = None

    @model_serializer(mode="wrap")
    def _omit_non_recess_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        angle_keys = ("expected_angle_deg", "actual_angle_deg", "delta_angle_deg", "angle_tolerance_deg")
        if self.kind not in RECESSED_KINDS and all(data.get(key) is None for key in angle_keys):
            for key in angle_keys:
                data.pop(key, None)
        return data


class ExtraHoleEvidence(BaseModel):
    """Unexpected hole present in STEP but absent from spec."""

    model_config = ConfigDict(extra="forbid")

    actual_xy_mm: tuple[ReportFloat, ReportFloat]
    diameter_mm: ReportFloat
    kind: str
    depth_mm: ReportFloat | None = None
    axis: tuple[ReportFloat, ReportFloat, ReportFloat]
    worker_b_hole_index: StrictInt | None = Field(default=None, ge=0)
    evidence_source: str | None = None
    detail: str | None = None


class HolePositionsCheck(BaseModel):
    """Check 2: Hole count, per-hole axis position, missing/extra/out-of-tolerance localization."""

    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    expected_count: StrictInt | None = None
    actual_count: StrictInt | None = None
    holes: list[HolePositionEvidence] = Field(default_factory=list)
    extra_holes: list[ExtraHoleEvidence] = Field(default_factory=list)
    ambiguity_detail: str | None = None
    reason: str | None = None


class HoleDiameterEvidence(BaseModel):
    """Per-hole diameter verification after merging split cylindrical faces."""

    model_config = ConfigDict(extra="forbid")

    hole_id: str
    status: CheckStatus
    worker_a_hole_index: StrictInt | None = Field(default=None, ge=0)
    worker_b_hole_index: StrictInt | None = Field(default=None, ge=0)
    expected_mm: ReportFloat
    actual_mm: ReportFloat | None = None
    delta_mm: ReportFloat | None = None
    tolerance_mm: ReportFloat
    expected_outer_diameter_mm: ReportFloat | None = None
    actual_outer_diameter_mm: ReportFloat | None = None
    delta_outer_diameter_mm: ReportFloat | None = None
    outer_diameter_tolerance_mm: ReportFloat | None = None
    angular_coverage_deg: ReportFloat | None = None
    merged_face_count: StrictInt | None = None
    evidence_source: str | None = None
    repair_hint: str | None = None

    @model_serializer(mode="wrap")
    def _omit_non_recess_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        outer_keys = (
            "expected_outer_diameter_mm",
            "actual_outer_diameter_mm",
            "delta_outer_diameter_mm",
            "outer_diameter_tolerance_mm",
        )
        if all(data.get(key) is None for key in outer_keys):
            for key in outer_keys:
                data.pop(key, None)
        return data


class HoleDiametersCheck(BaseModel):
    """Check 3: Per-hole diameter after split-cylinder merging."""

    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    holes: list[HoleDiameterEvidence] = Field(default_factory=list)
    reason: str | None = None


class TopologyMeasured(BaseModel):
    """Always-recorded measured topological counts (including face_count and edge_count)."""

    model_config = ConfigDict(extra="forbid")

    solid_count: StrictInt | None = None
    shell_count: StrictInt | None = None
    free_shell_count: StrictInt | None = None
    free_face_count: StrictInt | None = None
    face_count: StrictInt | None = None
    edge_count: StrictInt | None = None
    unique_edge_count: StrictInt | None = None
    edge_occurrence_count: StrictInt | None = None
    vertex_count: StrictInt | None = None
    all_shells_closed: StrictBool | None = None


class TopologyCheck(BaseModel):
    """Check 4: Solid count, shell closure, and optional spec-declared face/edge counts."""

    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    measured: TopologyMeasured = Field(default_factory=TopologyMeasured)
    items: list[MeasurementItem] = Field(default_factory=list)
    reason: str | None = None


class SolidValidityMeasured(BaseModel):
    """Measured OCCT validity, volume, and closed-shell evidence."""

    model_config = ConfigDict(extra="forbid")

    occt_valid: StrictBool | None = None
    volume_mm3: ReportFloat | None = None
    all_shells_closed: StrictBool | None = None


class SolidValidityCheck(BaseModel):
    """Check 5: OCCT BRepCheck validity, positive volume, and closed shells."""

    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    measured: SolidValidityMeasured = Field(default_factory=SolidValidityMeasured)
    items: list[MeasurementItem] = Field(default_factory=list)
    reason: str | None = None


class CompletenessGroupEvidence(BaseModel):
    """Observed surface that has no matching expectation."""

    model_config = ConfigDict(extra="forbid")
    group_index: StrictInt = Field(ge=0)
    surface_type: str
    area_mm2: ReportFloat = Field(ge=0)
    centroid_mm: tuple[ReportFloat, ReportFloat, ReportFloat]
    bbox_min_mm: tuple[ReportFloat, ReportFloat, ReportFloat]
    bbox_max_mm: tuple[ReportFloat, ReportFloat, ReportFloat]


class CompletenessDeficitEvidence(BaseModel):
    """Area shortfall retained as evidence; never decision-bearing."""

    model_config = ConfigDict(extra="forbid")
    expected_label: str
    observed_group_index: StrictInt = Field(ge=0)
    deficit_area_mm2: ReportFloat = Field(ge=0)


class CompletenessIntervalEvidence(BaseModel):
    """Whole-part interval comparison with the standard measurement guard."""

    model_config = ConfigDict(extra="forbid")
    name: Literal["volume", "total_area", "centroid_x", "centroid_y"]
    actual: ReportFloat | None = None
    expected_low: ReportFloat
    expected_high: ReportFloat
    guard_mm: ReportFloat
    outside_amount: ReportFloat = Field(ge=0)
    status: CheckStatus


class CompletenessCheck(BaseModel):
    """Check 6: optional closed-world surface accounting, sourced only by Worker B."""

    model_config = ConfigDict(extra="forbid")
    status: CheckStatus
    mode: Literal["open", "closed"]
    reason: str | None = None
    observation_source: Literal["worker_b_brep_ocp"] = "worker_b_brep_ocp"
    source_limitation: Literal[
        "Completeness is single-source: Worker B (brep-witness-bench / cadquery-ocp) only."
    ] = COMPLETENESS_SOURCE_LIMITATION
    unaccounted_groups: list[CompletenessGroupEvidence] = Field(default_factory=list)
    unaccounted_area_mm2: ReportFloat = Field(default=0.0, ge=0)
    gate_mm2: ReportFloat = Field(default=UNACCOUNTED_AREA_ABS_MM2, gt=0)
    threshold_abs_mm2: ReportFloat = Field(default=UNACCOUNTED_AREA_ABS_MM2, gt=0)
    threshold_rel: ReportFloat = Field(default=UNACCOUNTED_AREA_REL, gt=0)
    tiny_face_count: StrictInt = Field(default=0, ge=0)
    tiny_face_total_area_mm2: ReportFloat = Field(default=0.0, ge=0)
    tiny_face_limit: StrictInt = Field(default=TINY_FACE_COUNT_LIMIT, ge=0)
    tiny_face_area_limit_mm2: ReportFloat = Field(default=TINY_FACE_TOTAL_AREA_MM2, ge=0)
    deficit_area_mm2: ReportFloat = Field(default=0.0, ge=0)
    deficit_evidence: list[CompletenessDeficitEvidence] = Field(default_factory=list)
    ambiguous: list[str] = Field(default_factory=list)
    intervals: list[CompletenessIntervalEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_completeness_claim(self) -> CompletenessCheck:
        empty_evidence = (
            not self.unaccounted_groups and not self.deficit_evidence and not self.ambiguous
            and not self.intervals and self.unaccounted_area_mm2 == 0 and self.deficit_area_mm2 == 0
            and self.tiny_face_count == 0 and self.tiny_face_total_area_mm2 == 0
        )
        if self.mode == "open":
            if self.status not in {CheckStatus.NOT_VERIFIED, CheckStatus.NOT_RUN} or not empty_evidence:
                raise ValueError("Open completeness must be not_verified (or not_run) without closed-world evidence")
            return self
        if self.status == CheckStatus.NOT_RUN:
            if not empty_evidence:
                raise ValueError("Closed completeness that did not run cannot carry evidence")
            return self
        if self.status == CheckStatus.NOT_VERIFIED:
            raise ValueError("Closed completeness cannot be not_verified")
        _require(self.threshold_abs_mm2 == UNACCOUNTED_AREA_ABS_MM2
                 and self.threshold_rel == UNACCOUNTED_AREA_REL,
                 "Completeness thresholds contradict the locked closed-world policy")
        _require(self.tiny_face_limit == TINY_FACE_COUNT_LIMIT
                 and self.tiny_face_area_limit_mm2 == TINY_FACE_TOTAL_AREA_MM2,
                 "Tiny-face limits contradict the locked closed-world policy")
        for interval in self.intervals:
            _require(interval.expected_low <= interval.expected_high, "Completeness interval is inverted")
            _require(interval.guard_mm > 0, "Completeness interval requires a positive measurement guard")
            expected_outside = 0.0 if interval.actual is None else max(
                interval.expected_low - interval.actual, interval.actual - interval.expected_high, 0.0
            )
            _require(abs(interval.outside_amount - expected_outside) <= 1e-9,
                     "Completeness interval outside amount contradicts its bounds")
            if interval.actual is None:
                expected_status = CheckStatus.UNSUPPORTED
            elif interval.outside_amount > interval.guard_mm:
                expected_status = CheckStatus.FAIL
            elif (interval.expected_low - interval.guard_mm
                  <= interval.actual <= interval.expected_high + interval.guard_mm):
                expected_status = CheckStatus.PASS
            else:
                expected_status = CheckStatus.UNSUPPORTED
            _require(interval.status == expected_status,
                     "Completeness interval status contradicts its measured evidence")
        tiny_flagged = (
            self.tiny_face_count > self.tiny_face_limit
            or self.tiny_face_total_area_mm2 > self.tiny_face_area_limit_mm2
        )
        accounted = math.fsum(group.area_mm2 for group in self.unaccounted_groups)
        if tiny_flagged:
            accounted += self.tiny_face_total_area_mm2
        _require(self.unaccounted_area_mm2 + 1e-6 >= accounted,
                 "Unaccounted area contradicts the reported unaccounted groups and tiny-face aggregate")
        total_area = next((item.actual for item in self.intervals if item.name == "total_area"), None)
        if total_area is not None:
            expected_gate = max(self.threshold_abs_mm2, self.threshold_rel * total_area)
            _require(abs(self.gate_mm2 - expected_gate) <= 1e-9,
                     "Completeness gate contradicts the observed total area and locked thresholds")
        elif self.intervals:
            raise ValueError("Completeness intervals require a total_area observation")
        if len(self.intervals) not in {0, 4} or {
            item.name for item in self.intervals
        } not in (set(), {"volume", "total_area", "centroid_x", "centroid_y"}):
            raise ValueError("Completeness intervals must be the complete four-measurement set or absent")
        if self.ambiguous or any(item.status == CheckStatus.UNSUPPORTED for item in self.intervals):
            if self.status != CheckStatus.UNSUPPORTED:
                raise ValueError("Ambiguous or straddling completeness evidence requires UNSUPPORTED")
        elif self.unaccounted_area_mm2 > self.gate_mm2 + 1e-12 or any(
            item.status == CheckStatus.FAIL for item in self.intervals
        ):
            if self.status != CheckStatus.FAIL:
                raise ValueError("Decision-bearing completeness evidence requires FAIL")
        elif self.status not in {CheckStatus.PASS, CheckStatus.UNSUPPORTED}:
            raise ValueError("Closed completeness without failure evidence must be PASS or UNSUPPORTED")
        if self.status == CheckStatus.PASS:
            _require(
                len(self.intervals) == 4 and not self.ambiguous
                and all(item.status == CheckStatus.PASS and item.actual is not None for item in self.intervals),
                "Completeness PASS requires four passing whole-part intervals",
            )
        _require(abs(self.deficit_area_mm2 - math.fsum(x.deficit_area_mm2 for x in self.deficit_evidence)) <= 1e-6,
                 "Deficit evidence total contradicts the reported deficit area")
        return self


class FiveChecks(BaseModel):
    """Five mandatory checks plus the optional completeness mode."""

    model_config = ConfigDict(extra="forbid")

    dimensions: DimensionsCheck
    hole_positions: HolePositionsCheck
    hole_diameters: HoleDiametersCheck
    topology: TopologyCheck
    solid_validity: SolidValidityCheck
    completeness: CompletenessCheck = Field(default_factory=lambda: CompletenessCheck(
        status=CheckStatus.NOT_VERIFIED, mode="open", gate_mm2=UNACCOUNTED_AREA_ABS_MM2,
        reason=OPEN_COMPLETENESS_REASON,
    ))


class ErrorEntry(BaseModel):
    """Structured input/spec or internal error entry."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    field: str | None = None


class VerificationReport(BaseModel):
    """CAD Witness v0.1 single-part verification report."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["0.2"] = REPORT_SCHEMA_VERSION
    deterministic: StrictBool = False
    tool_version: str = __version__
    dependency_versions: dict[str, str] = Field(default_factory=dict)
    policy: PolicyInfo = Field(default_factory=PolicyInfo)
    inputs: InputProvenance
    verdict: Verdict
    exit_code: StrictInt
    checks: FiveChecks
    unverified_items: list[str] = Field(default_factory=list)
    unverified_warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=lambda: list(V01_LIMITATIONS))
    worker_diagnostics: dict[Literal["worker_a", "worker_b"], WorkerDiagnostic]
    errors: list[ErrorEntry] = Field(default_factory=list)
    summary_text: str = ""
    timing_ms: ReportFloat | None = None

    _spec_binding: SpecBinding | None = PrivateAttr(default=None)

    @property
    def spec_binding(self) -> SpecBinding | None:
        return self._spec_binding

    @model_validator(mode="after")
    def _enforce_verdict_invariants(self) -> VerificationReport:
        _validate_report_structure(self)
        return self


class BatchSummaryCounts(BaseModel):
    """Summary counts across a batch verification run."""

    model_config = ConfigDict(extra="forbid")

    total: StrictInt
    passed: StrictInt
    failed: StrictInt
    input_errors: StrictInt
    unsupported: StrictInt
    internal_errors: StrictInt


class BatchVerificationReport(BaseModel):
    """Batch mode verification report."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["0.2"] = REPORT_SCHEMA_VERSION
    deterministic: StrictBool = False
    tool_version: str = __version__
    verdict: Verdict
    exit_code: StrictInt
    counts: BatchSummaryCounts
    reports: list[VerificationReport]
    timing_ms: ReportFloat | None = None


    @model_validator(mode="after")
    def _enforce_batch_invariants(self) -> BatchVerificationReport:
        _validate_report_structure(self)
        return self


def summarize_batch(reports: list[VerificationReport]) -> tuple[Verdict, BatchSummaryCounts]:
    counts = BatchSummaryCounts(
        total=len(reports),
        **{
            field: sum(report.verdict == verdict for report in reports)
            for verdict, field in BATCH_COUNT_FIELDS.items()
        },
    )
    verdict = next((v for v in BATCH_PRIORITY if getattr(counts, BATCH_COUNT_FIELDS[v])), Verdict.PASS)
    return verdict, counts


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _number(value: Any) -> Decimal:
    _require(type(value) in (int, float), "Expected a strict numeric measurement")
    result = Decimal(str(value))
    _require(result.is_finite(), "Expected a finite numeric measurement")
    return result


def _source(source: str | None) -> None:
    _require(source and source.strip(), "A measured finding requires a non-empty evidence source")


def _limit(tolerance: float | None) -> Decimal:
    result = _number(tolerance)
    _require(result >= 0, "PASS requires a nonnegative tolerance")
    return result + GUARD


def _decimal_scalar_delta(actual: Any, expected: Any) -> Decimal:
    return _number(actual) - _number(expected)


def _decimal_radial_squared(dx: Decimal, dy: Decimal) -> Decimal:
    return dx * dx + dy * dy


def _canonical_float(value: Decimal) -> float:
    result = float(value)
    return 0.0 if result == 0 else result


def canonical_scalar_delta(actual: int | float, expected: int | float) -> float:
    """Canonical report delta, computed from the decimal forms of the raw inputs."""
    with localcontext(Context(prec=1600)):
        return _canonical_float(_decimal_scalar_delta(actual, expected))


def canonical_radial_delta(actual_xy: tuple[float, float], expected_xy: tuple[float, float]) -> float:
    """Canonical report XY distance, rounded to a float only once."""
    with localcontext(Context(prec=1600)):
        dx, dy = (_decimal_scalar_delta(a, e) for a, e in zip(actual_xy, expected_xy, strict=True))
        return _canonical_float(_decimal_radial_squared(dx, dy).sqrt())


def _raw_delta(delta: float | None, actual: Any, expected: Any) -> Decimal:
    difference = _decimal_scalar_delta(actual, expected)
    _number(delta)
    _require(delta == _canonical_float(difference), "Reported delta differs from the canonical raw observation")
    return difference


def _named_items(items: list[MeasurementItem], required: set[str]) -> dict[str, MeasurementItem]:
    by_name = {item.name: item for item in items}
    _require(len(by_name) == len(items) and required <= by_name.keys(), "Missing or duplicate measurement items")
    return by_name


def _real_version(version: str) -> bool:
    return version.strip().lower() not in {"", "unknown", "not_installed"}


def raw_worker_counts(worker: str, observation: dict[str, Any] | None) -> tuple[int, int]:
    """Count the validated geometric observations in either worker's wire format."""
    _require(isinstance(observation, dict), f"{worker} requires a raw observation")
    if worker == WORKER_NAMES["worker_a"]:
        return WorkerAObservation.model_validate(observation).counts
    return WorkerBObservation.model_validate(observation).counts


def _report_observations(
    inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic],
) -> tuple[WorkerAObservation | None, WorkerBObservation | None]:
    observations = []
    for label, model in (("worker_a", WorkerAObservation), ("worker_b", WorkerBObservation)):
        diag = diagnostics.get(label)
        raw = diag.observation if diag else None
        if raw is None:
            _require(diag is None or (diag.observed_hole_count is None and diag.observed_solid_count is None),
                     f"{label} requires a raw observation")
            observations.append(None)
            continue
        _require(diag.worker == WORKER_NAMES[label], f"{label} raw observation has the wrong worker identity")
        parsed = model.model_validate(raw)
        if diag.status == "ok" or diag.observed_hole_count is not None or diag.observed_solid_count is not None:
            _require(parsed.counts == (diag.observed_hole_count, diag.observed_solid_count),
                     f"{label} raw observation conflicts with its summary")
        # Observations of different STEP bytes may be logged but cannot support any judgment.
        usable = diag.status == "ok" or (label == "worker_b" and diag.status == "unsupported")
        available = diag.ran and diag.exit_code == 0 and usable and not diag.timed_out
        matching_digest = bool(inputs.step_sha256 and diag.observed_step_sha256 == inputs.step_sha256)
        observations.append(parsed if available and matching_digest else None)
    return tuple(observations)


def eligible_hole_pairs(
    inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic],
    a: WorkerAObservation | None, b: WorkerBObservation | None,
):
    """Shared fail-closed admission for generated and revalidated hole findings."""
    from .matching import HoleMatchingError, reconcile_holes

    if (inputs.step_length_unit != "mm" or not re.fullmatch(SHA256_PATTERN, inputs.step_sha256 or "")
            or any(label not in diagnostics or diagnostics[label].status != "ok"
                   or not diagnostics[label].ran or diagnostics[label].timed_out
                   or diagnostics[label].exit_code != 0
                   or diagnostics[label].observed_step_sha256 != inputs.step_sha256 for label in WORKER_NAMES)):
        raise HoleMatchingError("Hole checks require complete same-STEP worker evidence in mm")
    if (a is None or b is None or not a.valid or not b.inspection.topology_valid
            or not b.supplement.all_shells_closed or b.inspection.volume_mm3 <= 0
            or a.solids != 1 or b.inspection.solid_count != 1):
        raise HoleMatchingError("Dual-source geometry checks require one valid, closed solid")
    if b.supplement.non_z_cylindrical_face_count:
        raise HoleMatchingError("Measured cylindrical axis exceeds the supported Z angular threshold")
    if b.has_unsupported_surfaces:
        raise HoleMatchingError(
            "Unsupported STEP surface or cone without a complete coaxial countersink and through pilot"
        )
    # A reported surface census must account for every cylinder, even if an
    # upstream partial-arc list was dropped. Old typed reports need not carry a
    # census for supported outlines, but unknown outlines cannot use that fallback.
    counts = b.inspection.surface_type_counts
    if counts is None and not a.outline.profiles:
        raise HoleMatchingError("Unknown exterior requires a complete cylindrical surface census")
    if counts is not None:
        cylindrical_faces = sum(h.face_count + (h.recess_face_count if h.kind == "counterbore" else 0)
                                for h in b.supplement.raw_holes)
        cylindrical_faces += sum(wall.face_count for wall in b.supplement.outer_cylinders)
        if counts.get("cylinder", 0) != cylindrical_faces:
            raise HoleMatchingError("Cylindrical surface census does not match the classified walls")
    partial_exterior = any(not wall.is_full_360 or not wall.continuous_cap_to_cap
                           for wall in b.supplement.outer_cylinders)
    if (b.has_unresolved_fillet_arcs or partial_exterior) and not b.isolated_exterior_arcs(a):
        raise HoleMatchingError("Observed fillet arcs are outside the supported hole verification scope")
    return reconcile_holes(a.holes, b.supplement.raw_holes)


def _reliable_hole_count(inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic]) -> int | None:
    from .matching import HoleMatchingError

    a, b = _report_observations(inputs, diagnostics)
    try:
        return len(eligible_hole_pairs(inputs, diagnostics, a, b))
    except HoleMatchingError:
        return None


def _has_reliable_zero_hole_observations(
    inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic],
) -> bool:
    return (
        inputs.step_length_unit == "mm"
        and bool(re.fullmatch(SHA256_PATTERN, inputs.step_sha256 or ""))
        and _reliable_hole_count(inputs, diagnostics) == 0
    )


def can_certify_zero_hole_deficit(
    spec: SpecificationV01, inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic],
) -> bool:
    """Apply the same zero-hole failure rule to generation and spec-bound validation."""
    return (
        spec.topology.solid_count == 1 and bool(spec.holes)
        and _has_reliable_zero_hole_observations(inputs, diagnostics)
    )


def _validate_pass_evidence(
    report: VerificationReport, a: WorkerAObservation | None, b: WorkerBObservation | None,
) -> None:
    checks = report.checks
    for digest in (report.inputs.step_sha256, report.inputs.spec_sha256):
        _require(digest and re.fullmatch(SHA256_PATTERN, digest), "PASS requires both SHA-256 digests")
    _require(report.inputs.step_length_unit == "mm", "PASS requires explicit mm STEP units")
    for name in PASS_DEPENDENCIES:
        _require(_real_version(report.dependency_versions.get(name, "")), f"PASS requires version of {name}")
    _require(a is not None and b is not None, "PASS requires a raw observation from both workers")
    assert a is not None and b is not None
    topology = checks.topology.measured
    count = checks.hole_positions.expected_count
    _require(a.counts == b.counts == (count, topology.solid_count), "PASS observation counts contradict the report")
    for label, packages in WORKER_VERSIONS.items():
        diag = report.worker_diagnostics[label]
        _require(diag.status == "ok", f"PASS requires successful {label} diagnostics")
        _require(
            set(diag.runtime_versions) == set(packages)
            and all(diag.runtime_versions[pkg] == report.dependency_versions[pkg] for pkg in packages),
            f"{label} runtime versions contradict the report",
        )
    _require(topology.solid_count == 1 and a.valid, "Overall PASS requires one valid solid")
    _named_items(checks.topology.items, set(OPTIONAL_TOPOLOGY_ITEMS))
    _require(
        set(report.unverified_items) <= {f"topology.{name}" for name in OPTIONAL_TOPOLOGY_ITEMS},
        "Mandatory checks cannot be unverified",
    )
    for item in checks.topology.items:
        path = f"topology.{item.name}"
        if item.status == CheckStatus.NOT_VERIFIED:
            _require(path in report.unverified_items and any(
                warning.split(maxsplit=1)[0].rstrip(":") == path
                for warning in report.unverified_warnings if warning.strip()
            ), f"Missing unverified item or warning for {path}")
        else:
            _require(path not in report.unverified_items, f"Inconsistent verification status for {path}")


def _validate_local_pass_evidence(
    checks: FiveChecks, a: WorkerAObservation | None, b: WorkerBObservation | None,
) -> None:
    positions, diameters = checks.hole_positions, checks.hole_diameters
    position_pass = positions.status == CheckStatus.PASS
    diameter_pass = diameters.status == CheckStatus.PASS
    if checks.dimensions.status == CheckStatus.PASS:
        _require(checks.dimensions.items, "A passing dimensions check requires measured items")
    if position_pass or diameter_pass:
        _require(a is not None and b is not None, "Passing hole checks require a raw observation from both workers")
        assert a is not None and b is not None
        _require(not b.has_unsupported_surfaces, "Passing hole checks require every cone to match a countersink")
        _require(b.supplement.non_z_cylindrical_face_count == 0,
                 "Passing hole checks cannot hide non-Z cylindrical faces")
        if position_pass:
            count = positions.expected_count
            _require(count is not None and count == positions.actual_count == len(positions.holes)
                     == a.counts[0] == b.counts[0] and not positions.extra_holes and positions.ambiguity_detail is None,
                     "A passing hole_positions check requires complete, unambiguous counts and findings")
            if count == 0:
                _require({"holes", "extra_holes"} <= positions.model_fields_set,
                         "A zero-hole position PASS requires explicit empty observations")
        if diameter_pass:
            accounted = len(diameters.holes) + len(positions.extra_holes)
            _require(a.counts[0] == b.counts[0] and b.counts[0] in {len(diameters.holes), accounted},
                     "A passing hole_diameters check requires all measured hole diameters")
            if not diameters.holes:
                _require("holes" in diameters.model_fields_set, "A zero-hole diameter PASS requires explicit evidence")

    topology = checks.topology.measured
    if checks.topology.status == CheckStatus.PASS:
        _named_items(checks.topology.items, {"solid_count", "closed_shell"})
        _require(
            all(v is not None for v in topology.model_dump().values())
            and topology.solid_count >= 1 and topology.shell_count >= 1
            and topology.free_shell_count == topology.free_face_count == 0 and topology.all_shells_closed is True,
            "A passing topology check requires complete counts and closed shells",
        )
        _require(a is None or a.solids == topology.solid_count,
                 "A passing topology check cannot contradict Worker A solid count")
    if checks.solid_validity.status == CheckStatus.PASS:
        _named_items(checks.solid_validity.items, {"occt_valid", "positive_volume", "closed_shell"})
        validity = checks.solid_validity.measured
        _require(validity.occt_valid is True and validity.all_shells_closed is True
                 and _number(validity.volume_mm3) > 0,
                 "A passing solid_validity check requires measured validity, positive volume, and closed shells")
        _require(a is None or a.valid, "A passing solid_validity check cannot contradict Worker A validity")


def derive_spec_expectations(spec: SpecificationV01) -> tuple[
    dict[str, tuple[float | None, float | None]], dict[str, dict[str, Any]], dict[str, int | None],
]:
    """Build the canonical dimension, per-hole and topology expectations from a validated spec."""
    dims = spec.dimensions
    minimum, maximum = spec.expected_bbox_mm()
    nominal = {"thickness": (dims.thickness_mm, dims.tolerances.thickness_mm)}
    if spec.part_type == "rectangular_plate":
        envelope = dims.tolerances.envelope_mm
        nominal.update({f"bbox_{side}_{axis}": (value, envelope)
                        for side, point in (("min", minimum), ("max", maximum))
                        for axis, value in zip("xyz", point, strict=True)})
        nominal.update(length_x=(dims.length_x_mm, envelope), width_y=(dims.width_y_mm, envelope))
    else:
        assert dims.center_xy_mm is not None
        center_tol = dims.tolerances.center_xy_mm
        nominal.update(
            outer_diameter=(dims.outer_diameter_mm, dims.tolerances.outer_diameter_mm),
            center_x=(dims.center_xy_mm[0], center_tol), center_y=(dims.center_xy_mm[1], center_tol),
            z_min=(minimum[2], dims.tolerances.thickness_mm), z_max=(maximum[2], dims.tolerances.thickness_mm),
        )
    holes = {}
    for hole in spec.holes:
        position, diameter, depth = spec.effective_hole_tolerances(hole)
        holes[hole.id] = dict(
            kind=hole.kind, xy=(hole.x_mm, hole.y_mm), axis=hole.axis_vector, diameter=hole.diameter_mm,
            depth=hole.measured_depth_mm, opening=hole.opening, position_tolerance=position,
            outer_diameter=hole.outer_diameter_mm, outer_tolerance=diameter if hole.kind in RECESSED_KINDS else None,
            angle=hole.countersink_angle_deg, angle_tolerance=spec.effective_angle_tolerance(hole),
            diameter_tolerance=diameter, depth_tolerance=depth,
        )
    topology = {name: getattr(spec.topology, name) for name in ("solid_count", *OPTIONAL_TOPOLOGY_ITEMS)}
    return nominal, holes, topology


def _validate_bound_spec(report: VerificationReport, binding: SpecBinding) -> None:
    spec = binding.spec
    checks = report.checks
    dimensions_pass = checks.dimensions.status == CheckStatus.PASS
    nominal, nominal_holes, nominal_topology = derive_spec_expectations(spec)
    items = _named_items(checks.dimensions.items, set(nominal) if dimensions_pass else set())
    _require(items.keys() <= nominal.keys(), "Unexpected dimension items")
    for name, item in items.items():
        expected, tolerance = nominal[name]
        _require(item.expected == expected and item.tolerance == tolerance,
                 f"{name} nominal value or tolerance contradicts specification")
    if dimensions_pass and spec.part_type == "circular_flange":
        _require(checks.dimensions.outer_cylinder_is_full_360 is True
                 and checks.dimensions.outer_cylinder_continuous_cap_to_cap is True,
                 "Flange requires full cylindrical wall and cap-to-cap continuity")
        x, y = items["center_x"], items["center_y"]
        dx, dy = _number(x.actual) - _number(x.expected), _number(y.actual) - _number(y.expected)
        _require(dx * dx + dy * dy <= _limit(x.tolerance) ** 2, "Raw flange center XY exceeds radial tolerance")

    positions = checks.hole_positions
    if spec.topology.solid_count > 1:
        _require(positions.status == checks.hole_diameters.status == CheckStatus.UNSUPPORTED
                 and not any(item.issue_kind == "missing" for item in positions.holes),
                 MULTISOLID_HOLE_CHECK_REASON)
    _require(positions.expected_count is None or positions.expected_count == len(nominal_holes),
             "Expected hole count contradicts specification")
    pos_ids = {item.hole_id for item in positions.holes}
    dia_ids = {item.hole_id for item in checks.hole_diameters.holes}
    _require(
        len(pos_ids) == len(positions.holes) and len(dia_ids) == len(checks.hole_diameters.holes)
        and (pos_ids | dia_ids) <= nominal_holes.keys(),
        "Unexpected or duplicate hole identifiers",
    )
    if positions.status == CheckStatus.PASS:
        _require(positions.expected_count == len(nominal_holes) and pos_ids == nominal_holes.keys(),
                 "A passing hole_positions check must cover the exact spec hole IDs and count")
    if checks.hole_diameters.status == CheckStatus.PASS:
        _require(dia_ids == nominal_holes.keys(), "A passing hole_diameters check must cover the exact spec hole IDs")
    if nominal_holes and spec.topology.solid_count == 1:
        can_certify_zero = can_certify_zero_hole_deficit(spec, report.inputs, report.worker_diagnostics)
        missing = sum(hole.status == CheckStatus.FAIL and hole.issue_kind == "missing" for hole in positions.holes)
        if missing:
            _require(positions.actual_count is not None
                     and positions.actual_count - len(positions.extra_holes) < len(nominal_holes),
                     "Missing hole requires a traceable count deficit against the bound spec")
            if positions.actual_count == 0:
                _require(can_certify_zero, "Zero-hole missing failure requires a certifiable bound deficit")
        observed = 0 if can_certify_zero else None
        if positions.actual_count:
            reliable_count = _reliable_hole_count(report.inputs, report.worker_diagnostics)
            if positions.actual_count == reliable_count:
                observed = reliable_count
        if observed is not None and observed < len(nominal_holes):
            _require(
                positions.status == checks.hole_diameters.status == CheckStatus.FAIL
                and missing >= len(nominal_holes) - observed,
                "A reliable count deficit requires missing-hole failure facts in both hole checks",
            )
    for pos in positions.holes:
        hole = nominal_holes[pos.hole_id]
        _require(
            pos.kind == hole["kind"] and pos.expected_axis == hole["axis"] and pos.expected_xy_mm == hole["xy"]
            and pos.position_tolerance_mm == hole["position_tolerance"] and pos.expected_depth_mm == hole["depth"]
            and pos.expected_angle_deg == hole["angle"] and pos.angle_tolerance_deg == hole["angle_tolerance"]
            and pos.depth_tolerance_mm == hole["depth_tolerance"] and pos.expected_opening == hole["opening"],
            f"{pos.hole_id} nominal position, axis, opening, depth or tolerance contradicts specification",
        )
        if pos.status == CheckStatus.PASS and hole["kind"] != "through":
            _require(pos.actual_opening == hole["opening"], f"{pos.hole_id} actual opening contradicts specification")
    for dia in checks.hole_diameters.holes:
        hole = nominal_holes[dia.hole_id]
        _require(dia.expected_outer_diameter_mm == hole["outer_diameter"]
                 and dia.outer_diameter_tolerance_mm == hole["outer_tolerance"],
                 f"{dia.hole_id} outer diameter or tolerance contradicts specification")
        _require(dia.expected_mm == hole["diameter"] and dia.tolerance_mm == hole["diameter_tolerance"],
                 f"{dia.hole_id} nominal diameter or tolerance contradicts specification")

    required_topology = {"closed_shell", *(name for name, count in nominal_topology.items() if count is not None)}
    topology = _named_items(
        checks.topology.items, required_topology if checks.topology.status == CheckStatus.PASS else set(),
    )
    _require(topology.keys() <= nominal_topology.keys() | {"closed_shell"}, "Unexpected topology items")
    for name, item in topology.items():
        if name == "closed_shell":
            _require(item.expected is True, "Shell closure is required by specification")
            continue
        count = nominal_topology[name]
        _require(item.expected == count and ((item.status == CheckStatus.NOT_VERIFIED) == (count is None))
                 and (item.tolerance is None if count is None else item.tolerance in (None, 0)),
                 f"topology.{name} expectation or status contradicts specification")
    validity = _named_items(checks.solid_validity.items, set())
    _require(validity.keys() <= {"positive_volume", "closed_shell", "occt_valid"}, "Unexpected solid-validity items")
    for name, item in validity.items():
        expected = 0 if name == "positive_volume" else True
        _require(item.expected == expected and item.tolerance in EXACT_TOLERANCE_VALUES,
                 f"solid_validity.{name} expectation contradicts specification")
    _require(checks.completeness.mode == spec.completeness,
             "completeness mode contradicts the bound specification")
    from .completeness import evaluate_completeness

    _a, b = _report_observations(report.inputs, report.worker_diagnostics)
    expected_completeness = evaluate_completeness(spec, b, report.worker_diagnostics)
    _require(
        checks.completeness.model_dump(mode="json") == expected_completeness.model_dump(mode="json"),
        "completeness evidence or verdict contradicts the bound specification and raw Worker B observation",
    )


def _require_unmeasured_child(child: MeasurementItem | HolePositionEvidence | HoleDiameterEvidence) -> None:
    observed_fields = ("actual", "delta", "actual_axis", "actual_opening", "actual_xy_mm", "actual_depth_mm",
                       "delta_x_mm", "delta_y_mm", "radial_delta_mm", "delta_depth_mm", "actual_mm", "delta_mm",
                       "actual_angle_deg", "delta_angle_deg", "actual_outer_diameter_mm", "delta_outer_diameter_mm",
                       "angular_coverage_deg", "merged_face_count", "worker_a_hole_index", "worker_b_hole_index")
    _require(all(getattr(child, field, None) is None for field in observed_fields),
             "An unmeasured check item cannot carry actual measurements")


def _claim_status(status: CheckStatus, passes: bool, name: str) -> None:
    _require(status == (CheckStatus.PASS if passes else CheckStatus.FAIL),
             f"{name} status contradicts its measured evidence")


def _measurement_passes(item: MeasurementItem) -> bool:
    if item.name in BOOLEAN_MEASUREMENTS:
        _require(type(item.actual) is bool and type(item.expected) is bool, f"{item.name} requires boolean evidence")
        _require(item.delta == int(item.actual) - int(item.expected), f"{item.name} delta contradicts boolean evidence")
        return item.actual == item.expected
    delta = _raw_delta(item.delta, item.actual, item.expected)
    if item.name == "positive_volume":
        return _number(item.actual) > _number(item.expected)
    if item.name in {"solid_count", "face_count", "edge_count"}:
        return delta == 0
    return abs(delta) <= _limit(item.tolerance)


def _raw_index(index: int | None, length: int, source: str) -> int:
    if index is None and length == 1:
        return 0
    _require(type(index) is int and 0 <= index < length, f"{source} requires a valid explicit observation index")
    assert index is not None
    return index


def _bbox_dimensions(low: Sequence[float], high: Sequence[float]) -> dict[str, Decimal]:
    dimensions = {f"bbox_{side}_{axis}": _number(value)
                  for side, point in (("min", low), ("max", high))
                  for axis, value in zip("xyz", point, strict=True)}
    return {
        **dimensions,
        "length_x": _decimal_scalar_delta(high[0], low[0]),
        "width_y": _decimal_scalar_delta(high[1], low[1]),
        "thickness": _decimal_scalar_delta(high[2], low[2]),
        "z_min": _number(low[2]),
        "z_max": _number(high[2]),
    }


def _dimension_actuals(check: DimensionsCheck, b: WorkerBObservation | None) -> dict[str, Any]:
    names = {item.name for item in check.items if item.status in {CheckStatus.PASS, CheckStatus.FAIL}}
    flags = (check.outer_cylinder_is_full_360, check.outer_cylinder_continuous_cap_to_cap)
    if not names and flags == (None, None) and check.worker_b_outer_cylinder_index is None:
        return {}
    _require(b is not None, "Dimension findings require a matching Worker B raw observation")
    assert b is not None
    supp = b.supplement
    dimensions: dict[str, Any] = {"thickness": supp.external_cap_thickness_mm}
    low, high = supp.exact_bbox_min_mm, supp.exact_bbox_max_mm
    if low is not None and high is not None:
        dimensions.update(
            (name, _canonical_float(value))
            for name, value in _bbox_dimensions(low, high).items()
            if name.startswith("bbox_") or name in {"length_x", "width_y"}
        )
    cylinder_names = {"outer_diameter", "center_x", "center_y", "z_min", "z_max"}
    if names & cylinder_names or flags != (None, None) or check.worker_b_outer_cylinder_index is not None:
        if (not supp.outer_cylinders and check.worker_b_outer_cylinder_index is None
                and all(flag is not True for flag in flags)):
            return dimensions
        cylinder = supp.outer_cylinders[_raw_index(check.worker_b_outer_cylinder_index,
                                                   len(supp.outer_cylinders), "Worker B outer cylinder")]
        _require(flags[0] is None or flags[0] == cylinder.is_full_360,
                 "Reported full-circle flag contradicts Worker B outer cylinder")
        _require(flags[1] is None or flags[1] == cylinder.continuous_cap_to_cap,
                 "Reported cap continuity contradicts Worker B outer cylinder")
        if check.status == CheckStatus.PASS:
            _require(cylinder.is_full_360 and cylinder.continuous_cap_to_cap and not cylinder.has_inner_cutout,
                     "Worker B outer cylinder cannot certify full closure")
        dimensions.update(outer_diameter=cylinder.diameter_mm, center_x=cylinder.center_xy_mm[0],
                          center_y=cylinder.center_xy_mm[1], z_min=cylinder.z_min_mm, z_max=cylinder.z_max_mm)
    return dimensions


def _dimension_sources(a: WorkerAObservation | None, b: WorkerBObservation) -> dict[str, list[Decimal]]:
    """Collect independent raw extents without assigning features or selecting a favorable source."""
    sources = defaultdict(list)

    def record(values: dict[str, Decimal]) -> None:
        for name, value in values.items():
            sources[name].append(value)

    def caps(low: float, high: float) -> None:
        span = _decimal_scalar_delta(high, low)
        record(dict(thickness=span, bbox_min_z=_number(low), bbox_max_z=_number(high),
                    z_min=_number(low), z_max=_number(high)))

    box = b.inspection.bbox_mm
    record(_bbox_dimensions(box.min_mm, box.max_mm))
    supp = b.supplement
    if supp.exact_bbox_min_mm is not None and supp.exact_bbox_max_mm is not None:
        record(_bbox_dimensions(supp.exact_bbox_min_mm, supp.exact_bbox_max_mm))
    for low, high in [(box.min_mm, box.max_mm), (supp.exact_bbox_min_mm, supp.exact_bbox_max_mm)]:
        if low is not None and high is not None:
            record(dict(outer_diameter=_decimal_scalar_delta(high[0], low[0]),
                        center_x=(_number(high[0]) + _number(low[0])) / 2,
                        center_y=(_number(high[1]) + _number(low[1])) / 2))
            record(dict(outer_diameter=_decimal_scalar_delta(high[1], low[1])))
    if supp.external_bottom_cap_z_mm is not None and supp.external_top_cap_z_mm is not None:
        caps(supp.external_bottom_cap_z_mm, supp.external_top_cap_z_mm)
    if a is None:
        return sources
    outline = a.outline
    if outline.planes_z is not None:
        caps(*outline.planes_z)
    for profile in outline.profiles or ():
        if profile.type == "circle" and profile.center is not None and profile.radius is not None:
            record(dict(outer_diameter=2 * _number(profile.radius), center_x=_number(profile.center[0]),
                        center_y=_number(profile.center[1])))
        if profile.type == "polygon" and profile.vertices:
            xs, ys = zip(*profile.vertices, strict=True)
            low_x, high_x, low_y, high_y = min(xs), max(xs), min(ys), max(ys)
            record(dict(bbox_min_x=_number(low_x), bbox_max_x=_number(high_x),
                        bbox_min_y=_number(low_y), bbox_max_y=_number(high_y),
                        length_x=_decimal_scalar_delta(high_x, low_x), width_y=_decimal_scalar_delta(high_y, low_y)))
    return sources


def _validate_dimension_agreement(
    check: DimensionsCheck, a: WorkerAObservation | None, b: WorkerBObservation,
) -> None:
    measured = {item.name: item for item in check.items
                if item.status in {CheckStatus.PASS, CheckStatus.FAIL} and item.actual is not None}
    if not measured:
        return
    sources = _dimension_sources(a, b)
    threshold = Decimal(str(DUAL_SOURCE_CONFLICT_THRESHOLD_MM))
    joint_center = {"center_x", "center_y"} <= measured.keys()
    for name, item in measured.items():
        if joint_center and name in {"center_x", "center_y"}:
            continue
        values = [_number(item.actual), *sources.get(name, ())]
        _require(max(values) - min(values) <= threshold,
                 f"Dimension {name} sources conflict beyond 0.001 mm and require UNSUPPORTED")
        expected, boundary = _number(item.expected), _limit(item.tolerance)
        _require(len({abs(value - expected) <= boundary for value in values}) == 1,
                 f"Dimension {name} sources straddle tolerance and require UNSUPPORTED")
    if joint_center:
        x, y = measured["center_x"], measured["center_y"]
        points = [(_number(x.actual), _number(y.actual)),
                  *zip(sources.get("center_x", ()), sources.get("center_y", ()), strict=True)]
        _require(all(_decimal_radial_squared(px - qx, py - qy) <= threshold ** 2
                     for (px, py), (qx, qy) in combinations(points, 2)),
                 "Flange center XY sources conflict beyond 0.001 mm and require UNSUPPORTED")
        ex, ey, boundary = _number(x.expected), _number(y.expected), _limit(x.tolerance) ** 2
        _require(len({_decimal_radial_squared(px - ex, py - ey) <= boundary for px, py in points}) == 1,
                 "Flange center XY sources straddle tolerance and require UNSUPPORTED")


def _require_source_measurements(values: dict[str, Any], raw: dict[str, Any], scope: str) -> None:
    for name, value in values.items():
        if value is not None:
            _require(name in raw and value == raw[name], f"{scope}.{name} contradicts matching Worker B evidence")


def _within(value: Any, expected: Any, tolerance: float | None) -> bool:
    return abs(_decimal_scalar_delta(value, expected)) <= _limit(tolerance)


def _dual_scalar(a: float, b: float, expected: float, tolerance: float) -> bool:
    _require(abs(_decimal_scalar_delta(a, b)) <= Decimal(str(DUAL_SOURCE_CONFLICT_THRESHOLD_MM)),
             "Referenced hole observations disagree beyond the dual-source threshold")
    passes = _within(b, expected, tolerance)
    _require(_within(a, expected, tolerance) == passes, "Referenced hole observations straddle the tolerance boundary")
    return passes


def _position_passes(hole: HolePositionEvidence, a: WorkerAHole, b: RawHoleObservation) -> bool:
    _require(hole.actual_xy_mm == b.center_xy_mm and hole.actual_axis == b.axis,
             "Reported XY or axis contradicts the referenced Worker B raw hole")
    _require(a.type == b.kind and is_measured_z_axis(a.axis) and is_measured_z_axis(b.axis),
             "Referenced raw hole kinds or axes disagree with supported evidence")
    dx = _raw_delta(hole.delta_x_mm, b.center_xy_mm[0], hole.expected_xy_mm[0])
    dy = _raw_delta(hole.delta_y_mm, b.center_xy_mm[1], hole.expected_xy_mm[1])
    radial = _decimal_radial_squared(dx, dy)
    _require(hole.radial_delta_mm == _canonical_float(radial.sqrt()),
             "Reported radial delta differs from canonical raw XY")
    threshold = Decimal(str(DUAL_SOURCE_CONFLICT_THRESHOLD_MM))
    _require(_decimal_radial_squared(_decimal_scalar_delta(a.x, b.center_xy_mm[0]),
                                     _decimal_scalar_delta(a.y, b.center_xy_mm[1])) <= threshold ** 2,
             "Referenced hole XY observations disagree beyond the dual-source threshold")
    edge = _limit(hole.position_tolerance_mm) ** 2
    a_radial = _decimal_radial_squared(_decimal_scalar_delta(a.x, hole.expected_xy_mm[0]),
                                       _decimal_scalar_delta(a.y, hole.expected_xy_mm[1]))
    _require((a_radial <= edge) == (radial <= edge), "Referenced hole XY straddles the tolerance boundary")
    depth = b.depth_mm if b.kind == "blind" else b.recess_depth_mm if b.kind == "counterbore" else None
    _require(hole.actual_depth_mm == depth and (depth is not None or hole.delta_depth_mm is None),
             "Reported depth contradicts the referenced Worker B raw hole")
    _require(hole.actual_opening == b.opening and (b.kind == "through" or a.opening == b.opening),
             "Reported opening contradicts the referenced raw hole")
    if b.kind != "countersink":
        _require(hole.actual_angle_deg is None and hole.delta_angle_deg is None, "Unexpected cone angle")
    if hole.kind != b.kind:
        _require(hole.kind not in RECESSED_KINDS and b.kind not in RECESSED_KINDS,
                 "Mismatched recess structure cannot be measured")
        _require(hole.delta_depth_mm is None, "A hole of the wrong kind cannot carry a comparable depth delta")
        return False
    if b.kind == "through":
        return radial <= edge
    if b.kind == "countersink":
        _require(hole.actual_angle_deg == 2 * b.semi_angle_deg, "Reported angle contradicts the cone half-angle")
        _raw_delta(hole.delta_angle_deg, hole.actual_angle_deg, hole.expected_angle_deg)
        # Compare half-angles with half the included-angle tolerance and guard.
        half_limit = _limit(hole.angle_tolerance_deg) / 2
        shape_ok = abs(_number(b.semi_angle_deg) - _number(hole.expected_angle_deg) / 2) <= half_limit
        _require(_within(a.angle_deg, hole.expected_angle_deg, hole.angle_tolerance_deg) == shape_ok,
                 "Cone measurements straddle the angular tolerance boundary")
    else:
        _raw_delta(hole.delta_depth_mm, depth, hole.expected_depth_mm)
        depth_a = a.stages[0].depth if b.kind == "counterbore" else a.depth
        shape_ok = _dual_scalar(depth_a, depth, hole.expected_depth_mm, hole.depth_tolerance_mm)
    return radial <= edge and shape_ok and hole.expected_opening == b.opening


def _diameter_passes(hole: HoleDiameterEvidence, a: WorkerAHole, b: RawHoleObservation) -> bool:
    _require(hole.actual_mm == b.diameter_mm, "Reported diameter contradicts the referenced Worker B raw hole")
    _raw_delta(hole.delta_mm, b.diameter_mm, hole.expected_mm)
    pilot_ok = _dual_scalar(a.bore_diameter_mm, b.diameter_mm, hole.expected_mm, hole.tolerance_mm)
    _require(hole.actual_outer_diameter_mm == b.outer_diameter_mm, "Reported recess diameter contradicts Worker B")
    if b.kind not in RECESSED_KINDS:
        _require(hole.expected_outer_diameter_mm is None and hole.delta_outer_diameter_mm is None,
                 "Unexpected recess diameter")
        return pilot_ok
    _raw_delta(hole.delta_outer_diameter_mm, b.outer_diameter_mm, hole.expected_outer_diameter_mm)
    outer_ok = _dual_scalar(a.diameter, b.outer_diameter_mm, hole.expected_outer_diameter_mm,
                            hole.outer_diameter_tolerance_mm)
    return pilot_ok and outer_ok


def _validate_hole_items(checks: FiveChecks, a: WorkerAObservation | None, b: WorkerBObservation | None) -> None:
    pos, dia = checks.hole_positions, checks.hole_diameters
    if pos.actual_count is not None:
        _require(a is not None and b is not None and pos.actual_count == a.counts[0] == b.counts[0],
                 "Raw hole count conflicts with report measurements")
    findings = {CheckStatus.PASS, CheckStatus.FAIL}
    missing_ids = {
        hole.hole_id for hole in pos.holes if hole.status == CheckStatus.FAIL and hole.issue_kind == "missing"
    }
    position_ids = {hole.hole_id for hole in pos.holes}
    diameter_ids = {hole.hole_id for hole in dia.holes}
    _require(len(position_ids) == len(pos.holes) and len(diameter_ids) == len(dia.holes), "Duplicate hole IDs")
    refs = {}
    owners_a: dict[int, str] = {}
    owners_b: dict[int, str] = {}
    for table in (pos.holes, dia.holes):
        for hole in table:
            if hole.status not in findings:
                _require_unmeasured_child(hole)
                continue
            _source(hole.evidence_source)
            if hole.hole_id in missing_ids:
                _require(hole.status == CheckStatus.FAIL, "A documented missing hole cannot pass")
                _require_unmeasured_child(hole)
                _require(pos.actual_count is not None and (pos.expected_count is None
                         or pos.actual_count - len(pos.extra_holes) < pos.expected_count),
                         "Missing hole requires a traceable count deficit")
                continue
            _require(a is not None and b is not None, "Measured hole results require both matching worker observations")
            assert a is not None and b is not None
            ai = _raw_index(hole.worker_a_hole_index, len(a.holes), "Worker A hole")
            bi = _raw_index(hole.worker_b_hole_index, len(b.supplement.raw_holes), "Worker B hole")
            _require(refs.setdefault(hole.hole_id, (ai, bi)) == (ai, bi),
                     "Position and diameter must reference the same raw hole pair")
            _require(owners_a.setdefault(ai, hole.hole_id) == hole.hole_id
                     and owners_b.setdefault(bi, hole.hole_id) == hole.hole_id,
                     "Raw hole indices cannot be reused across tables for different spec holes")
            raw_a, raw_b = a.holes[ai], b.supplement.raw_holes[bi]
            _require(raw_b.is_full_360 and raw_b.continuous_axial_wall,
                     "A measured hole finding requires a complete Worker B raw bore wall")
            if raw_a.type in RECESSED_KINDS or raw_b.kind in RECESSED_KINDS:
                _require(recess_agrees(raw_a, raw_b), "Recess findings require matching two-stage observations")
            if isinstance(hole, HolePositionEvidence):
                passes = _position_passes(hole, raw_a, raw_b)
            else:
                passes = _diameter_passes(hole, raw_a, raw_b)
            _claim_status(hole.status, passes, hole.hole_id)
    linked_missing = {item.hole_id for item in dia.holes if item.status == CheckStatus.FAIL and item.actual_mm is None}
    _require(missing_ids == linked_missing, "Missing position and diameter findings must be linked")
    for extra in pos.extra_holes:
        _source(extra.evidence_source)
        _require(pos.status == CheckStatus.FAIL and b is not None,
                 "Extra hole requires a failed check and Worker B evidence")
        assert b is not None
        index = _raw_index(extra.worker_b_hole_index, len(b.supplement.raw_holes), "Worker B extra hole")
        raw = b.supplement.raw_holes[index]
        _require(index not in owners_b and extra.actual_xy_mm == raw.center_xy_mm
                 and extra.diameter_mm == raw.diameter_mm and extra.kind == raw.kind and extra.axis == raw.axis
                 and (extra.depth_mm is None or extra.depth_mm == raw.depth_mm),
                 "Extra hole contradicts the referenced Worker B observation")
        owners_b[index] = '<extra hole>'


def _joint_center_passes(check: DimensionsCheck) -> bool | None:
    center = {item.name: item for item in check.items if item.name in {"center_x", "center_y"}
              and item.status in {CheckStatus.PASS, CheckStatus.FAIL}}
    if len(center) != 2:
        return None
    x, y = center["center_x"], center["center_y"]
    _require(x.tolerance == y.tolerance, "Flange XY components require the same radial tolerance")
    dx = _raw_delta(x.delta, x.actual, x.expected)
    dy = _raw_delta(y.delta, y.actual, y.expected)
    return _decimal_radial_squared(dx, dy) <= _limit(x.tolerance) ** 2


def _validate_item_evidence(checks: FiveChecks, a: WorkerAObservation | None, b: WorkerBObservation | None) -> None:
    topology = b.topology_values() if b is not None else {}
    validity = b.validity_values() if b is not None else {}
    _require_source_measurements(checks.topology.measured.model_dump(), topology, "topology")
    _require_source_measurements(checks.solid_validity.measured.model_dump(), validity, "solid_validity")
    topology["closed_shell"] = topology.get("all_shells_closed")
    validity.update(closed_shell=validity.get("all_shells_closed"), positive_volume=validity.get("volume_mm3"))
    dimensions = _dimension_actuals(checks.dimensions, b)
    if b is not None:
        _validate_dimension_agreement(checks.dimensions, a, b)
    center_passes = _joint_center_passes(checks.dimensions)
    for check, raw, exact_items in (
        (checks.dimensions, dimensions, ()),
        (checks.topology, topology, TOPOLOGY_ITEMS_WITHOUT_TOLERANCE),
        (checks.solid_validity, validity, VALIDITY_ITEMS_WITHOUT_TOLERANCE),
    ):
        for item in check.items:
            if item.status == CheckStatus.NOT_VERIFIED:
                _require(check is checks.topology and item.name in OPTIONAL_TOPOLOGY_ITEMS,
                         "Only optional topology fields may be not_verified")
                _require_source_measurements({item.name: item.actual}, raw, "topology item")
                continue
            if item.status not in {CheckStatus.PASS, CheckStatus.FAIL}:
                continue
            missing_outer = (item.name == "outer_diameter" and item.status == CheckStatus.FAIL and item.actual is None
                             and item.delta is None and bool(item.detail and item.detail.strip())
                             and b is not None and not b.supplement.outer_cylinders)
            if missing_outer:
                _source(item.evidence_source)
                continue
            _require(item.actual is not None, f"{item.name} requires a concrete measurement or missing-feature fact")
            if a is not None and item.name in {"solid_count", "occt_valid"}:
                observed_a = a.solids if item.name == "solid_count" else a.valid
                _require(item.actual == observed_a, f"{item.name} conflicts with Worker A")
            _source(item.evidence_source)
            _require_source_measurements({item.name: item.actual}, raw, "Measurement item")
            if item.status == CheckStatus.PASS:
                if item.name in exact_items:
                    _require(item.tolerance in EXACT_TOLERANCE_VALUES,
                             f"{item.name} has no engineering tolerance and requires null or zero")
                else:
                    _limit(item.tolerance)
            passes = _measurement_passes(item)
            if item.name in {"center_x", "center_y"} and center_passes is not None:
                passes = center_passes
            _claim_status(item.status, passes, item.name)
    _validate_hole_items(checks, a, b)


def _validate_report_structure(report: VerificationReport | BatchVerificationReport) -> None:
    _require(report.exit_code == VERDICT_TO_EXIT_CODE[report.verdict], "exit_code does not match verdict")
    if report.deterministic:
        _require(report.timing_ms is None, "Deterministic report cannot record timing")
    if isinstance(report, BatchVerificationReport):
        verdict, counts = summarize_batch(report.reports)
        _require(counts.total >= 1 and report.counts == counts, "Batch counts do not match reports")
        _require(report.verdict == verdict, "Batch verdict does not match aggregation priority")
        return

    _require(
        report.policy.float_guard_mm == FLOAT_GUARD_MM
        and report.policy.dual_source_conflict_threshold_mm == DUAL_SOURCE_CONFLICT_THRESHOLD_MM,
        "Invalid v0.1 comparison policy",
    )
    if report.deterministic:
        _require(
            all(diag.elapsed_ms is None for diag in report.worker_diagnostics.values()),
            "Deterministic report cannot record worker timing",
        )
    checks = report.checks
    check_items = (
        ("dimensions", checks.dimensions, checks.dimensions.items),
        ("hole_positions", checks.hole_positions, checks.hole_positions.holes),
        ("hole_diameters", checks.hole_diameters, checks.hole_diameters.holes),
        ("topology", checks.topology, checks.topology.items),
        ("solid_validity", checks.solid_validity, checks.solid_validity.items),
    )
    for name, check, children in check_items:
        statuses = {child.status for child in children}
        for child in children:
            if child.status in {CheckStatus.UNSUPPORTED, CheckStatus.NOT_RUN}:
                _require_unmeasured_child(child)
        if check.status == CheckStatus.NOT_RUN and report.verdict != Verdict.INPUT_ERROR:
            _require(not children, f"{name} did not run and cannot contain findings")
        if check.status == CheckStatus.FAIL:
            _require(
                CheckStatus.FAIL in statuses
                or (name == "hole_positions" and bool(checks.hole_positions.extra_holes)),
                f"{name} FAIL requires traceable failure evidence",
            )
        if CheckStatus.FAIL in statuses or (name == "hole_positions" and checks.hole_positions.extra_holes):
            _require(check.status == CheckStatus.FAIL, f"{name} must fail when a child fails")
        elif CheckStatus.UNSUPPORTED in statuses:
            _require(check.status == CheckStatus.UNSUPPORTED, f"{name} has an unsupported child")
        if check.status == CheckStatus.PASS:
            for child in children:
                optional = (
                    name == "topology" and child.name in OPTIONAL_TOPOLOGY_ITEMS
                    and child.expected is None and f"topology.{child.name}" in report.unverified_items
                )
                _require(
                    child.status == CheckStatus.PASS or (optional and child.status == CheckStatus.NOT_VERIFIED),
                    f"{name} has a non-passing mandatory child",
                )

    completeness = checks.completeness
    if report.verdict == Verdict.INPUT_ERROR:
        _require(completeness.status == CheckStatus.NOT_RUN, "INPUT_ERROR requires completeness not_run")
    elif report.verdict == Verdict.INTERNAL_ERROR:
        _require(completeness.status == CheckStatus.NOT_RUN, "INTERNAL_ERROR requires completeness not_run")
    elif completeness.mode == "open":
        _require(completeness.status == CheckStatus.NOT_VERIFIED,
                 "Open completeness must be not_verified")
    else:
        _require(completeness.status != CheckStatus.NOT_VERIFIED,
                 "Closed completeness cannot be not_verified")

    if report.verdict != Verdict.INPUT_ERROR:
        positions = checks.hole_positions
        if positions.status == CheckStatus.NOT_RUN:
            _require(positions.expected_count is None and positions.actual_count is None
                     and not positions.extra_holes and positions.ambiguity_detail is None,
                     "hole_positions did not run and cannot contain counts or findings")
        dimensions = checks.dimensions
        if dimensions.status == CheckStatus.NOT_RUN:
            _require(dimensions.outer_cylinder_is_full_360 is None
                     and dimensions.outer_cylinder_continuous_cap_to_cap is None
                     and dimensions.worker_b_outer_cylinder_index is None,
                     "dimensions did not run and cannot contain cylinder findings")
        for check, measured, empty in (
            (checks.topology, checks.topology.measured, TopologyMeasured()),
            (checks.solid_validity, checks.solid_validity.measured, SolidValidityMeasured()),
        ):
            _require(check.status != CheckStatus.NOT_RUN or measured == empty,
                     "A check that did not run cannot contain geometric measurements")

    for items, value, name in (
        (checks.topology.items, checks.topology.measured.all_shells_closed, "closed_shell"),
        (checks.solid_validity.items, checks.solid_validity.measured.all_shells_closed, "closed_shell"),
        (checks.solid_validity.items, checks.solid_validity.measured.occt_valid, "occt_valid"),
    ):
        _require(value is not True or not any(item.name == name and item.actual is False for item in items),
                 f"{name} finding contradicts the measured parent")

    if report.verdict == Verdict.INPUT_ERROR:
        positions = checks.hole_positions
        _require(
            report.errors and all(check.status == CheckStatus.NOT_RUN and not items
                                  for _, check, items in check_items)
            and completeness.status == CheckStatus.NOT_RUN
            and positions.expected_count is None and positions.actual_count is None
            and not positions.extra_holes and positions.ambiguity_detail is None
            and checks.dimensions.outer_cylinder_is_full_360 is None
            and checks.dimensions.outer_cylinder_continuous_cap_to_cap is None
            and checks.dimensions.worker_b_outer_cylinder_index is None
            and checks.topology.measured == TopologyMeasured()
            and checks.solid_validity.measured == SolidValidityMeasured()
            and all(diag.observation is None and diag.observed_hole_count is None and diag.observed_solid_count is None
                    for diag in report.worker_diagnostics.values()),
            "INPUT_ERROR requires errors and no geometric evidence",
        )
        return

    if report.verdict == Verdict.INTERNAL_ERROR:
        _require(all(check.status == CheckStatus.NOT_RUN for _, check, _ in check_items)
                 and completeness.status == CheckStatus.NOT_RUN
                 and not report.worker_diagnostics and report.errors,
                 "INTERNAL_ERROR requires unevaluated checks and a structured error")
        return

    active_statuses = tuple(check.status for _, check, _ in check_items)
    if completeness.mode == "closed":
        active_statuses += (completeness.status,)
    verdict, code = aggregate_verdict(active_statuses)
    _require((report.verdict, report.exit_code) == (verdict, code), "Verdict contradicts check aggregation")
    with localcontext(Context(prec=1600)):
        a, b = _report_observations(report.inputs, report.worker_diagnostics)
        positions = checks.hole_positions
        if positions.actual_count == 0 and any(
            hole.status == CheckStatus.FAIL and hole.issue_kind == "missing" for hole in positions.holes
        ):
            _require(_has_reliable_zero_hole_observations(report.inputs, report.worker_diagnostics),
                     "Zero-hole missing failure requires complete same-STEP worker evidence")
        if report.verdict == Verdict.PASS:
            _require(not report.errors, "PASS cannot contain errors")
            _validate_pass_evidence(report, a, b)
        _validate_local_pass_evidence(report.checks, a, b)
        _validate_item_evidence(report.checks, a, b)
        # Existing per-item validation checks raw indices, values and correspondence;
        # admission additionally prevents a forged result from bypassing the engine gate.
        if (positions.status in {CheckStatus.PASS, CheckStatus.FAIL}
                or checks.hole_diameters.status in {CheckStatus.PASS, CheckStatus.FAIL}
                or positions.actual_count is not None
                or any(h.status in {CheckStatus.PASS, CheckStatus.FAIL}
                       for h in positions.holes + checks.hole_diameters.holes)):
            eligible_hole_pairs(report.inputs, report.worker_diagnostics, a, b)
        if checks.dimensions.status == CheckStatus.PASS:
            _require(a is not None and b is not None and not b.has_unresolved_fillet_arcs,
                     "Passing dimensions require supported exterior evidence")
            if any(item.name == "length_x" for item in checks.dimensions.items):
                _require(rectangular_cap_profiles(a.outline) and not b.supplement.outer_cylinders,
                         "Passing rectangular dimensions require four straight, axis-aligned cap edges")


def validate_report_strict(
    report: VerificationReport | BatchVerificationReport,
    *,
    spec_binding: SpecBinding | None = None,
    spec_bindings: Sequence[SpecBinding | None] | None = None,
) -> None:
    """Validate the full report and require a matching parsed specification for every PASS."""
    _validate_report_structure(report)
    if isinstance(report, BatchVerificationReport):
        _require(spec_binding is None, "Batch requires per-index spec_bindings")
        bindings = spec_bindings if spec_bindings is not None else [None] * len(report.reports)
        _require(len(bindings) == len(report.reports), "Batch bindings must align with report indices")
        for child, binding in zip(report.reports, bindings, strict=True):
            validate_report_strict(child, spec_binding=binding)
    else:
        _require(spec_bindings is None, "Single part requires spec_binding")
        if report.verdict == Verdict.INTERNAL_ERROR and spec_binding is None:
            _require(report.inputs.part_id is None and report.inputs.spec_sha256 is None,
                     "An unbound internal error cannot claim spec provenance")
            return
        if report.verdict != Verdict.INPUT_ERROR:
            _require(spec_binding is not None, "A non-INPUT_ERROR report requires a matching SpecBinding")
            assert spec_binding is not None
            _require(report.inputs.spec_sha256 == spec_binding.spec_sha256
                     and report.inputs.part_id == redact_local_text(spec_binding.spec.part_id)
                     and report.inputs.spec_file == spec_binding.spec_file,
                     "Report spec file, digest or part ID does not match the binding")
            if report.verdict != Verdict.INTERNAL_ERROR:
                with localcontext(Context(prec=1600)):
                    _validate_bound_spec(report, spec_binding)


def record_confirmed_zero_holes(
    spec: SpecificationV01, inputs: InputProvenance, diagnostics: Mapping[str, WorkerDiagnostic], checks: FiveChecks,
) -> None:
    """Record a count-only failure when there are no observed holes to assign."""
    if not can_certify_zero_hole_deficit(spec, inputs, diagnostics):
        return
    _, holes, _ = derive_spec_expectations(spec)
    source = "Both workers observed zero holes on the same STEP input"
    checks.hole_positions = HolePositionsCheck(
        status=CheckStatus.FAIL, expected_count=len(holes), actual_count=0,
        holes=[
            HolePositionEvidence(
                hole_id=hole_id, status=CheckStatus.FAIL, issue_kind="missing", evidence_source=source,
                kind=hole["kind"], expected_xy_mm=hole["xy"], expected_axis=hole["axis"],
                position_tolerance_mm=hole["position_tolerance"], expected_depth_mm=hole["depth"],
                expected_angle_deg=hole["angle"], angle_tolerance_deg=hole["angle_tolerance"],
                expected_opening=hole["opening"], depth_tolerance_mm=hole["depth_tolerance"],
                repair_hint=f"Add {hole_id} at {hole['xy']} mm with diameter {hole['diameter']:g} mm.",
            )
            for hole_id, hole in holes.items()
        ],
    )
    checks.hole_diameters = HoleDiametersCheck(
        status=CheckStatus.FAIL,
        holes=[
            HoleDiameterEvidence(
                hole_id=hole_id, status=CheckStatus.FAIL, expected_mm=hole["diameter"],
                expected_outer_diameter_mm=hole["outer_diameter"], outer_diameter_tolerance_mm=hole["outer_tolerance"],
                tolerance_mm=hole["diameter_tolerance"], evidence_source=source,
                repair_hint=f"Add {hole_id} with diameter {hole['diameter']:g} mm.",
            )
            for hole_id, hole in holes.items()
        ],
    )


def build_bound_report(spec_binding: SpecBinding, **fields: Any) -> VerificationReport:
    """Build a verification result against an independent spec loaded from the input."""
    report = VerificationReport(**fields)
    validate_report_strict(report, spec_binding=spec_binding)
    report._spec_binding = spec_binding
    return report


def aggregate_verdict(
    statuses: tuple[CheckStatus, ...],
    *,
    has_input_error: bool = False,
    has_internal_error: bool = False,
) -> tuple[Verdict, ExitCode]:
    """Apply locked v0.1 priority: INPUT_ERROR(2) > INTERNAL_ERROR(4) > FAIL(1) > UNSUPPORTED(3) > PASS(0).

    Note: Spec/input errors (exit 2) are checked BEFORE geometry runs; once geometry runs,
    any confirmed FAIL dominates UNSUPPORTED (exit 1, while retaining unsupported items in report);
    if there is no FAIL and any check is UNSUPPORTED/NOT_RUN/NOT_VERIFIED, return UNSUPPORTED (3);
    only when all active checks are PASS return PASS (0). In the default open
    completeness mode only the original five checks are active; in closed mode
    the completeness status joins the same FAIL > UNSUPPORTED > PASS priority.
    """
    if not statuses:
        raise ValueError("Cannot aggregate an empty check sequence")
    if has_input_error:
        return Verdict.INPUT_ERROR, ExitCode.INPUT_ERROR
    if has_internal_error:
        return Verdict.INTERNAL_ERROR, ExitCode.INTERNAL_ERROR
    if any(s == CheckStatus.FAIL for s in statuses):
        return Verdict.FAIL, ExitCode.FAIL
    if any(s != CheckStatus.PASS for s in statuses):
        return Verdict.UNSUPPORTED, ExitCode.UNSUPPORTED
    return Verdict.PASS, ExitCode.PASS


def _strip_v01_default_raw_hole_fields(report_data: dict[str, Any]) -> None:
    """Keep pure v0.1 raw_holes free of default recessed-only keys on dict-backed observations."""
    entries = report_data.get("reports")
    items = entries if isinstance(entries, list) else (report_data,)
    for entry in items:
        if not isinstance(entry, dict):
            continue
        obs = (entry.get("worker_diagnostics") or {}).get("worker_b", {}).get("observation")
        raw_holes = (obs.get("supplement") or {}).get("raw_holes") if isinstance(obs, dict) else None
        if not isinstance(raw_holes, list):
            continue
        for hole in raw_holes:
            if not isinstance(hole, dict) or hole.get("kind") in RECESSED_KINDS:
                continue
            if (
                hole.get("outer_diameter_mm") is None
                and hole.get("recess_depth_mm") is None
                and hole.get("recess_face_count", 0) == 0
                and hole.get("semi_angle_deg") is None
            ):
                for key in ("outer_diameter_mm", "recess_depth_mm", "recess_face_count", "semi_angle_deg"):
                    hole.pop(key, None)


def serialize_report_json(
    report: VerificationReport | BatchVerificationReport,
    *,
    spec_binding: SpecBinding | None = None,
    spec_bindings: Sequence[SpecBinding | None] | None = None,
) -> str:
    """Serialize report to canonical UTF-8 JSON (deterministic byte-for-byte in deterministic mode)."""
    validate_report_strict(report, spec_binding=spec_binding, spec_bindings=spec_bindings)
    data = report.model_dump(mode="json")
    _strip_v01_default_raw_hole_fields(data)
    type(report).model_validate(data)
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def format_text_summary(report: VerificationReport) -> str:
    """Render concise human-readable verification summary for CLI and agents."""
    spec_hash = (report.inputs.spec_sha256 or "n/a")[:12]
    lines: list[str] = [
        f"CAD Witness v{report.tool_version} | Verdict: {report.verdict.value} (exit {report.exit_code})",
        f"STEP: {report.inputs.step_file} (sha256={(report.inputs.step_sha256 or 'n/a')[:12]})",
        f"Spec: {report.inputs.spec_file} (part_id={report.inputs.part_id or 'n/a'}, sha256={spec_hash})",
    ]
    if report.errors:
        lines.append("Errors:")
        for err in report.errors:
            fld = f" [{err.field}]" if err.field else ""
            lines.append(f"  - {err.code}{fld}: {err.message}")
    lines.append("Checks:")
    check_pairs = (
        ("dimensions", report.checks.dimensions.status, report.checks.dimensions.reason),
        ("hole_positions", report.checks.hole_positions.status, report.checks.hole_positions.reason),
        ("hole_diameters", report.checks.hole_diameters.status, report.checks.hole_diameters.reason),
        ("topology", report.checks.topology.status, report.checks.topology.reason),
        ("solid_validity", report.checks.solid_validity.status, report.checks.solid_validity.reason),
        ("completeness", report.checks.completeness.status, report.checks.completeness.reason),
    )
    for name, st, reason in check_pairs:
        suffix = f" ({reason})" if reason else ""
        lines.append(f"  - {name}: {st.value}{suffix}")

    # Actionable per-hole diagnostics when present
    for h in report.checks.hole_positions.holes:
        if h.status != CheckStatus.PASS:
            hint = f" | {h.repair_hint}" if h.repair_hint else ""
            lines.append(f"    * hole {h.hole_id} [{h.status.value}]: {h.issue_kind or 'position'}{hint}")
    for h in report.checks.hole_diameters.holes:
        if h.status != CheckStatus.PASS:
            hint = f" | {h.repair_hint}" if h.repair_hint else ""
            outer = f", outer delta={h.delta_outer_diameter_mm} mm" if h.delta_outer_diameter_mm is not None else ""
            lines.append(f"    * hole {h.hole_id} diameter [{h.status.value}]: delta={h.delta_mm} mm{outer}{hint}")
    if report.unverified_warnings:
        lines.append("Unverified warnings:")
        for w in report.unverified_warnings:
            lines.append(f"  - {w}")
    return "\n".join(lines)


def export_report_json_schema() -> dict[str, Any]:
    """Export JSON Schema (Draft 2020-12 compatible) for VerificationReport v0.2."""
    schema = VerificationReport.model_json_schema()
    # Reports include the running version, and the schema is shared across releases.
    schema["properties"]["tool_version"].pop("default")
    schema["required"].insert(0, "tool_version")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://cad-witness.local/schemas/report.v0.2.schema.json"
    def fields(**properties: Any) -> dict[str, Any]:
        return {"properties": properties, "required": list(properties)}

    def equals(value: Any) -> dict[str, Any]:
        return {"const": value}

    check_names = CHECK_NAMES
    schema["allOf"] = [
        {"if": fields(verdict=equals(verdict.value)), "then": fields(exit_code=equals(int(code)))}
        for verdict, code in VERDICT_TO_EXIT_CODE.items()
    ]
    sha = {"type": "string", "pattern": SHA256_PATTERN}
    count = {"type": "integer", "minimum": 0}
    minimum_one = {"minItems": 1}
    versions = {"type": "string", "pattern": r"\S", "not": {"pattern": r"^\s*(unknown|not_installed)\s*$"}}
    worker_ok = {
        label: fields(
            worker=equals(WORKER_NAMES[label]), status=equals("ok"), ran=equals(True), exit_code=equals(0),
            timed_out=equals(False), observed_step_sha256=sha,
            observed_hole_count=count, observed_solid_count=equals(1), observation={"type": "object"},
            runtime_versions={**fields(**dict.fromkeys(packages, versions)), "additionalProperties": False},
        ) for label, packages in WORKER_VERSIONS.items()
    }
    number = {"type": "number"}
    tolerance = {"type": "number", "minimum": 0}
    source = {"type": "string", "pattern": r"\S"}
    def passed_item(exact_items: tuple[str, ...] = ()) -> dict[str, Any]:
        tolerance_rule = fields(tolerance=tolerance)
        if exact_items:
            tolerance_rule = {
                "if": fields(name={"enum": list(exact_items)}),
                "then": fields(tolerance={"enum": list(EXACT_TOLERANCE_VALUES)}),
                "else": tolerance_rule,
            }
        rules = [
            fields(status=equals("pass"), delta=number, evidence_source=source),
            tolerance_rule,
            {
                "if": fields(name={"enum": list(BOOLEAN_MEASUREMENTS)}),
                "then": fields(expected=equals(True), actual=equals(True)),
                "else": fields(expected=number, actual=number),
            },
        ]
        if "positive_volume" in exact_items:
            rules.append({
                "if": fields(name=equals("positive_volume")),
                "then": fields(expected=equals(0), actual={"type": "number", "exclusiveMinimum": 0}),
            })
        return {"allOf": rules}

    def named(name: str) -> dict[str, Any]:
        return {"contains": fields(name=equals(name))}

    optional_topology_item = {
        "allOf": [
            fields(name={"enum": list(OPTIONAL_TOPOLOGY_ITEMS)}, status=equals("not_verified")),
            {"properties": {"expected": equals(None)}},
        ]
    }
    topology_item = {"anyOf": [passed_item(TOPOLOGY_ITEMS_WITHOUT_TOLERANCE), optional_topology_item]}
    topo_items = {
        "minItems": 4,
        "items": topology_item,
        "allOf": [named("solid_count"), named("closed_shell"), *(named(n) for n in OPTIONAL_TOPOLOGY_ITEMS)],
    }
    position = {
        **fields(
            status=equals("pass"), actual_xy_mm={"type": "array"}, delta_x_mm=number, delta_y_mm=number,
            expected_axis={"type": "array"}, actual_axis={"type": "array"},
            radial_delta_mm=tolerance, position_tolerance_mm=tolerance, evidence_source=source,
        ),
        "if": fields(kind={"enum": ["blind", "counterbore"]}),
        "then": fields(expected_depth_mm={"type": "number", "exclusiveMinimum": 0},
                       actual_depth_mm={"type": "number", "exclusiveMinimum": 0},
                       depth_tolerance_mm=tolerance, delta_depth_mm=number,
                       expected_opening={"enum": ["+Z", "-Z"]}, actual_opening={"enum": ["+Z", "-Z"]}),
    }
    angle = {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 180}
    position["allOf"] = [{
        "if": fields(kind=equals("countersink")),
        "then": fields(expected_angle_deg=angle, actual_angle_deg=angle, delta_angle_deg=number,
                       angle_tolerance_deg=tolerance, expected_opening={"enum": ["+Z", "-Z"]},
                       actual_opening={"enum": ["+Z", "-Z"]}),
    }]
    diameter_positive = {"type": "number", "exclusiveMinimum": 0}
    diameter = fields(
        status=equals("pass"), expected_mm=diameter_positive, actual_mm=diameter_positive,
        delta_mm=number, tolerance_mm=tolerance, evidence_source=source,
    )
    diameter["if"] = fields(expected_outer_diameter_mm=number)
    diameter["then"] = fields(expected_outer_diameter_mm=diameter_positive,
                              actual_outer_diameter_mm=diameter_positive,
                              delta_outer_diameter_mm=number, outer_diameter_tolerance_mm=tolerance)
    pass_checks = {
        "dimensions": fields(items={"minItems": 1, "items": passed_item()}),
        "hole_positions": {
            **fields(expected_count=count, actual_count=count, holes={"items": position}, extra_holes={"maxItems": 0}),
            "if": fields(expected_count=equals(0)),
            "then": fields(actual_count=equals(0), holes={"maxItems": 0}),
            "else": fields(holes=minimum_one),
        },
        "hole_diameters": fields(holes={"items": diameter}),
        "topology": fields(
            items=topo_items,
            measured=fields(
                solid_count=equals(1), shell_count={"type": "integer", "minimum": 1}, free_shell_count=equals(0),
                free_face_count=equals(0), all_shells_closed=equals(True), face_count=count, edge_count=count,
            ),
        ),
        "solid_validity": fields(
            items={
                "minItems": 1, "items": passed_item(VALIDITY_ITEMS_WITHOUT_TOLERANCE),
                "allOf": [named(n) for n in ("occt_valid", "positive_volume", "closed_shell")],
            },
            measured=fields(occt_valid=equals(True), all_shells_closed=equals(True),
                            volume_mm3={"type": "number", "exclusiveMinimum": 0}),
        ),
    }
    local_pass_checks = dict(pass_checks)
    local_pass_checks["hole_positions"]["allOf"] = [
        {"properties": {"ambiguity_detail": equals(None)}},
    ]
    local_pass_checks["topology"] = fields(
        items={"minItems": 2, "items": topology_item,
               "allOf": [named("solid_count"), named("closed_shell")]},
        measured=fields(solid_count={"type": "integer", "minimum": 1},
                        shell_count={"type": "integer", "minimum": 1}, free_shell_count=equals(0),
                        free_face_count=equals(0), all_shells_closed=equals(True)),
    )
    for name in check_names:
        pass_checks[name] = {"allOf": [fields(status=equals("pass")), pass_checks[name]]}
    empty_list = {"maxItems": 0}
    open_completeness = fields(
        mode=equals("open"), status=equals("not_verified"), observation_source=equals("worker_b_brep_ocp"),
        source_limitation=equals(COMPLETENESS_SOURCE_LIMITATION),
        unaccounted_groups=empty_list, unaccounted_area_mm2=equals(0),
        gate_mm2=equals(UNACCOUNTED_AREA_ABS_MM2),
        threshold_abs_mm2=equals(UNACCOUNTED_AREA_ABS_MM2), threshold_rel=equals(UNACCOUNTED_AREA_REL),
        tiny_face_count=equals(0), tiny_face_total_area_mm2=equals(0),
        tiny_face_limit=equals(TINY_FACE_COUNT_LIMIT),
        tiny_face_area_limit_mm2=equals(TINY_FACE_TOTAL_AREA_MM2),
        deficit_area_mm2=equals(0), deficit_evidence=empty_list, ambiguous=empty_list, intervals=empty_list,
    )
    closed_completeness_pass = {
        "allOf": [
            fields(
                mode=equals("closed"), status=equals("pass"),
                observation_source=equals("worker_b_brep_ocp"),
                source_limitation=equals(COMPLETENESS_SOURCE_LIMITATION),
                threshold_abs_mm2=equals(UNACCOUNTED_AREA_ABS_MM2), threshold_rel=equals(UNACCOUNTED_AREA_REL),
                tiny_face_limit=equals(TINY_FACE_COUNT_LIMIT),
                tiny_face_area_limit_mm2=equals(TINY_FACE_TOTAL_AREA_MM2),
                ambiguous=empty_list,
                intervals={
                    "minItems": 4, "maxItems": 4,
                    "items": {"allOf": [
                        fields(
                            status=equals("pass"), actual=number,
                            guard_mm={"type": "number", "exclusiveMinimum": 0},
                        ),
                    ]},
                    "allOf": [{"contains": fields(name=equals(name))}
                              for name in ("volume", "total_area", "centroid_x", "centroid_y")],
                },
            ),
        ],
    }
    pass_checks["completeness"] = {"anyOf": [open_completeness, closed_completeness_pass]}
    pass_fields = fields(
        checks=fields(**pass_checks),
        errors={"maxItems": 0},
        inputs=fields(step_sha256=sha, spec_sha256=sha, step_length_unit=equals("mm"), part_id=source),
        worker_diagnostics=fields(**worker_ok),
        unverified_items={"items": {"enum": [f"topology.{name}" for name in OPTIONAL_TOPOLOGY_ITEMS]}},
        dependency_versions=fields(**{
            name: {"type": "string", "pattern": r"\S", "not": {"pattern": r"^\s*(unknown|not_installed)\s*$"}}
            for name in PASS_DEPENDENCIES
        }),
    )
    schema["allOf"].append({
        "if": fields(verdict=equals("PASS")),
        "then": {
            **pass_fields,
            "if": fields(checks=fields(hole_positions=fields(expected_count=equals(0)))),
            "then": fields(checks=fields(hole_diameters=fields(holes={"maxItems": 0}))),
            "else": fields(checks=fields(hole_diameters=fields(holes=minimum_one))),
        },
    })
    empty = {"maxItems": 0}
    idle = equals("not_run")
    no_geometry = {
        "dimensions": {"properties": {
            "status": idle, "items": empty, "outer_cylinder_is_full_360": equals(None),
            "outer_cylinder_continuous_cap_to_cap": equals(None), "worker_b_outer_cylinder_index": equals(None),
        }},
        "hole_positions": {"properties": {
            "status": idle, "holes": empty, "extra_holes": empty, "expected_count": equals(None),
            "actual_count": equals(None), "ambiguity_detail": equals(None),
        }},
        "hole_diameters": {"properties": {"status": idle, "holes": empty}},
        "topology": {"properties": {
            "status": idle, "items": empty,
            "measured": {"properties": dict.fromkeys(TopologyMeasured.model_fields, equals(None))},
        }},
        "solid_validity": {"properties": {
            "status": idle, "items": empty,
            "measured": {"properties": dict.fromkeys(SolidValidityMeasured.model_fields, equals(None))},
        }},
        "completeness": {"properties": {
            "status": idle, "mode": {"enum": ["open", "closed"]}, "unaccounted_groups": empty,
            "unaccounted_area_mm2": equals(0), "tiny_face_count": equals(0),
            "tiny_face_total_area_mm2": equals(0), "deficit_area_mm2": equals(0),
            "deficit_evidence": empty, "ambiguous": empty, "intervals": empty,
        }},
    }
    schema["allOf"].append({
        "if": fields(verdict=equals("INPUT_ERROR")),
        "then": fields(
            checks=fields(**no_geometry), errors=minimum_one,
            worker_diagnostics={"additionalProperties": {"properties": {
                "observation": equals(None), "observed_hole_count": equals(None), "observed_solid_count": equals(None),
            }}},
        ),
    })
    for name in OPTIONAL_TOPOLOGY_ITEMS:
        key = f"topology.{name}"
        schema["allOf"].append({
            "if": fields(verdict=equals("PASS"), unverified_items={"contains": equals(key)}),
            "then": fields(unverified_warnings={"contains": {"pattern": "^" + re.escape(key) + r"([:\s]|$)"}}),
        })
    for declared in check_names:
        schema["allOf"].append({
            "if": fields(verdict={"enum": ["FAIL", "PASS", "UNSUPPORTED"]},
                         checks=fields(**{declared: fields(status=equals("fail"))})),
            "then": fields(verdict=equals("FAIL")),
        })
    all_old_pass = fields(**{name: fields(status=equals("pass")) for name in check_names})
    schema["allOf"].append({
        "if": fields(verdict={"enum": ["FAIL", "PASS", "UNSUPPORTED"]},
                     checks=fields(completeness=fields(mode=equals("closed"), status=equals("fail")))),
        "then": fields(verdict=equals("FAIL")),
    })
    schema["allOf"].append({
        "if": fields(verdict={"enum": ["FAIL", "PASS", "UNSUPPORTED"]},
                     checks=fields(completeness=fields(mode=equals("closed"), status=equals("unsupported")))),
        "then": {"allOf": [
            {"if": fields(checks=all_old_pass), "then": fields(verdict=equals("UNSUPPORTED"))},
        ]},
    })
    schema["allOf"].append({
        "if": {"allOf": [
            fields(verdict={"enum": ["FAIL", "PASS", "UNSUPPORTED"]}),
            fields(checks=all_old_pass),
            {"anyOf": [
                fields(checks=fields(completeness=fields(mode=equals("open"), status=equals("not_verified")))),
                fields(checks=fields(completeness=fields(mode=equals("closed"), status=equals("pass")))),
            ]},
        ]},
        "then": fields(verdict=equals("PASS")),
    })
    for observation in (WorkerAObservation, WorkerBObservation):
        component = observation.model_json_schema()
        components = component.pop("$defs", {})
        schema["$defs"].update(components)
        schema["$defs"][observation.__name__] = component
    diagnostic_checks = []
    for worker, observation in ((WORKER_NAMES["worker_a"], WorkerAObservation), (WORKER_NAMES["worker_b"],
                                                                                WorkerBObservation)):
        diagnostic_checks.append({
            "if": fields(worker=equals(worker)),
            "then": {"properties": {"observation": {"anyOf": [
                {"type": "null"}, {"$ref": f"#/$defs/{observation.__name__}"},
            ]}}},
        })
    schema["$defs"]["WorkerDiagnostic"]["allOf"] = diagnostic_checks
    worker_ok["worker_b"]["properties"]["observation"]["allOf"] = [
        fields(supplement=fields(non_z_cylindrical_face_count=equals(0), all_shells_closed=equals(True))),
        fields(inspection=fields(topology_valid=equals(True), volume_mm3={"type": "number", "exclusiveMinimum": 0})),
    ]
    worker_ok["worker_a"]["properties"]["observation"]["allOf"] = [fields(valid=equals(True))]
    defs = schema["$defs"]
    defs["WorkerBSupplement"]["allOf"] = [{
        "if": fields(solid_shell_count={"minimum": 1}, solid_shells_closed=equals(True),
                     free_shell_count=equals(0), free_face_count=equals(0)),
        "then": fields(all_shells_closed=equals(True)),
        "else": fields(all_shells_closed=equals(False)),
    }, {
        "if": fields(outer_cylinders={"contains": fields(matches_external_caps=equals(True))}),
        "then": fields(external_bottom_cap_z_mm={"type": "number"}, external_top_cap_z_mm={"type": "number"}),
    }]
    defs["WorkerBObservation"]["allOf"] = [{
        "if": fields(inspection=fields(solid_count=equals(0))),
        "then": fields(supplement=fields(solid_shell_count=equals(0), solid_shells_closed=equals(False),
                                         all_shells_closed=equals(False))),
    }, {
        "if": fields(inspection=fields(solid_count={"minimum": 1}), supplement=fields(solid_shell_count=equals(0))),
        "then": fields(supplement=fields(solid_shells_closed=equals(False), all_shells_closed=equals(False))),
    }]
    defs["OuterCylinderInfo"]["allOf"] = [
        {"if": fields(is_full_360=equals(True)),
         "then": fields(angular_coverage_deg={"minimum": 360.0 - FULL_CYLINDER_MAX_GAP_DEG},
                        has_inner_cutout=equals(False))},
        {"if": fields(continuous_cap_to_cap=equals(True)),
         "then": fields(is_full_360=equals(True), matches_external_caps=equals(True), has_inner_cutout=equals(False))},
    ]
    defs["RawHoleObservation"]["allOf"] = [
        {"if": fields(kind={"enum": list(RECESSED_KINDS)}),
         "then": fields(recess_face_count={"type": "integer", "minimum": 1}),
         "else": {"properties": {"recess_face_count": equals(0)}}},
        {"if": fields(is_full_360=equals(True)),
         "then": fields(angular_coverage_deg={"minimum": 360.0 - FULL_CYLINDER_MAX_GAP_DEG})},
        {"if": fields(continuous_axial_wall=equals(True)), "then": fields(is_full_360=equals(True))},
    ]
    schema["allOf"].append({
        "if": fields(checks=fields(
            hole_positions=fields(expected_count={"type": "integer", "minimum": 1}),
            hole_diameters=fields(status=equals("pass")),
        )),
        "then": fields(checks=fields(hole_diameters=fields(holes=minimum_one))),
    })
    schema["$defs"]["MeasurementItem"]["allOf"] = [{
        "if": fields(name={"enum": list(BOOLEAN_MEASUREMENTS)}),
        "then": {"properties": {"expected": {"type": ["boolean", "null"]}, "actual": {"type": ["boolean", "null"]}}},
        "else": {"properties": {"expected": {"type": ["number", "null"]}, "actual": {"type": ["number", "null"]}}},
    }]
    for model, name, check_name in (
        ("DimensionsCheck", "items", "dimensions"),
        ("HolePositionsCheck", "holes", "hole_positions"),
        ("HoleDiametersCheck", "holes", "hole_diameters"),
        ("TopologyCheck", "items", "topology"),
        ("SolidValidityCheck", "items", "solid_validity"),
    ):
        nothing = no_geometry[check_name]
        fail_child = fields(**{name: {"contains": fields(status=equals("fail"))}})
        unsupported_child = fields(**{name: {"contains": fields(status=equals("unsupported"))}})
        failure_evidence = [fail_child]
        if model == "HolePositionsCheck":
            failure_evidence.append(fields(extra_holes={"minItems": 1}))
        schema["$defs"][model]["allOf"] = [
            {"if": {"anyOf": failure_evidence}, "then": fields(status=equals("fail")),
             "else": {"if": unsupported_child, "then": fields(status=equals("unsupported"))}},
            {"if": fields(status=equals("fail")), "then": {"anyOf": failure_evidence}},
            {"if": fields(status=equals("not_run")), "then": nothing},
            {"if": fields(status=equals("pass")), "then": local_pass_checks[check_name]},
        ]
    return schema
