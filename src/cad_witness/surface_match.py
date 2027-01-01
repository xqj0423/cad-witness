"""Closed-world matching prototype (stage 2A, pure functions).

Consumes an observed :class:`~cad_witness.surface_signature.SurfaceManifest`
and derived :class:`~cad_witness.surface_expectations.WholePartExpectations`,
and reports — without judging or gating anything — which observed groups are
accounted for by expectations, which expectation groups are missing, and
which area is unaccounted.

Matching semantics:
- A candidate observation must first satisfy the signature-parameter
  windows (normal/offset/axis/axis-point/radius/semi-angle as declared
  per expected group; plane offset, hole axis angle, and cylinder
  axis-point windows come from the spec tolerances).
- Then the observed group's area must lie inside the expected area
  interval. Excess above the interval is decision-bearing unaccounted
  area. Deficit below the interval is recorded separately as evidence;
  it never contributes to the unaccounted-area decision.
- An unmatched observation group contributes its full area as
  unaccounted.
- Ambiguity: if one observation group satisfies the parameter windows of
  more than one expected group, or if more than one observation group
  contends for the same expected group, no assignment is made and an
  `ambiguous` reason is returned. Nothing is force-assigned.

Policy constants (stage 2B):
- UNACCOUNTED_AREA_ABS_MM2 = 0.5: absolute floor, far above measured
  STEP integration noise (~1e-9 relative) while catching the smallest
  required adversarial features.
- UNACCOUNTED_AREA_REL = 1e-4: relative guard aligned with the existing
  cylindrical lateral-area measurement guard in observations.py. The
  gate is max(abs, rel * total_observed_area).
- TINY_FACE_COUNT_LIMIT = 8 and TINY_FACE_TOTAL_AREA_MM2 = 0.1: tiny
  (sliver) faces are tolerated individually, but once more than 8 of
  them appear, or their combined area exceeds 0.1 mm^2, they are no
  longer ignored and the aggregate is reported as unaccounted. 0.1 mm^2
  is one fifth of the absolute gate, enough for numerical slivers while
  catching systematic residue.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .surface_expectations import ExpectedGroup, WholePartExpectations
from .surface_signature import SurfaceGroup, SurfaceManifest, Vec3

UNACCOUNTED_AREA_ABS_MM2: float = 0.5
UNACCOUNTED_AREA_REL: float = 1e-4
TINY_FACE_COUNT_LIMIT: int = 8
TINY_FACE_TOTAL_AREA_MM2: float = 0.1


@dataclass
class MatchedPair:
    expected_label: str
    observed_group_index: int
    area_delta: float  # observed - expected midpoint (evidence only)
    area_out_of_band: bool
    excess_area: float  # above interval high: decision-bearing
    deficit_area: float  # below interval low: evidence only


@dataclass
class MatchResult:
    matched: list[MatchedPair] = field(default_factory=list)
    missing_expected: list[str] = field(default_factory=list)
    unaccounted_observations: list[SurfaceGroup] = field(default_factory=list)
    unaccounted_area_mm2: float = 0.0
    deficit_area_mm2: float = 0.0
    gate_mm2: float = 0.0
    ambiguous: list[str] = field(default_factory=list)
    tiny_flagged: bool = False
    tiny_summary: str = ""
    tiny_face_count: int = 0
    tiny_face_total_area_mm2: float = 0.0


def _axis_within(observed: Vec3, nominal: Vec3, tolerance_deg: float | None) -> bool:
    if not tolerance_deg:
        return tuple(round(c, 12) for c in observed) == tuple(round(c, 12) for c in nominal)
    x, y, z = observed
    u, v, w = nominal
    cross_norm = math.hypot(y * w - z * v, z * u - x * w, x * v - y * u)
    # An axis is an undirected line. atan2 retains resolution near zero tilt.
    dot = abs(x * u + y * v + z * w)
    return (cross_norm != 0 or dot != 0) and math.degrees(math.atan2(cross_norm, dot)) <= tolerance_deg


def _windows_hit(observed: SurfaceGroup, expected: ExpectedGroup) -> bool:
    """Do the observed canonical parameters fall inside every declared window?"""
    signature = observed.signature
    if signature.kind != expected.kind or signature.subtype != expected.subtype:
        return False
    if expected.normal is not None and signature.normal is not None:
        if tuple(round(c, 12) for c in signature.normal) != tuple(round(c, 12) for c in expected.normal):
            return False
    if expected.offset_mm is not None:
        in_window = (
            signature.offset_mm is not None
            and expected.offset_mm.low <= signature.offset_mm <= expected.offset_mm.high
        )
        if not in_window:
            return False
    if expected.axis is not None:
        if signature.axis is None or not _axis_within(signature.axis, expected.axis, expected.axis_tolerance_deg):
            return False
    if expected.axis_point_mm is not None:
        if signature.axis_point_mm is None:
            return False
        for observed_coord, window in zip(signature.axis_point_mm, expected.axis_point_mm, strict=True):
            if not (window.low <= observed_coord <= window.high):
                return False
    if expected.radius_mm is not None:
        in_window = (
            signature.radius_mm is not None
            and expected.radius_mm.low <= signature.radius_mm <= expected.radius_mm.high
        )
        if not in_window:
            return False
    if expected.semi_angle_deg is not None:
        if signature.semi_angle_deg is None or not (
            expected.semi_angle_deg.low <= signature.semi_angle_deg <= expected.semi_angle_deg.high
        ):
            return False
    return True


def _area_verdict(observed_area: float, expected: ExpectedGroup) -> tuple[bool, float, float]:
    interval = expected.area_mm2
    if interval.low <= observed_area <= interval.high:
        return (False, 0.0, 0.0)
    if observed_area > interval.high:
        return (True, observed_area - interval.high, 0.0)
    return (True, 0.0, interval.low - observed_area)


def match_surfaces(
    observed: SurfaceManifest,
    expected: WholePartExpectations,
    *,
    unaccounted_abs_mm2: float = UNACCOUNTED_AREA_ABS_MM2,
    unaccounted_rel: float = UNACCOUNTED_AREA_REL,
    tiny_count_limit: int = TINY_FACE_COUNT_LIMIT,
    tiny_total_area_mm2: float = TINY_FACE_TOTAL_AREA_MM2,
) -> MatchResult:
    """Match observed groups against expected groups; never assigns ambiguously."""
    result = MatchResult()
    parameter_hits: dict[int, list[int]] = {}
    for observed_index, observation in enumerate(observed.groups):
        hits = [
            expected_index for expected_index, expectation in enumerate(expected.groups)
            if _windows_hit(observation, expectation)
        ]
        if len(hits) > 1:
            labels = ", ".join(expected.groups[i].label for i in hits)
            result.ambiguous.append(
                f"observed group {observation.group_index} satisfies the parameter windows of: {labels}"
            )
            continue
        parameter_hits[observed_index] = hits

    contention: dict[int, list[int]] = {}
    for observed_index, hits in parameter_hits.items():
        if not hits:
            continue
        expected_index = hits[0]
        contention.setdefault(expected_index, []).append(observed_index)
        if len(contention[expected_index]) > 1:
            result.ambiguous.append(
                f"expected group '{expected.groups[expected_index].label}' is contended by observed groups "
                + ", ".join(str(observed.groups[i].group_index) for i in contention[expected_index])
            )

    consumed_expected: set[int] = set()
    consumed_observed: set[int] = set()
    for expected_index, candidates in sorted(contention.items()):
        if len(candidates) > 1:
            continue
        expected_group = expected.groups[expected_index]
        observed_index = candidates[0]
        observation = observed.groups[observed_index]
        out_of_band, excess, deficit = _area_verdict(observation.total_area_mm2, expected_group)
        result.matched.append(MatchedPair(
            expected_label=expected_group.label,
            observed_group_index=observation.group_index,
            area_delta=observation.total_area_mm2 - (expected_group.area_mm2.low + expected_group.area_mm2.high) / 2,
            area_out_of_band=out_of_band,
            excess_area=excess,
            deficit_area=deficit,
        ))
        consumed_expected.add(expected_index)
        consumed_observed.add(observed_index)

    for expected_index, expected_group in enumerate(expected.groups):
        if expected_index not in consumed_expected:
            result.missing_expected.append(expected_group.label)

    unaccounted = 0.0
    for observed_index, observation in enumerate(observed.groups):
        if observed_index in consumed_observed:
            continue
        ambiguous_hit = any(
            f"observed group {observation.group_index} satisfies" in reason for reason in result.ambiguous
        )
        if ambiguous_hit:
            continue
        result.unaccounted_observations.append(observation)
        unaccounted += observation.total_area_mm2
    for pair in result.matched:
        unaccounted += pair.excess_area

    result.unaccounted_area_mm2 = unaccounted
    result.deficit_area_mm2 = math.fsum(pair.deficit_area for pair in result.matched)
    gate = max(unaccounted_abs_mm2, unaccounted_rel * observed.total_area_mm2)

    tiny = [face for face in observed.faces if face.tiny]
    result.tiny_face_count = len(tiny)
    result.tiny_face_total_area_mm2 = math.fsum(face.area_mm2 for face in tiny)
    if len(tiny) > tiny_count_limit or result.tiny_face_total_area_mm2 > tiny_total_area_mm2:
        result.tiny_flagged = True
        result.tiny_summary = (
            f"tiny faces exceed the aggregate policy: count={len(tiny)} > {tiny_count_limit} or "
            f"total={result.tiny_face_total_area_mm2:.6f} mm^2 > {tiny_total_area_mm2} mm^2"
        )
        result.unaccounted_area_mm2 += result.tiny_face_total_area_mm2

    result.unaccounted_area_mm2 = round(result.unaccounted_area_mm2, 9)
    result.deficit_area_mm2 = round(result.deficit_area_mm2, 9)
    result.gate_mm2 = gate
    return result
