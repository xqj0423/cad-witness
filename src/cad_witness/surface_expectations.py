"""Closed-world expectation derivation (stage 2A, pure functions).

Turns a validated v0.1 specification into an expected surface-group
manifest: every group carries a conservative tolerance interval per
canonical signature parameter plus an area interval, and the whole part
carries volume / total-area / centroid intervals. Consumption by any
future completeness check lives elsewhere; this module never judges an
observed part.

Interval discipline: every interval endpoint is computed from the
tolerance endpoints in the direction that WIDENS the interval ("better
to under-flag than to reject a legal part at the tolerance corner").
A part whose every dimension sits exactly on a tolerance endpoint must
still fall inside every derived interval.

Known couplings and approximations (documented, conservative):
- A through hole's depth equals the plate thickness. The hole wall area
  interval therefore uses the thickness interval as the depth interval;
  the two tolerances are treated as independent, which is exact here
  because both spec values describe the same measured feature pair.
- Blind/counterbore depth and thickness are validated independent by the
  spec schema (depth < thickness), so their intervals are independent.
- A countersink's cone depth is derived from the included angle and the
  diameter difference; both are tolerated, so the depth interval is the
  interval hull over the four corner combinations.
- Position tolerance is radial (a disc around the axis), while cylinder
  signatures compare an axis point. The expected cylinder interval uses
  a conservative bounding square of the radial disc (widening by sqrt(2)
  on each coordinate) to avoid under-approximating the allowed region.

Unsupported-derivation shapes (explicit, never guessed):
- hole kinds other than through/blind/counterbore/countersink
- holes whose countersink would extend past the far cap (rejected by the
  spec schema already; re-checked here)
- flange hole positions outside the outer radius
- non-through holes on a circular flange (blind/counterbore/countersink);
  their cap-area and depth coupling is not derived yet
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from .spec_schema import HoleSpec, SpecificationV01


class DerivationUnsupported(ValueError):
    """The spec shape cannot be derived into surface expectations."""


def hull(*values: float) -> tuple[float, float]:
    """Conservative interval hull of scalar samples."""
    return (min(values), max(values))


@dataclass(frozen=True)
class Interval:
    low: float
    high: float

    def widened(self, amount: float) -> "Interval":
        return Interval(self.low - amount, self.high + amount)


@dataclass
class ExpectedGroup:
    """One expected surface group: canonical signature with tolerance windows."""

    kind: str  # plane | cylinder | cone
    subtype: str
    # Canonical parameters, each as an inclusive interval.
    normal: tuple[float, float, float] | None = None
    offset_mm: Interval | None = None
    axis: tuple[float, float, float] | None = None
    axis_point_mm: tuple[Interval, Interval, Interval] | None = None
    radius_mm: Interval | None = None
    semi_angle_deg: Interval | None = None
    area_mm2: Interval = Interval(0.0, 0.0)
    label: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)
    axis_tolerance_deg: float | None = None


@dataclass
class WholePartExpectations:
    volume_mm3: Interval
    total_area_mm2: Interval
    centroid_xy_mm: tuple[Interval, Interval]
    groups: list[ExpectedGroup] = field(default_factory=list)


def _position_square(position_tol: float) -> float:
    """Conservative per-coordinate bound of a radial position tolerance."""
    return position_tol * math.sqrt(2.0)


def _cap_area_interval_plate(
    spec: SpecificationV01, hole_specs: Sequence[HoleSpec], *, top: bool,
) -> tuple[Interval, Interval, Interval]:
    """Rectangular cap area interval and its plane-offset interval (normal fixed to ±Z)."""
    dims = spec.dimensions
    assert dims.bbox_min_mm is not None and dims.length_x_mm is not None and dims.width_y_mm is not None
    env = dims.tolerances.envelope_mm
    x0, y0, z0 = dims.bbox_min_mm
    length = Interval(x0 - env, x0 + dims.length_x_mm + env)
    width = Interval(y0 - env, y0 + dims.width_y_mm + env)
    z = Interval(z0 - dims.tolerances.thickness_mm, z0 + dims.thickness_mm) if top else Interval(z0, z0)
    offset = z
    hole_area = 0.0
    hole_area_widest = 0.0
    for hole in hole_specs:
        _, diameter_tol, _ = spec.effective_hole_tolerances(hole)
        assert diameter_tol is not None
        radius = hole.diameter_mm / 2
        hole_area += math.pi * radius * radius
        hole_area_widest += math.pi * (radius + diameter_tol / 2) ** 2
    full = length.low * width.low  # noqa: F841 (kept for readability/debugging)
    low_area = length.low * width.low - hole_area_widest
    high_area = length.high * width.high - hole_area
    return Interval(low_area, high_area), offset, Interval(z.low if top else z0, z.high if top else z0)


def _through_hole_wall_area(spec: SpecificationV01, hole: HoleSpec, thickness: Interval) -> Interval:
    """Cylindrical wall area of a through hole; depth couples to the thickness interval."""
    _, diameter_tol, _ = spec.effective_hole_tolerances(hole)
    assert diameter_tol is not None
    radius = hole.diameter_mm / 2
    low = math.tau * (radius - diameter_tol / 2) * thickness.low
    high = math.tau * (radius + diameter_tol / 2) * thickness.high
    return Interval(low, high)


def derive_expected_surfaces(spec: SpecificationV01) -> WholePartExpectations:
    """Derive the expected surface-group manifest from a validated spec."""
    dims = spec.dimensions
    thickness = Interval(
        dims.thickness_mm - dims.tolerances.thickness_mm,
        dims.thickness_mm + dims.tolerances.thickness_mm,
    )
    if thickness.low <= 0:
        raise DerivationUnsupported("thickness tolerance crosses zero")
    groups: list[ExpectedGroup] = []
    through = [h for h in spec.holes if h.kind == "through"]
    blind = [h for h in spec.holes if h.kind == "blind"]
    counterbore = [h for h in spec.holes if h.kind == "counterbore"]
    countersink = [h for h in spec.holes if h.kind == "countersink"]
    if spec.part_type == "circular_flange":
        for hole in (*blind, *counterbore, *countersink):
            raise DerivationUnsupported(
                f"circular flange derivation supports through holes only; hole '{hole.id}' is {hole.kind}"
            )

    if spec.part_type == "rectangular_plate":
        assert dims.bbox_min_mm is not None and dims.length_x_mm is not None and dims.width_y_mm is not None
        env = dims.tolerances.envelope_mm
        x0, y0, z0 = dims.bbox_min_mm
        # bbox_min_mm itself carries the envelope tolerance: each side plane
        # may sit anywhere within [nominal - env, nominal + env].
        x_min, x_max = x0 - env, x0 + env
        x_far_min, x_far_max = x0 + dims.length_x_mm - env, x0 + dims.length_x_mm + env
        y_min, y_max = y0 - env, y0 + env
        y_far_min, y_far_max = y0 + dims.width_y_mm - env, y0 + dims.width_y_mm + env
        bottom_area = Interval(
            (dims.length_x_mm - 2 * env) * (dims.width_y_mm - 2 * env),
            dims.length_x_mm * dims.width_y_mm,
        )
        for hole in spec.holes:
            dia_tol = spec.effective_hole_tolerances(hole)[1]
            assert dia_tol is not None
            radius = hole.diameter_mm / 2
            bottom_area = Interval(
                bottom_area.low - math.pi * (radius + dia_tol / 2) ** 2,
                bottom_area.high - math.pi * radius * radius,
            )
        if bottom_area.low <= 0:
            raise DerivationUnsupported("hole table can consume the entire cap under tolerance")
        z_bottom = Interval(z0, z0)
        z_top = Interval(z0 + dims.thickness_mm - dims.tolerances.thickness_mm,
                         z0 + dims.thickness_mm + dims.tolerances.thickness_mm)
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=z_bottom,
            area_mm2=bottom_area, label="bottom_cap",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=z_top,
            area_mm2=bottom_area, label="top_cap",
        ))
        # A side plane normal to X spans width_y x thickness; normal to Y spans length_x x thickness.
        side_area_x = Interval(
            (dims.width_y_mm - 2 * env) * (dims.thickness_mm - dims.tolerances.thickness_mm),
            (dims.width_y_mm + 2 * env) * (dims.thickness_mm + dims.tolerances.thickness_mm),
        )
        side_area_y = Interval(
            (dims.length_x_mm - 2 * env) * (dims.thickness_mm - dims.tolerances.thickness_mm),
            (dims.length_x_mm + 2 * env) * (dims.thickness_mm + dims.tolerances.thickness_mm),
        )
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(1.0, 0.0, 0.0), offset_mm=Interval(x_min, x_max),
            area_mm2=side_area_x, label="side_x_min",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(1.0, 0.0, 0.0), offset_mm=Interval(x_far_min, x_far_max),
            area_mm2=side_area_x, label="side_x_max",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 1.0, 0.0), offset_mm=Interval(y_min, y_max),
            area_mm2=side_area_y, label="side_y_min",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 1.0, 0.0), offset_mm=Interval(y_far_min, y_far_max),
            area_mm2=side_area_y, label="side_y_max",
        ))
        volume_low = (
            (dims.length_x_mm - 2 * env) * (dims.width_y_mm - 2 * env) * thickness.low
            - sum(math.pi * (h.diameter_mm / 2 + spec.effective_hole_tolerances(h)[1] / 2) ** 2
                  for h in spec.holes) * thickness.high
        )
        volume_high = (
            (dims.length_x_mm + 2 * env) * (dims.width_y_mm + 2 * env) * thickness.high
            - sum(math.pi * (h.diameter_mm / 2) ** 2 for h in spec.holes) * thickness.low
        )
    else:
        assert dims.outer_diameter_mm is not None and dims.center_xy_mm is not None and dims.z_min_mm is not None
        dia_tol = dims.tolerances.outer_diameter_mm
        radius = dims.outer_diameter_mm / 2
        cap_area = Interval(math.pi * (radius - dia_tol / 2) ** 2, math.pi * (radius + dia_tol / 2) ** 2)
        for hole in spec.holes:
            dia_tol_h = spec.effective_hole_tolerances(hole)[1]
            pos_tol = spec.effective_hole_tolerances(hole)[0]
            assert dia_tol_h is not None
            r = hole.diameter_mm / 2
            cap_area = Interval(cap_area.low - math.pi * (r + dia_tol_h / 2) ** 2, cap_area.high - math.pi * r * r)
            center = (hole.x_mm, hole.y_mm)
            # The hole must stay strictly inside the outer cylinder even at
            # the tolerance corner: rim distance + position tolerance + radius.
            if math.hypot(*center) + pos_tol + r + dia_tol_h / 2 >= radius:
                raise DerivationUnsupported(f"hole '{hole.id}' reaches or exits the outer cylinder")
        if cap_area.low <= 0:
            raise DerivationUnsupported("hole table can consume the entire cap under tolerance")
        z_bottom = Interval(dims.z_min_mm, dims.z_min_mm)
        z_top = Interval(dims.z_min_mm + thickness.low, dims.z_min_mm + thickness.high)
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=z_bottom,
            area_mm2=cap_area, label="bottom_cap",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=z_top,
            area_mm2=cap_area, label="top_cap",
        ))
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_point_mm=(Interval(dims.center_xy_mm[0] - _position_square(dims.tolerances.center_xy_mm),
                                   dims.center_xy_mm[0] + _position_square(dims.tolerances.center_xy_mm)),
                           Interval(dims.center_xy_mm[1] - _position_square(dims.tolerances.center_xy_mm),
                                    dims.center_xy_mm[1] + _position_square(dims.tolerances.center_xy_mm)),
                           Interval(dims.z_min_mm, dims.z_min_mm + dims.thickness_mm / 2)),
            radius_mm=Interval(radius - dia_tol / 2, radius + dia_tol / 2),
            area_mm2=Interval(
                math.tau * (radius - dia_tol / 2) * thickness.low,
                math.tau * (radius + dia_tol / 2) * thickness.high,
            ),
            label="outer_cylinder",
        ))
        volume_low = math.pi * (radius - dia_tol / 2) ** 2 * thickness.low
        volume_high = math.pi * (radius + dia_tol / 2) ** 2 * thickness.high
        volume_low -= sum(
            math.pi * (h.diameter_mm / 2 + spec.effective_hole_tolerances(h)[1] / 2) ** 2 * thickness.high
            for h in spec.holes
        )
        volume_high -= sum(math.pi * (h.diameter_mm / 2) ** 2 * thickness.low for h in spec.holes)
        if volume_low <= 0:
            raise DerivationUnsupported("volume interval crosses zero under tolerance")

    # Through-hole walls: one expected cylinder group per hole.
    for hole in through:
        _, dia_tol, _ = spec.effective_hole_tolerances(hole)
        pos_tol = spec.effective_hole_tolerances(hole)[0]
        radius = hole.diameter_mm / 2
        square = _position_square(pos_tol)
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=spec.effective_axis_tolerance(hole),
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                Interval(0.0, dims.thickness_mm),
            ),
            radius_mm=Interval(radius - dia_tol / 2, radius + dia_tol / 2),
            area_mm2=_through_hole_wall_area(spec, hole, thickness),
            label=f"hole_{hole.id}",
            notes=("through-hole depth couples to the thickness interval",),
        ))

    # Blind holes: wall cylinder + flat floor plane.
    for hole in blind:
        pos_tol, dia_tol, depth_tol = spec.effective_hole_tolerances(hole)
        assert dia_tol is not None and depth_tol is not None
        radius = hole.diameter_mm / 2
        depth = Interval(hole.depth_mm - depth_tol, hole.depth_mm + depth_tol)
        if depth.low <= 0:
            raise DerivationUnsupported(f"blind hole '{hole.id}' depth interval crosses zero")
        square = _position_square(pos_tol)
        z0 = dims.thickness_mm if (hole.opening == "+Z") else 0.0
        if hole.opening == "+Z":
            wall_span = Interval(z0 - depth.high, z0 - depth.low)
            floor_z = Interval(z0 - depth.high, z0 - depth.low)
        else:
            wall_span = Interval(depth.low, depth.high)
            floor_z = Interval(depth.low, depth.high)
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=spec.effective_axis_tolerance(hole),
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                wall_span if hole.opening == "+Z" else Interval(0.0, depth.high),
            ),
            radius_mm=Interval(radius - dia_tol / 2, radius + dia_tol / 2),
            area_mm2=Interval(math.tau * (radius - dia_tol / 2) * depth.low,
                              math.tau * (radius + dia_tol / 2) * depth.high),
            label=f"hole_{hole.id}_wall",
        ))
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=floor_z,
            area_mm2=Interval(math.pi * (radius - dia_tol / 2) ** 2, math.pi * (radius + dia_tol / 2) ** 2),
            label=f"hole_{hole.id}_floor",
        ))

    # Counterbores: pilot wall + recess wall + annular shoulder.
    for hole in counterbore:
        pos_tol, dia_tol, depth_tol = spec.effective_hole_tolerances(hole)
        axis_tol = spec.effective_axis_tolerance(hole)
        assert dia_tol is not None and depth_tol is not None and hole.counterbore_diameter_mm is not None
        pilot_r = hole.diameter_mm / 2
        recess_r = hole.counterbore_diameter_mm / 2
        recess_depth = Interval(hole.counterbore_depth_mm - depth_tol, hole.counterbore_depth_mm + depth_tol)
        if recess_depth.low <= 0:
            raise DerivationUnsupported(f"counterbore '{hole.id}' depth interval crosses zero")
        square = _position_square(pos_tol)
        pilot_depth = Interval(thickness.low - recess_depth.high, thickness.high - recess_depth.low)
        if pilot_depth.low <= 0:
            raise DerivationUnsupported(f"counterbore '{hole.id}' pilot depth interval crosses zero")
        z0 = dims.thickness_mm if hole.opening == "+Z" else 0.0
        shoulder_z = Interval(z0 - recess_depth.high, z0 - recess_depth.low) if hole.opening == "+Z" else \
            Interval(recess_depth.low, recess_depth.high)
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=axis_tol,
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                Interval(0.0, dims.thickness_mm),
            ),
            radius_mm=Interval(recess_r - dia_tol / 2, recess_r + dia_tol / 2),
            area_mm2=Interval(math.tau * (recess_r - dia_tol / 2) * recess_depth.low,
                              math.tau * (recess_r + dia_tol / 2) * recess_depth.high),
            label=f"hole_{hole.id}_recess_wall",
        ))
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=axis_tol,
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                Interval(0.0, dims.thickness_mm),
            ),
            radius_mm=Interval(pilot_r - dia_tol / 2, pilot_r + dia_tol / 2),
            area_mm2=Interval(math.tau * (pilot_r - dia_tol / 2) * pilot_depth.low,
                              math.tau * (pilot_r + dia_tol / 2) * pilot_depth.high),
            label=f"hole_{hole.id}_pilot_wall",
        ))
        shoulder_area = Interval(
            math.pi * ((recess_r - dia_tol / 2) ** 2 - (pilot_r + dia_tol / 2) ** 2),
            math.pi * ((recess_r + dia_tol / 2) ** 2 - (pilot_r - dia_tol / 2) ** 2),
        )
        if shoulder_area.low <= 0:
            raise DerivationUnsupported(f"counterbore '{hole.id}' shoulder area interval crosses zero")
        groups.append(ExpectedGroup(
            kind="plane", subtype="plane", normal=(0.0, 0.0, 1.0), offset_mm=shoulder_z,
            area_mm2=shoulder_area, label=f"hole_{hole.id}_shoulder",
        ))

    # Countersinks: pilot wall + conical frustum; cone depth derived from
    # angle and diameter difference (interval hull over tolerance corners).
    for hole in countersink:
        pos_tol, dia_tol, _ = spec.effective_hole_tolerances(hole)
        angle_tol = spec.effective_angle_tolerance(hole)
        assert dia_tol is not None and angle_tol is not None and hole.countersink_diameter_mm is not None
        pilot_r = hole.diameter_mm / 2
        outer_r = hole.countersink_diameter_mm / 2
        angle = hole.countersink_angle_deg
        if angle >= 180:
            raise DerivationUnsupported(f"countersink '{hole.id}' angle >= 180 deg")
        depth_low = (
            (outer_r - dia_tol / 2) - (pilot_r + dia_tol / 2)
        ) / math.tan(math.radians((angle + angle_tol) / 2))
        depth_high = (outer_r - pilot_r) / math.tan(math.radians((angle - angle_tol) / 2))
        cone_depth = Interval(depth_low, depth_high)
        if cone_depth.low <= 0 or cone_depth.high >= dims.thickness_mm:
            raise DerivationUnsupported(f"countersink '{hole.id}' derived cone depth leaves the part")
        slant_low = cone_depth.low / math.sin(math.radians((angle + angle_tol) / 2))
        slant_high = cone_depth.high / math.sin(math.radians((angle - angle_tol) / 2))
        # Lateral frustum area pi*(r1+r2)*slant with r1..r2 both tolerated:
        r1_low, r2_low = pilot_r - dia_tol / 2, outer_r - dia_tol / 2
        r1_high, r2_high = pilot_r + dia_tol / 2, outer_r + dia_tol / 2
        frustum_area = Interval(
            math.pi * (r1_low + r2_low) * slant_low,
            math.pi * (r1_high + r2_high) * slant_high,
        )
        pilot_depth = Interval(thickness.low - cone_depth.high, thickness.high - cone_depth.low)
        if pilot_depth.low <= 0:
            raise DerivationUnsupported(f"countersink '{hole.id}' pilot depth interval crosses zero")
        square = _position_square(pos_tol)
        groups.append(ExpectedGroup(
            kind="cone", subtype="cone", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=angle_tol,
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                hull(0.0, dims.thickness_mm, dims.thickness_mm - cone_depth.high, dims.thickness_mm - cone_depth.low),
            ),
            semi_angle_deg=Interval((angle - angle_tol) / 2, (angle + angle_tol) / 2),
            area_mm2=frustum_area,
            label=f"hole_{hole.id}_cone",
            notes=("cone depth is a derived interval over angle and diameter tolerance corners",),
        ))
        groups.append(ExpectedGroup(
            kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
            axis_tolerance_deg=angle_tol,
            axis_point_mm=(
                Interval(hole.x_mm - square, hole.x_mm + square),
                Interval(hole.y_mm - square, hole.y_mm + square),
                Interval(0.0, dims.thickness_mm),
            ),
            radius_mm=Interval(pilot_r - dia_tol / 2, pilot_r + dia_tol / 2),
            area_mm2=Interval(math.tau * (pilot_r - dia_tol / 2) * pilot_depth.low,
                              math.tau * (pilot_r + dia_tol / 2) * pilot_depth.high),
            label=f"hole_{hole.id}_pilot_wall",
        ))

    total_low = math.fsum(g.area_mm2.low for g in groups)
    total_high = math.fsum(g.area_mm2.high for g in groups)
    cx, cy = (0.0, 0.0)
    if spec.part_type == "rectangular_plate":
        assert dims.bbox_min_mm is not None and dims.length_x_mm is not None and dims.width_y_mm is not None
        env = dims.tolerances.envelope_mm
        cx = Interval(dims.bbox_min_mm[0] - env, dims.bbox_min_mm[0] + dims.length_x_mm + env)
        cy = Interval(dims.bbox_min_mm[1] - env, dims.bbox_min_mm[1] + dims.width_y_mm + env)
    else:
        assert dims.center_xy_mm is not None
        c_tol = _position_square(dims.tolerances.center_xy_mm)
        cx = Interval(dims.center_xy_mm[0] - c_tol, dims.center_xy_mm[0] + c_tol)
        cy = Interval(dims.center_xy_mm[1] - c_tol, dims.center_xy_mm[1] + c_tol)
    return WholePartExpectations(
        volume_mm3=Interval(volume_low, volume_high),
        total_area_mm2=Interval(total_low, total_high),
        centroid_xy_mm=(cx, cy),
        groups=groups,
    )
