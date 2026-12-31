"""Five independent acceptance checks over typed, same-input worker observations."""

from __future__ import annotations

import math
from decimal import Context, localcontext
from functools import cache
from itertools import islice

from .constants import CheckStatus
from .matching import MAX_TIED_ASSIGNMENTS, HoleMatchingError, ObservedHole, reconcile_holes, tied_assignments
from .observations import RECESSED_KINDS, WorkerAObservation, WorkerBObservation
from .report_schema import (
    MULTISOLID_HOLE_CHECK_REASON,
    DimensionsCheck,
    ExtraHoleEvidence,
    FiveChecks,
    HoleDiameterEvidence,
    HoleDiametersCheck,
    HolePositionEvidence,
    HolePositionsCheck,
    InputProvenance,
    MeasurementItem,
    SolidValidityCheck,
    SolidValidityMeasured,
    TopologyCheck,
    TopologyMeasured,
    WorkerDiagnostic,
    _decimal_radial_squared,
    _decimal_scalar_delta,
    _diameter_passes,
    _dimension_actuals,
    _joint_center_passes,
    _limit,
    _measurement_passes,
    _number,
    _position_passes,
    _validate_dimension_agreement,
    _within,
    canonical_radial_delta,
    canonical_scalar_delta,
    derive_spec_expectations,
    record_confirmed_zero_holes,
)
from .spec_schema import SpecificationV01

PASS, FAIL, UNSUPPORTED = CheckStatus.PASS, CheckStatus.FAIL, CheckStatus.UNSUPPORTED
B_SOURCE = "Worker B OCP observation"
AB_SOURCE = "Worker A and Worker B unrounded observations"


def _status(passes: bool) -> CheckStatus:
    return PASS if passes else FAIL


def _combined(items, *, failed: bool = False) -> CheckStatus:
    statuses = {item.status for item in items}
    return FAIL if failed or FAIL in statuses else UNSUPPORTED if UNSUPPORTED in statuses else PASS


def _measure(name: str, expected, actual, tolerance=None, *, source=B_SOURCE) -> MeasurementItem:
    item = MeasurementItem(
        name=name,
        status=UNSUPPORTED,
        expected=expected,
        tolerance=tolerance,
        evidence_source=source,
    )
    if actual is not None:
        item.actual = actual
        item.delta = (
            canonical_scalar_delta(actual, expected) if type(actual) is not bool else int(actual) - int(expected)
        )
        item.status = _status(_measurement_passes(item))
    return item


def _topology_and_validity(
    spec: SpecificationV01,
    a: WorkerAObservation | None,
    b: WorkerBObservation,
    checks: FiveChecks,
) -> None:
    topology, validity = checks.topology.measured, checks.solid_validity.measured
    solid_count = _measure(
        "solid_count",
        spec.topology.solid_count,
        topology.solid_count if a is None or a.solids == topology.solid_count else None,
        0,
    )
    occt_valid = _measure(
        "occt_valid", True, validity.occt_valid if a is None or a.valid == validity.occt_valid else None
    )
    for item in (solid_count, occt_valid):
        if item.status == UNSUPPORTED:
            item.detail = f"{item.name} conflicts between Worker A and Worker B"
    if "solid_count" not in spec.topology.model_fields_set:
        solid_count.detail = "v0.1 specification defaults to one solid." + (
            f" {solid_count.detail}" if solid_count.detail else ""
        )
    closure = _measure("closed_shell", True, topology.all_shells_closed)
    topo_items = [solid_count, closure]
    for name in ("face_count", "edge_count"):
        actual, expected = getattr(topology, name), getattr(spec.topology, name)
        topo_items.append(
            MeasurementItem(name=name, status=CheckStatus.NOT_VERIFIED, actual=actual, evidence_source=B_SOURCE)
            if expected is None
            else _measure(name, expected, actual, 0)
        )
    volume = _measure("positive_volume", 0, b.inspection.volume_mm3)
    volume.detail = "Requires volume_mm3 > 0."
    validity_items = [occt_valid, volume, closure]
    checks.topology = TopologyCheck(status=_combined(topo_items), items=topo_items, measured=topology)
    checks.solid_validity = SolidValidityCheck(
        status=_combined(validity_items), items=validity_items, measured=validity
    )


