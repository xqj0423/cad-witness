"""Parametric motor mounting flange builder using build123d (demo-only dependency).

Constructs a circular flange centered at (0, 0) on the XY plane, spanning
Z = 0 to Z = thickness_mm, with arbitrary through holes along +Z.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import build123d as bd


@dataclass(frozen=True)
class HoleParam:
    """Single through-hole modeling parameter in mm."""

    hole_id: str
    x_mm: float
    y_mm: float
    diameter_mm: float


@dataclass(frozen=True)
class FlangeParams:
    """Parametric inputs for the motor mounting flange."""

    outer_diameter_mm: float
    thickness_mm: float
    holes: list[HoleParam]


def nominal_motor_flange_params(
    *,
    outer_diameter_mm: float = 100.0,
    thickness_mm: float = 15.0,
    pcd_mm: float = 80.0,
    hole_diameter_mm: float = 8.0,
    hole_count: int = 6,
    start_angle_deg: float = 0.0,
) -> FlangeParams:
    """Build baseline nominal parameters directly from engineering requirements."""
    radius = pcd_mm / 2.0
    holes: list[HoleParam] = []
    for idx in range(hole_count):
        angle_rad = math.radians(start_angle_deg + idx * (360.0 / hole_count))
        holes.append(
            HoleParam(
                hole_id=f"H{idx + 1}",
                x_mm=radius * math.cos(angle_rad),
                y_mm=radius * math.sin(angle_rad),
                diameter_mm=hole_diameter_mm,
            )
        )
    return FlangeParams(
        outer_diameter_mm=outer_diameter_mm,
        thickness_mm=thickness_mm,
        holes=holes,
    )


def inject_radial_hole_defect(
    params: FlangeParams,
    *,
    hole_id: str = "H2",
    radial_shift_mm: float = 2.0,
) -> tuple[FlangeParams, dict[str, float | str]]:
    """Return a copy of params with one hole shifted radially by radial_shift_mm."""
    updated: list[HoleParam] = []
    defect_meta: dict[str, float | str] = {}
    found = False
    for hole in params.holes:
        if hole.hole_id == hole_id:
            found = True
            r = math.hypot(hole.x_mm, hole.y_mm)
            if r == 0.0:
                raise ValueError(f"Cannot shift hole {hole_id} radially from origin")
            ux, uy = hole.x_mm / r, hole.y_mm / r
            new_x = hole.x_mm + ux * radial_shift_mm
            new_y = hole.y_mm + uy * radial_shift_mm
            updated.append(
                HoleParam(
                    hole_id=hole.hole_id,
                    x_mm=new_x,
                    y_mm=new_y,
                    diameter_mm=hole.diameter_mm,
                )
            )
            defect_meta = {
                "hole_id": hole_id,
                "angle_deg": math.degrees(math.atan2(hole.y_mm, hole.x_mm)),
                "radial_shift_mm": radial_shift_mm,
                "nominal_x_mm": hole.x_mm,
                "nominal_y_mm": hole.y_mm,
                "nominal_radius_mm": r,
                "defective_x_mm": new_x,
                "defective_y_mm": new_y,
                "defective_radius_mm": math.hypot(new_x, new_y),
            }
        else:
            updated.append(hole)
    if not found:
        raise ValueError(f"Hole {hole_id!r} not found in params")
    return (
        FlangeParams(
            outer_diameter_mm=params.outer_diameter_mm,
            thickness_mm=params.thickness_mm,
            holes=updated,
        ),
        defect_meta,
    )


def build_flange_part(params: FlangeParams) -> bd.Part:
    """Create the solid flange B-Rep part with build123d."""
    with bd.BuildPart() as bp:
        bd.Cylinder(
            radius=params.outer_diameter_mm / 2.0,
            height=params.thickness_mm,
            align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
        )
        for h in params.holes:
            with bd.Locations((h.x_mm, h.y_mm, 0.0)):
                bd.Cylinder(
                    radius=h.diameter_mm / 2.0,
                    height=params.thickness_mm,
                    align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
                    mode=bd.Mode.SUBTRACT,
                )
    return bp.part


def export_flange_step(params: FlangeParams, output_path: Path) -> Path:
    """Build the flange and write an ISO-10303-21 STEP file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    part = build_flange_part(params)
    bd.export_step(part, str(output_path))
    return output_path
