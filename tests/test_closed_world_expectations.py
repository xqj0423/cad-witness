"""Expectation derivation and matching prototype tests (stage 2A).

Hand-computed interval endpoints verify the conservative interval
arithmetic on three spec families: the flange example, a four-hole
rectangular plate, and a countersink plate. Matching tests use synthetic
observed manifests — no OCCT involvement in this module.
"""

from __future__ import annotations

import json
import math

import pytest

from cad_witness.spec_schema import SpecificationV01, parse_spec_bytes
from cad_witness.surface_expectations import DerivationUnsupported, derive_expected_surfaces
from cad_witness.surface_match import (
    TINY_FACE_COUNT_LIMIT,
    UNACCOUNTED_AREA_ABS_MM2,
    match_surfaces,
)
from cad_witness.surface_signature import (
    FaceObservation,
    SurfaceGroup,
    SurfaceManifest,
    SurfaceSignature,
)

ENV, THICK_TOL, DIA_TOL, POS_TOL = 0.05, 0.05, 0.05, 0.05


def _coord_system(origin: list[float], datum: str = "plate_min_corner_bottom_z") -> dict:
    return {
        "handedness": "right_handed",
        "datum_name": datum,
        "origin_mm": origin,
        "x_axis": [1.0, 0.0, 0.0],
        "y_axis": [0.0, 1.0, 0.0],
        "z_axis": [0.0, 0.0, 1.0],
    }


def _plate_spec(holes: list[dict] | None = None) -> SpecificationV01:
    payload = {
        "schema_version": "0.1",
        "part_id": "DERIVE-PLATE",
        "units": "mm",
        "coordinate_system": _coord_system([0.0, 0.0, 0.0]),
        "part_type": "rectangular_plate",
        "dimensions": {
            "length_x_mm": 80.0,
            "width_y_mm": 60.0,
            "thickness_mm": 12.0,
            "bbox_min_mm": [0.0, 0.0, 0.0],
            "tolerances": {"envelope_mm": ENV, "thickness_mm": THICK_TOL},
        },
        "hole_tolerances": {"position_mm": POS_TOL, "diameter_mm": DIA_TOL},
        "holes": holes if holes is not None else [],
    }
    return parse_spec_bytes(json.dumps(payload).encode())


def _flange_spec() -> SpecificationV01:
    holes = []
    for i in range(6):
        angle = math.tau * i / 6
        holes.append({
            "id": f"H{i + 1}", "x_mm": 37.5 * math.cos(angle), "y_mm": 37.5 * math.sin(angle),
            "axis": "+Z", "diameter_mm": 9.0, "kind": "through",
        })
    payload = {
        "schema_version": "0.1",
        "part_id": "DERIVE-FLANGE",
        "units": "mm",
        "coordinate_system": _coord_system([0.0, 0.0, 0.0], "flange_center_bottom_z"),
        "part_type": "circular_flange",
        "dimensions": {
            "outer_diameter_mm": 100.0,
            "thickness_mm": 15.0,
            "center_xy_mm": [0.0, 0.0],
            "z_min_mm": 0.0,
            "tolerances": {"outer_diameter_mm": ENV, "thickness_mm": THICK_TOL, "center_xy_mm": POS_TOL},
        },
        "hole_tolerances": {"position_mm": POS_TOL, "diameter_mm": DIA_TOL},
        "holes": holes,
    }
    return parse_spec_bytes(json.dumps(payload).encode())


def _countersink_spec() -> SpecificationV01:
    payload = {
        "schema_version": "0.1",
        "part_id": "DERIVE-CS",
        "units": "mm",
        "coordinate_system": _coord_system([0.0, 0.0, 0.0]),
        "part_type": "rectangular_plate",
        "dimensions": {
            "length_x_mm": 40.0,
            "width_y_mm": 40.0,
            "thickness_mm": 12.0,
            "bbox_min_mm": [0.0, 0.0, 0.0],
            "tolerances": {"envelope_mm": ENV, "thickness_mm": THICK_TOL},
        },
        "hole_tolerances": {"position_mm": POS_TOL, "diameter_mm": DIA_TOL, "angle_deg": 0.1},
        "holes": [{
            "id": "H1", "x_mm": 20.0, "y_mm": 20.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "countersink",
            "countersink_diameter_mm": 14.0, "countersink_angle_deg": 90.0, "opening": "+Z",
        }],
    }
    return parse_spec_bytes(json.dumps(payload).encode())