def _dimensions(spec: SpecificationV01, a: WorkerAObservation, b: WorkerBObservation) -> DimensionsCheck:
    nominal, _, _ = derive_spec_expectations(spec)
    flange = spec.part_type == "circular_flange"
    cylinders = b.supplement.outer_cylinders
    result = DimensionsCheck(status=UNSUPPORTED)
    if flange and not cylinders:
        expected, tolerance = nominal["outer_diameter"]
        result.status = FAIL
        result.outer_cylinder_is_full_360 = result.outer_cylinder_continuous_cap_to_cap = False
        result.items = [
            MeasurementItem(
                name="outer_diameter",
                status=FAIL,
                expected=expected,
                tolerance=tolerance,
                evidence_source=B_SOURCE,
                detail="No convex outer cylindrical wall was observed",
            )
        ]
        return result
    if flange:
        if len(cylinders) != 1:
            result.reason = "Multiple convex outer cylinders make flange evidence ambiguous"
            return result
        cylinder = cylinders[0]
        result.worker_b_outer_cylinder_index = 0
        result.outer_cylinder_is_full_360 = cylinder.is_full_360
        result.outer_cylinder_continuous_cap_to_cap = cylinder.continuous_cap_to_cap
        if not cylinder.is_full_360 or not cylinder.continuous_cap_to_cap or cylinder.has_inner_cutout:
            result.reason = "Outer cylindrical wall does not have intact cap-to-cap coverage"
            return result

    profile_type = "circle" if flange else "polygon"
    profiles = a.outline.profiles or []
    has_profile_measurements = (
        all(profile.center is not None and profile.radius is not None for profile in profiles)
        if flange
        else all(profile.vertices and len(profile.vertices) >= 3 for profile in profiles)
    )
    if (
        a.outline.planes_z is None
        or not profiles
        or any(profile.type != profile_type for profile in profiles)
        or not has_profile_measurements
    ):
        result.reason = f"Worker A did not observe the required {profile_type} external cap outlines"
        return result

    result.items = [MeasurementItem(name=name, status=PASS) for name in nominal]
    values = _dimension_actuals(result, b)
    result.items = [
        _measure(name, expected, values.get(name), tol, source=AB_SOURCE) for name, (expected, tol) in nominal.items()
    ]
    centers = [item for item in result.items if item.name in {"center_x", "center_y"}]
    groups = [[item] for item in result.items if item not in centers]
    if centers:
        groups.append(centers)
    for group in groups:
        probe = DimensionsCheck(status=UNSUPPORTED, items=group)
        try:
            _validate_dimension_agreement(probe, a, b)
        except ValueError as exc:
            for item in group:
                item.status, item.actual, item.delta = UNSUPPORTED, None, None
                item.detail = str(exc)
        else:
            center_passes = _joint_center_passes(probe)
            if center_passes is not None:
                for item in group:
                    item.status = _status(center_passes)
    result.status = _combined(result.items)
    return result


def _position_nominals(hole_id, nominal):
    return HolePositionEvidence(
        hole_id=hole_id,
        status=UNSUPPORTED,
        kind=nominal["kind"],
        expected_xy_mm=nominal["xy"],
        expected_axis=nominal["axis"],
        expected_depth_mm=nominal["depth"],
        expected_angle_deg=nominal["angle"],
        angle_tolerance_deg=nominal["angle_tolerance"],
        expected_opening=nominal["opening"],
        position_tolerance_mm=nominal["position_tolerance"],
        depth_tolerance_mm=nominal["depth_tolerance"],
        evidence_source=AB_SOURCE,
    )


def _diameter_nominals(hole_id, nominal):
    return HoleDiameterEvidence(
        hole_id=hole_id,
        status=UNSUPPORTED,
        expected_mm=nominal["diameter"],
        expected_outer_diameter_mm=nominal["outer_diameter"],
        outer_diameter_tolerance_mm=nominal["outer_tolerance"],
        tolerance_mm=nominal["diameter_tolerance"],
        evidence_source=AB_SOURCE,
    )


