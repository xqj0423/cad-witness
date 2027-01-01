"""Closed-world completeness check. Observation source: Worker B only."""

from __future__ import annotations

from typing import Literal

from .constants import FLOAT_GUARD_MM, CheckStatus
from .observations import WorkerBObservation
from .report_schema import (
    OPEN_COMPLETENESS_REASON,
    CompletenessCheck,
    CompletenessDeficitEvidence,
    CompletenessGroupEvidence,
    CompletenessIntervalEvidence,
    FiveChecks,
    WorkerDiagnostic,
)
from .spec_schema import SpecificationV01
from .surface_expectations import DerivationUnsupported, Interval, derive_expected_surfaces
from .surface_match import match_surfaces

MEASUREMENT_GUARD_AREA_MM2: float = 1e-3
MEASUREMENT_GUARD_VOLUME_MM3: float = 1e-3


def open_completeness() -> CompletenessCheck:
    return CompletenessCheck(
        status=CheckStatus.NOT_VERIFIED,
        mode="open",
        gate_mm2=0.5,
        reason=OPEN_COMPLETENESS_REASON,
    )


def unavailable_completeness(reason: str) -> CompletenessCheck:
    return CompletenessCheck(status=CheckStatus.UNSUPPORTED, mode="closed", gate_mm2=0.5, reason=reason)


def _interval(
    name: Literal["volume", "total_area", "centroid_x", "centroid_y"],
    actual: float | None,
    expected: Interval,
    guard: float,
) -> CompletenessIntervalEvidence:
    low, high = expected.low, expected.high
    outside = 0.0 if actual is None else max(low - actual, actual - high, 0.0)
    if actual is None:
        status = CheckStatus.UNSUPPORTED
    elif outside > guard:
        status = CheckStatus.FAIL
    elif low - guard <= actual <= high + guard:
        status = CheckStatus.PASS
    else:
        # The rounded outside distance and shifted bounds can disagree at the guard.
        status = CheckStatus.UNSUPPORTED
    return CompletenessIntervalEvidence(
        name=name, actual=actual, expected_low=low, expected_high=high, guard_mm=guard,
        outside_amount=outside, status=status,
    )


def evaluate_completeness(
    spec: SpecificationV01,
    b: WorkerBObservation | None,
    diagnostics: dict[str, WorkerDiagnostic],
) -> CompletenessCheck:
    if spec.completeness == "open":
        return open_completeness()
    diagnostic = diagnostics.get("worker_b")
    if (diagnostic is None or diagnostic.status != "ok" or not diagnostic.ran
            or diagnostic.timed_out or diagnostic.exit_code != 0 or b is None):
        return unavailable_completeness("Closed completeness requires a successful same-STEP Worker B observation")
    manifest = b.supplement.surface_manifest
    if manifest is None:
        return unavailable_completeness("Closed completeness requires the Worker B surface manifest")
    if manifest.ambiguous_face_count:
        return unavailable_completeness(
            f"Worker B surface manifest contains {manifest.ambiguous_face_count} ambiguous faces"
        )
    try:
        expected = derive_expected_surfaces(spec)
    except DerivationUnsupported as exc:
        return unavailable_completeness(f"Surface expectation derivation is unsupported: {exc}")
    result = match_surfaces(manifest, expected)
    centroid = b.inspection.centroid_mm
    intervals = [
        _interval("volume", b.inspection.volume_mm3, expected.volume_mm3, MEASUREMENT_GUARD_VOLUME_MM3),
        _interval("total_area", manifest.total_area_mm2, expected.total_area_mm2, MEASUREMENT_GUARD_AREA_MM2),
        _interval(
            "centroid_x", centroid[0] if centroid is not None else None, expected.centroid_xy_mm[0], FLOAT_GUARD_MM,
        ),
        _interval(
            "centroid_y", centroid[1] if centroid is not None else None, expected.centroid_xy_mm[1], FLOAT_GUARD_MM,
        ),
    ]
    if result.ambiguous:
        status, reason = CheckStatus.UNSUPPORTED, "; ".join(result.ambiguous)
    elif any(item.actual is None for item in intervals):
        status, reason = CheckStatus.UNSUPPORTED, "A whole-part measurement is missing"
    elif any(item.status == CheckStatus.UNSUPPORTED for item in intervals):
        status, reason = CheckStatus.UNSUPPORTED, "Rounded comparisons straddle a whole-part interval guard"
    elif result.unaccounted_area_mm2 > result.gate_mm2 + 1e-12:
        status = CheckStatus.FAIL
        reason = (
            f"Unaccounted surface area {result.unaccounted_area_mm2:.9g} mm^2 exceeds "
            f"the gate {result.gate_mm2:.9g} mm^2"
        )
    elif any(item.status == CheckStatus.FAIL for item in intervals):
        status = CheckStatus.FAIL
        failed = [item.name for item in intervals if item.status == CheckStatus.FAIL]
        reason = f"Whole-part measurements outside conservative intervals: {', '.join(failed)}"
    else:
        status, reason = CheckStatus.PASS, "All observed surfaces are accounted for within the derived intervals"
    return CompletenessCheck(
        status=status,
        mode="closed",
        reason=reason,
        unaccounted_groups=[
            CompletenessGroupEvidence(
                group_index=group.group_index,
                surface_type=group.signature.subtype,
                area_mm2=group.total_area_mm2,
                centroid_mm=group.area_weighted_centroid_mm,
                bbox_min_mm=group.bbox_min_mm,
                bbox_max_mm=group.bbox_max_mm,
            )
            for group in result.unaccounted_observations
        ],
        unaccounted_area_mm2=result.unaccounted_area_mm2,
        gate_mm2=result.gate_mm2,
        tiny_face_count=result.tiny_face_count,
        tiny_face_total_area_mm2=result.tiny_face_total_area_mm2,
        tiny_face_limit=8,
        tiny_face_area_limit_mm2=0.1,
        deficit_area_mm2=result.deficit_area_mm2,
        deficit_evidence=[
            CompletenessDeficitEvidence(
                expected_label=pair.expected_label,
                observed_group_index=pair.observed_group_index,
                deficit_area_mm2=pair.deficit_area,
            )
            for pair in result.matched if pair.deficit_area > 0
        ],
        ambiguous=result.ambiguous,
        intervals=intervals,
    )


def apply_completeness(
    spec: SpecificationV01, b: WorkerBObservation | None,
    diagnostics: dict[str, WorkerDiagnostic], checks: FiveChecks,
) -> None:
    checks.completeness = evaluate_completeness(spec, b, diagnostics)