# ---------- Task 2: hand-computed interval endpoints ----------

def _hole_h1() -> dict:
    return {"id": "H1", "x_mm": 20.0, "y_mm": 20.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"}


class TestFlangeDerivation:
    def test_cap_area_interval(self) -> None:
        exp = derive_expected_surfaces(_flange_spec())
        cap = next(g for g in exp.groups if g.label == "bottom_cap")
        # pi*((50 - 0.025)^2 - 6*(4.5 + 0.025)^2) .. pi*((50 + 0.025)^2 - 6*4.5^2)
        low = math.pi * (50.0 - ENV / 2) ** 2 - 6 * math.pi * (4.5 + DIA_TOL / 2) ** 2
        high = math.pi * (50.0 + ENV / 2) ** 2 - 6 * math.pi * 4.5 ** 2
        assert cap.area_mm2.low == pytest.approx(low, abs=1e-9)
        assert cap.area_mm2.high == pytest.approx(high, abs=1e-9)

    def test_per_hole_wall_interval(self) -> None:
        exp = derive_expected_surfaces(_flange_spec())
        wall = next(g for g in exp.groups if g.label == "hole_H1")
        # tau*(4.5 - 0.025)*(15 - 0.05) .. tau*(4.5 + 0.025)*(15 + 0.05)
        low = math.tau * (4.5 - DIA_TOL / 2) * (15.0 - THICK_TOL)
        high = math.tau * (4.5 + DIA_TOL / 2) * (15.0 + THICK_TOL)
        assert wall.area_mm2.low == pytest.approx(low, abs=1e-9)
        assert wall.area_mm2.high == pytest.approx(high, abs=1e-9)

    def test_volume_interval(self) -> None:
        exp = derive_expected_surfaces(_flange_spec())
        low = (math.pi * (50.0 - ENV / 2) ** 2 * (15.0 - THICK_TOL)
               - 6 * math.pi * (4.5 + DIA_TOL / 2) ** 2 * (15.0 + THICK_TOL))
        high = math.pi * (50.0 + ENV / 2) ** 2 * (15.0 + THICK_TOL) - 6 * math.pi * 4.5 ** 2 * (15.0 - THICK_TOL)
        assert exp.volume_mm3.low == pytest.approx(low, abs=1e-6)
        assert exp.volume_mm3.high == pytest.approx(high, abs=1e-6)

    def test_outer_cylinder_area_interval(self) -> None:
        exp = derive_expected_surfaces(_flange_spec())
        outer = next(g for g in exp.groups if g.label == "outer_cylinder")
        assert outer.area_mm2.low == pytest.approx(math.tau * (50.0 - ENV / 2) * (15.0 - THICK_TOL), abs=1e-9)
        assert outer.area_mm2.high == pytest.approx(math.tau * (50.0 + ENV / 2) * (15.0 + THICK_TOL), abs=1e-9)


class TestPlateDerivation:
    def test_cap_group_interval_four_holes(self) -> None:
        holes = [
            {"id": f"H{i + 1}", "x_mm": x, "y_mm": y, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"}
            for i, (x, y) in enumerate(((16.0, 15.0), (64.0, 15.0), (16.0, 45.0), (64.0, 45.0)))
        ]
        exp = derive_expected_surfaces(_plate_spec(holes))
        cap = next(g for g in exp.groups if g.label == "bottom_cap")
        # (80 - 0.1)*(60 - 0.1) - 4*pi*(4 + 0.025)^2 .. 80*60 - 4*pi*16
        low = (80.0 - 2 * ENV) * (60.0 - 2 * ENV) - 4 * math.pi * (4.0 + DIA_TOL / 2) ** 2
        high = 80.0 * 60.0 - 4 * math.pi * 16.0
        assert cap.area_mm2.low == pytest.approx(low, abs=1e-9)
        assert cap.area_mm2.high == pytest.approx(high, abs=1e-9)

    def test_side_planes_area_and_offset_windows(self) -> None:
        exp = derive_expected_surfaces(_plate_spec())
        x_side = next(g for g in exp.groups if g.label == "side_x_min")
        y_side = next(g for g in exp.groups if g.label == "side_y_min")
        # x-normal side spans width*thickness = 720 nominal; y-normal spans length*thickness = 960.
        assert x_side.area_mm2.low == pytest.approx((60.0 - 2 * ENV) * (12.0 - THICK_TOL), abs=1e-9)
        assert x_side.area_mm2.high == pytest.approx((60.0 + 2 * ENV) * (12.0 + THICK_TOL), abs=1e-9)
        assert y_side.area_mm2.high == pytest.approx((80.0 + 2 * ENV) * (12.0 + THICK_TOL), abs=1e-9)
        # Offset windows span the envelope tolerance, not only the outward edge.
        assert x_side.offset_mm.low == pytest.approx(-ENV)
        assert x_side.offset_mm.high == pytest.approx(ENV)
        far = next(g for g in exp.groups if g.label == "side_x_max")
        assert far.offset_mm.low == pytest.approx(80.0 - ENV)
        assert far.offset_mm.high == pytest.approx(80.0 + ENV)

    def test_volume_interval(self) -> None:
        holes = [
            {"id": f"H{i + 1}", "x_mm": x, "y_mm": y, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"}
            for i, (x, y) in enumerate(((16.0, 15.0), (64.0, 15.0), (16.0, 45.0), (64.0, 45.0)))
        ]
        exp = derive_expected_surfaces(_plate_spec(holes))
        low = ((80.0 - 2 * ENV) * (60.0 - 2 * ENV) * (12.0 - THICK_TOL)
               - 4 * math.pi * (4.0 + DIA_TOL / 2) ** 2 * (12.0 + THICK_TOL))
        high = (80.0 + 2 * ENV) * (60.0 + 2 * ENV) * (12.0 + THICK_TOL) - 4 * math.pi * 16.0 * (12.0 - THICK_TOL)
        assert exp.volume_mm3.low == pytest.approx(low, abs=1e-6)
        assert exp.volume_mm3.high == pytest.approx(high, abs=1e-6)


class TestCountersinkDerivation:
    def test_cone_group_interval(self) -> None:
        exp = derive_expected_surfaces(_countersink_spec())
        cone = next(g for g in exp.groups if g.label == "hole_H1_cone")
        # Derived cone depth interval over the angle/diameter tolerance corners:
        # nominal depth = 3 mm for a 90-degree countersink from d8 to D14.
        depth_low = (7.0 - DIA_TOL / 2 - (4.0 + DIA_TOL / 2)) / math.tan(math.radians((90.0 + 0.1) / 2))
        depth_high = (7.0 - 4.0) / math.tan(math.radians((90.0 - 0.1) / 2))
        assert cone.semi_angle_deg.low == pytest.approx(45.0 - 0.05)
        assert cone.semi_angle_deg.high == pytest.approx(45.0 + 0.05)
        slant_low = depth_low / math.sin(math.radians((90.0 + 0.1) / 2))
        slant_high = depth_high / math.sin(math.radians((90.0 - 0.1) / 2))
        assert cone.area_mm2.low == pytest.approx(
            math.pi * (4.0 - DIA_TOL / 2 + 7.0 - DIA_TOL / 2) * slant_low, abs=1e-9,
        )
        assert cone.area_mm2.high == pytest.approx(
            math.pi * (4.0 + DIA_TOL / 2 + 7.0 + DIA_TOL / 2) * slant_high, abs=1e-9,
        )
        # Nominal midpoints: depth ~ 3, frustum area ~ 146.6 (hand value).
        assert cone.area_mm2.low < 146.62 < cone.area_mm2.high

    def test_pilot_wall_excludes_cone_depth(self) -> None:
        exp = derive_expected_surfaces(_countersink_spec())
        pilot = next(g for g in exp.groups if g.label == "hole_H1_pilot_wall")
        # Pilot depth = thickness - cone depth; the high endpoint uses the
        # shortest cone depth and the widest radius/thickness.
        depth_low = (7.0 - DIA_TOL / 2 - (4.0 + DIA_TOL / 2)) / math.tan(math.radians((90.0 + 0.1) / 2))
        high = math.tau * (4.0 + DIA_TOL / 2) * (12.0 + THICK_TOL - depth_low)
        assert pilot.area_mm2.high == pytest.approx(high, abs=1e-9)
        assert pilot.area_mm2.low > 0.0


class TestUnsupportedDerivation:
    def test_flange_hole_at_rim_is_unsupported(self) -> None:
        payload = {
            "schema_version": "0.1",
            "part_id": "DERIVE-BAD",
            "units": "mm",
            "coordinate_system": _coord_system([0.0, 0.0, 0.0], "flange_center_bottom_z"),
            "part_type": "circular_flange",
            "dimensions": {
                "outer_diameter_mm": 100.0, "thickness_mm": 15.0, "center_xy_mm": [0.0, 0.0], "z_min_mm": 0.0,
                "tolerances": {"outer_diameter_mm": ENV, "thickness_mm": THICK_TOL, "center_xy_mm": POS_TOL},
            },
            "hole_tolerances": {"position_mm": POS_TOL, "diameter_mm": DIA_TOL},
            "holes": [{"id": "H1", "x_mm": 45.6, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"}],
        }
        spec = parse_spec_bytes(json.dumps(payload).encode())
        with pytest.raises(DerivationUnsupported, match="reaches or exits the outer cylinder"):
            derive_expected_surfaces(spec)


# ---------- Task 3: matching prototype on synthetic manifests ----------


def _sig_plane(normal: tuple[float, float, float], offset: float) -> SurfaceSignature:
    return SurfaceSignature(kind="plane", subtype="plane", normal=normal, offset_mm=offset)


def _sig_cylinder(axis_point: tuple[float, float, float], radius: float) -> SurfaceSignature:
    return SurfaceSignature(kind="cylinder", subtype="cylinder", axis=(0.0, 0.0, 1.0),
                            axis_point_mm=axis_point, radius_mm=radius)


def _obs_group(index: int, signature: SurfaceSignature, area: float, *, tiny: bool = False) -> SurfaceGroup:
    return SurfaceGroup(
        group_index=index, signature=signature, face_indices=[index], face_count=1,
        total_area_mm2=area, area_weighted_centroid_mm=(0.0, 0.0, 0.0),
        bbox_min_mm=(0.0, 0.0, 0.0), bbox_max_mm=(1.0, 1.0, 1.0),
        has_tiny_faces=tiny, ambiguous=False, mergeable=True,
    )


def _manifest(groups: list[SurfaceGroup], faces: list[FaceObservation] | None = None) -> SurfaceManifest:
    total = math.fsum(g.total_area_mm2 for g in groups)
    if faces is None:
        faces = [
            FaceObservation(index=i, signature=g.signature, area_mm2=g.total_area_mm2,
                            centroid_mm=(0.0, 0.0, 0.0), bbox_min_mm=(0.0, 0.0, 0.0),
                            bbox_max_mm=(1.0, 1.0, 1.0), tiny=False, group_index=g.group_index)
            for i, g in enumerate(groups)
        ]
    return SurfaceManifest(
        observed_step_sha256="a" * 64, face_count=len(faces), group_count=len(groups),
        total_area_mm2=total, tiny_face_count=sum(1 for f in faces if f.tiny),
        tiny_face_total_area_mm2=math.fsum(f.area_mm2 for f in faces if f.tiny),
        ambiguous_face_count=0, tolerances={}, groups=groups, faces=faces,
    )


class TestMatching:
    def test_hole_shifted_0_04mm_within_tolerance_matches(self) -> None:
        """A hole whose axis point is 0.04 mm off nominal stays inside the
        radial 0.05 tolerance: the conservative sqrt(2) window still matches."""
        spec = _plate_spec([_hole_h1()])
        exp = derive_expected_surfaces(spec)
        # Observed: nominal surfaces plus a hole axis shifted by 0.04 in +X.
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 80.0 * 60.0 - math.pi * 16.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 80.0 * 60.0 - math.pi * 16.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 60.0 * 12.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 60.0 * 12.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 80.0 * 12.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 80.0 * 12.0),
            _obs_group(6, _sig_cylinder((20.0 + 0.04, 20.0, 0.0), 4.0), math.tau * 4.0 * 12.0),
        ]
        result = match_surfaces(_manifest(groups), exp)
        assert not result.ambiguous
        assert result.missing_expected == []
        assert result.unaccounted_area_mm2 == pytest.approx(0.0, abs=1e-6)
        assert any(p.expected_label == "hole_H1" for p in result.matched)

    def test_pocket_adds_three_unexpected_groups_fully_unaccounted(self) -> None:
        spec = _plate_spec()
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0 - 900.0),  # pocket opening shrinks the top
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
            # Pocket: floor plane + two wall planes (the other two walls abut the sides here).
            _obs_group(6, _sig_plane((0.0, 0.0, 1.0), 10.0), 900.0),
            _obs_group(7, _sig_plane((0.0, 1.0, 0.0), 15.0), 30.0 * 2.0),
            _obs_group(8, _sig_plane((1.0, 0.0, 0.0), 25.0), 30.0 * 2.0),
        ]
        result = match_surfaces(_manifest(groups), exp)
        assert not result.ambiguous
        # The pocket floor at z=10 falls outside both cap windows; the two pocket walls
        # sit at offsets with no expected group. All three are fully unaccounted.
        unaccounted = sum(g.total_area_mm2 for g in result.unaccounted_observations)
        assert unaccounted == pytest.approx(900.0 + 60.0 + 60.0, rel=1e-9)
        # The top cap lost 900 mm^2 to the pocket: matched by signature but its area
        # falls below the expected interval. The deficit is retained as evidence only
        # and never enters the unaccounted-area decision.
        top_pair = next(p for p in result.matched if p.expected_label == "top_cap")
        assert top_pair.area_out_of_band
        deficit = exp.groups[[g.label for g in exp.groups].index("top_cap")].area_mm2.low - 3900.0
        assert deficit == pytest.approx((80.0 - 2 * ENV) * (60.0 - 2 * ENV) - 3900.0, rel=1e-9)
        assert deficit > 0
        assert top_pair.deficit_area == pytest.approx(deficit, rel=1e-9)
        assert result.deficit_area_mm2 == pytest.approx(deficit, rel=1e-9)
        assert result.unaccounted_area_mm2 == pytest.approx(900.0 + 60.0 + 60.0, rel=1e-9)

    def test_coplanar_boss_caught_by_area_excess(self) -> None:
        """A boss whose top is coplanar with the plate top merges into the
        top-cap group: the merged area exceeds the expected interval."""
        spec = _plate_spec()
        exp = derive_expected_surfaces(spec)
        boss_top = 400.0
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0 + boss_top),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
        ]
        result = match_surfaces(_manifest(groups), exp)
        top_pair = next(p for p in result.matched if p.expected_label == "top_cap")
        assert top_pair.area_out_of_band
        # Excess = observed - interval high.
        top_expected = exp.groups[[g.label for g in exp.groups].index("top_cap")]
        assert top_pair.excess_area == pytest.approx(4800.0 + boss_top - top_expected.area_mm2.high, rel=1e-9)
        assert result.unaccounted_area_mm2 >= top_pair.excess_area

    def test_tiny_face_aggregate_over_limit_is_flagged(self) -> None:
        spec = _plate_spec()
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
        ]
        tiny_faces = [
            FaceObservation(index=100 + i, signature=_sig_plane((0.0, 0.0, 1.0), 11.0), area_mm2=0.05,
                            centroid_mm=(0.0, 0.0, 0.0), bbox_min_mm=(0.0, 0.0, 0.0),
                            bbox_max_mm=(1.0, 1.0, 1.0), tiny=True)
            for i in range(TINY_FACE_COUNT_LIMIT + 2)
        ]
        manifest = _manifest(groups)
        manifest.faces.extend(tiny_faces)
        manifest.face_count += len(tiny_faces)
        manifest.tiny_face_count = len(tiny_faces)
        manifest.tiny_face_total_area_mm2 = math.fsum(f.area_mm2 for f in tiny_faces)
        result = match_surfaces(manifest, exp)
        assert result.tiny_flagged
        assert "tiny" in result.tiny_summary
        assert result.unaccounted_area_mm2 == pytest.approx(len(tiny_faces) * 0.05, rel=1e-9)

    def test_tiny_faces_under_limit_are_ignored(self) -> None:
        spec = _plate_spec()
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
        ]
        tiny_faces = [
            FaceObservation(index=100 + i, signature=_sig_plane((0.0, 0.0, 1.0), 11.0), area_mm2=0.002,
                            centroid_mm=(0.0, 0.0, 0.0), bbox_min_mm=(0.0, 0.0, 0.0),
                            bbox_max_mm=(1.0, 1.0, 1.0), tiny=True)
            for i in range(3)
        ]
        manifest = _manifest(groups)
        manifest.faces.extend(tiny_faces)
        manifest.face_count += len(tiny_faces)
        manifest.tiny_face_count = len(tiny_faces)
        manifest.tiny_face_total_area_mm2 = math.fsum(f.area_mm2 for f in tiny_faces)
        result = match_surfaces(manifest, exp)
        assert not result.tiny_flagged

    def test_one_observation_in_two_windows_is_ambiguous(self) -> None:
        """Two overlapping expected windows and one observation hitting both:
        ambiguous, nothing assigned."""
        spec = _plate_spec([
            {"id": "H1", "x_mm": 30.0, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"},
            {"id": "H2", "x_mm": 30.02, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"},
        ])
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
            # Single hole wall at ~30.01: inside both H1's and H2's position windows.
            _obs_group(6, _sig_cylinder((30.01, 30.0, 0.0), 4.0), math.tau * 4.0 * 12.0),
        ]
        result = match_surfaces(_manifest(groups), exp)
        assert result.ambiguous, "one observation satisfying two windows must be ambiguous"
        assert any("satisfies the parameter windows" in reason for reason in result.ambiguous)
        assert not any(p.expected_label.startswith("hole_") for p in result.matched)

    def test_two_observations_contend_for_one_window_is_ambiguous(self) -> None:
        spec = _plate_spec([_hole_h1()])
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
            _obs_group(6, _sig_cylinder((20.01, 20.0, 0.0), 4.0), math.tau * 4.0 * 12.0),
            _obs_group(7, _sig_cylinder((19.99, 20.0, 0.0), 4.0), math.tau * 4.0 * 12.0),
        ]
        result = match_surfaces(_manifest(groups), exp)
        assert any("contended" in reason for reason in result.ambiguous)
        assert not any(p.expected_label == "hole_H1" for p in result.matched)

    def test_unaccounted_gate_uses_abs_vs_rel_max(self) -> None:
        spec = _plate_spec()
        exp = derive_expected_surfaces(spec)
        groups = [
            _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
            _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
            _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
            _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
            _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
            _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
            # A single unexpected plane with 0.5 mm^2: exactly at the absolute floor.
            _obs_group(6, _sig_plane((0.0, 1.0, 0.0), 30.0), 0.5),
        ]
        result = match_surfaces(_manifest(groups), exp)
        assert result.unaccounted_area_mm2 == pytest.approx(0.5, abs=1e-9)
        # rel * total_area (1e-4 * 12960.5) dominates the 0.5 mm^2 absolute floor here.
        assert result.gate_mm2 == pytest.approx(1e-4 * (4800.0 + 4800.0 + 2 * 720.0 + 2 * 960.0 + 0.5), rel=1e-9)
        assert result.gate_mm2 > UNACCOUNTED_AREA_ABS_MM2