def _compare_hole(hole_id, nominal, obs: ObservedHole) -> tuple[HolePositionEvidence, HoleDiameterEvidence]:
    b = obs.b
    kind = nominal["kind"]
    if kind != b.kind and (kind in RECESSED_KINDS or b.kind in RECESSED_KINDS):
        raise HoleMatchingError(f"{hole_id}: expected {kind} structure, observed {b.kind}")
    position, diameter = _position_nominals(hole_id, nominal), _diameter_nominals(hole_id, nominal)
    for item in (position, diameter):
        item.worker_a_hole_index, item.worker_b_hole_index = obs.a_index, obs.b_index
    position.actual_xy_mm, position.actual_axis = b.center_xy_mm, b.axis
    position.delta_x_mm, position.delta_y_mm = (
        canonical_scalar_delta(actual, expected)
        for actual, expected in zip(b.center_xy_mm, position.expected_xy_mm, strict=True)
    )
    position.radial_delta_mm = canonical_radial_delta(b.center_xy_mm, position.expected_xy_mm)
    position.actual_opening = b.opening
    if b.kind in ("blind", "counterbore"):
        position.actual_depth_mm = b.depth_mm if b.kind == "blind" else b.recess_depth_mm
        if position.expected_depth_mm is not None:
            position.delta_depth_mm = canonical_scalar_delta(position.actual_depth_mm, position.expected_depth_mm)
    if b.kind == "countersink":
        position.actual_angle_deg = 2 * b.semi_angle_deg
        position.delta_angle_deg = canonical_scalar_delta(position.actual_angle_deg, position.expected_angle_deg)
    try:
        position.status = _status(_position_passes(position, obs.a, b))
    except ValueError as exc:
        position = _position_nominals(hole_id, nominal)
        position.issue_kind = "source_conflict"
        position.repair_hint = str(exc)
    if position.status == FAIL:
        dx, dy = position.delta_x_mm, position.delta_y_mm
        xy_passes = _position_xy_passes(position)
        angle_fails = (
            b.kind == "countersink"
            and position.kind == "countersink"
            and position.expected_angle_deg is not None
            and position.angle_tolerance_deg is not None
            and b.semi_angle_deg is not None
            and abs(_number(b.semi_angle_deg) - _number(position.expected_angle_deg) / 2)
            > _limit(position.angle_tolerance_deg) / 2
        )
        depth_fails = (
            b.kind in ("blind", "counterbore")
            and position.kind == b.kind
            and position.actual_depth_mm is not None
            and position.expected_depth_mm is not None
            and position.depth_tolerance_mm is not None
            and not _within(position.actual_depth_mm, position.expected_depth_mm, position.depth_tolerance_mm)
        )
        position.issue_kind = (
            "kind"
            if b.kind != position.kind
            else "opening"
            if position.expected_opening != b.opening and b.kind != "through"
            else "position"
            if not xy_passes
            else "angle" if b.kind == "countersink" else "depth"
        )
        hints = []
        if not xy_passes:
            hints.append(
                f"signed XY deviation X {dx:+.12g} mm, Y {dy:+.12g} mm. "
                f"move X {-dx:+.12g} mm and Y {-dy:+.12g} mm to nominal"
            )
        if b.kind != position.kind:
            hints.append(f"change {b.kind} hole to {position.kind}")
        elif b.kind != "through":
            if b.opening != position.expected_opening:
                hints.append(f"open from {position.expected_opening} instead of {b.opening}")
            if angle_fails and position.delta_angle_deg is not None:
                delta = position.delta_angle_deg
                hints.append(f"included angle deviation {delta:+.12g} deg; adjust by {-delta:+.12g} deg")
            if depth_fails and position.delta_depth_mm is not None:
                hints.append(
                    f"depth deviation {position.delta_depth_mm:+.12g} mm; adjust by {-position.delta_depth_mm:+.12g} mm"
                )
        position.repair_hint = f"{hole_id}: " + ". ".join(hints)
    diameter.actual_mm = b.diameter_mm
    diameter.delta_mm = canonical_scalar_delta(b.diameter_mm, diameter.expected_mm)
    diameter.angular_coverage_deg, diameter.merged_face_count = b.angular_coverage_deg, b.face_count
    if b.kind in RECESSED_KINDS:
        diameter.actual_outer_diameter_mm = b.outer_diameter_mm
        diameter.delta_outer_diameter_mm = canonical_scalar_delta(
            b.outer_diameter_mm, diameter.expected_outer_diameter_mm
        )
    try:
        diameter.status = _status(_diameter_passes(diameter, obs.a, b))
    except ValueError as exc:
        diameter = _diameter_nominals(hole_id, nominal)
        diameter.repair_hint = str(exc)
    if diameter.status == FAIL:
        hints = []
        for name, actual, expected, delta, tol in (
            ("diameter", diameter.actual_mm, diameter.expected_mm, diameter.delta_mm, diameter.tolerance_mm),
            (
                f"{kind} diameter",
                diameter.actual_outer_diameter_mm,
                diameter.expected_outer_diameter_mm,
                diameter.delta_outer_diameter_mm,
                diameter.outer_diameter_tolerance_mm,
            ),
        ):
            if (
                actual is not None
                and expected is not None
                and delta is not None
                and tol is not None
                and not _within(actual, expected, tol)
            ):
                hints.append(f"{name} deviation {delta:+.12g} mm. Adjust {name} by {-delta:+.12g} mm.")
        diameter.repair_hint = f"{hole_id}: " + " ".join(hints)
    return position, diameter


def _position_xy_passes(position: HolePositionEvidence) -> bool:
    assert position.actual_xy_mm is not None
    dx, dy = (
        _decimal_scalar_delta(actual, expected)
        for actual, expected in zip(position.actual_xy_mm, position.expected_xy_mm, strict=True)
    )
    return _decimal_radial_squared(dx, dy) <= _limit(position.position_tolerance_mm) ** 2


def _assigned_holes(spec: SpecificationV01, observed: list[ObservedHole], checks: FiveChecks) -> None:
    _, nominal, _ = derive_spec_expectations(spec)
    ids = tuple(nominal)

    @cache
    def compare(i, j):
        return _compare_hole(ids[i], nominal[ids[i]], observed[j])

    def signature(pairs):
        outcomes = {i: tuple(item.status for item in compare(i, j)) for i, j in pairs}
        return tuple(outcomes.get(i, (FAIL, FAIL)) for i in range(len(ids)))

    chosen = ()
    if ids and observed:
        cost = [[math.dist(nominal[id_]["xy"], obs.b.center_xy_mm) for obs in observed] for id_ in ids]
        optimum, assignments = tied_assignments(cost)
        chosen = next(assignments)
        first = signature(chosen)
        for index, other in enumerate(islice(assignments, MAX_TIED_ASSIGNMENTS), start=2):
            alternative = signature(other)
            changed = [id_ for id_, x, y in zip(ids, first, alternative, strict=True) if x != y]
            if changed:
                _unsupported_holes(
                    checks,
                    f"Tied total cost near {optimum:.12g} mm changes outcomes for {', '.join(changed)}",
                    ambiguous=True,
                )
                return
            if index > MAX_TIED_ASSIGNMENTS:
                if len(ids) == len(observed) and all(
                    tuple(item.status for item in compare(i, j)) == first[i]
                    for i in range(len(ids))
                    for j in range(len(observed))
                ):
                    break
                _unsupported_holes(
                    checks, f"Tied total cost near {optimum:.12g} mm exceeds the assignment limit", ambiguous=True
                )
                return
    matched = dict(chosen)
    used = set(matched.values())
    for i, hole_id in enumerate(ids):
        if i not in matched and nominal[hole_id]["kind"] in RECESSED_KINDS:
            raise HoleMatchingError(f"{hole_id}: no matching {nominal[hole_id]['kind']} structure")
    if any(obs.b.kind in RECESSED_KINDS for j, obs in enumerate(observed) if j not in used):
        raise HoleMatchingError("No specification matches the observed recessed hole structure")
    position_items, diameter_items = [], []
    for i, hole_id in enumerate(ids):
        if i in matched:
            p, d = compare(i, matched[i])
        else:
            p, d = _position_nominals(hole_id, nominal[hole_id]), _diameter_nominals(hole_id, nominal[hole_id])
            p.status = d.status = FAIL
            p.issue_kind = "missing"
            p.repair_hint = f"Add {hole_id} at {p.expected_xy_mm} mm with diameter {d.expected_mm:g} mm."
            d.repair_hint = p.repair_hint
        position_items.append(p)
        diameter_items.append(d)

    extras = [
        ExtraHoleEvidence(
            actual_xy_mm=obs.b.center_xy_mm,
            diameter_mm=obs.b.diameter_mm,
            kind=obs.b.kind,
            depth_mm=obs.b.depth_mm,
            axis=obs.b.axis,
            worker_b_hole_index=obs.b_index,
            evidence_source=AB_SOURCE,
            detail=f"Remove unexpected hole at {obs.b.center_xy_mm} mm (diameter {obs.b.diameter_mm:g} mm).",
        )
        for j, obs in enumerate(observed)
        if j not in used
    ]
    checks.hole_positions = HolePositionsCheck(
        status=_combined(position_items, failed=bool(extras)),
        expected_count=len(ids),
        actual_count=len(observed),
        holes=position_items,
        extra_holes=extras,
    )
    checks.hole_diameters = HoleDiametersCheck(status=_combined(diameter_items), holes=diameter_items)


def _unsupported_holes(checks: FiveChecks, reason: str, *, ambiguous: bool = False) -> None:
    checks.hole_positions = HolePositionsCheck(
        status=UNSUPPORTED, reason=reason, ambiguity_detail=reason if ambiguous else None
    )
    checks.hole_diameters = HoleDiametersCheck(status=UNSUPPORTED, reason=reason)


def evaluate_checks(
    spec: SpecificationV01,
    inputs: InputProvenance,
    diagnostics: dict[str, WorkerDiagnostic],
    a: WorkerAObservation | None,
    b: WorkerBObservation,
    checks: FiveChecks,
) -> None:
    """Fill the five checks while retaining independently confirmed failures."""
    with localcontext(Context(prec=1600)):
        checks.topology.measured = TopologyMeasured(**b.topology_values())
        checks.solid_validity.measured = SolidValidityMeasured(**b.validity_values())
        inspection, supplement = b.inspection, b.supplement
        if inspection.solid_count or inspection.shell_count or inspection.face_count:
            _topology_and_validity(spec, a, b, checks)
        if spec.topology.solid_count > 1:
            checks.dimensions.reason = "v0.1 single-solid dimensions check does not support solid_count > 1"
            _unsupported_holes(checks, MULTISOLID_HOLE_CHECK_REASON)
            return
        if a is None or diagnostics["worker_b"].status != "ok":
            return
        if (
            inspection.solid_count != 1
            or a.solids != 1
            or not (
                supplement.all_shells_closed and inspection.topology_valid and a.valid and inspection.volume_mm3 > 0
            )
        ):
            reason = "Dual-source geometry checks require one valid, closed solid"
        elif supplement.non_z_cylindrical_face_count:
            reason = "Measured cylindrical axis exceeds the supported ±Z angular threshold"
        elif b.has_unsupported_surfaces:
            reason = "Unsupported STEP surface or cone without a complete coaxial countersink and through pilot"
        else:
            reason = None
        if reason:
            checks.dimensions.reason = reason
            _unsupported_holes(checks, reason)
            return
        checks.dimensions = _dimensions(spec, a, b)
        if b.has_unresolved_fillet_arcs:
            _unsupported_holes(checks, "Observed fillet arcs are outside the supported hole verification scope")
            return
        try:
            observed = reconcile_holes(a.holes, supplement.raw_holes)
            if spec.holes and not observed and not any(h.kind in RECESSED_KINDS for h in spec.holes):
                record_confirmed_zero_holes(spec, inputs, diagnostics, checks)
                return
            _assigned_holes(spec, observed, checks)
        except HoleMatchingError as exc:
            _unsupported_holes(checks, str(exc))
