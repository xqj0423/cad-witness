"""Stage 2A observation-gap tests (task 4 of the closed-world stage 2 brief).

- Non-Z cylinders and cones: a shaft along X, a 30-degree tilted hole and a
  15-degree tilted conical recess, each built twice with opposite construction
  directions. The canonical signatures of the resulting faces must be identical
  between the two exports.
- A real closed solid carrying a warped BSpline top face: the freeform face
  must enter the manifest under ``other/bspline`` instead of vanishing.
- face_scan incremental cost measured directly on the flange example shape
  inside an OCP worker process, median of repeated runs (reported only).
"""

from __future__ import annotations

import json
import math
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.closed_world_fixtures import generate_step, manifest_for

PY = sys.executable


@pytest.fixture(scope="module")
def step_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("stage2_gaps")
    for name in (
        "shaft_along_x", "shaft_along_x_revdir",
        "tilted_cyl_hole", "tilted_cyl_hole_revdir",
        "tilted_cone_recess", "tilted_cone_recess_revdir",
        "bspline_solid",
    ):
        generate_step(name, directory / f"{name}.step")
    return directory


def _group(manifest, signature_substring: str):
    hits = [
        g for g in manifest.groups
        if signature_substring in json.dumps(g.signature.model_dump(mode="json"), separators=(",", ":"))
    ]
    assert hits, f"no group matching {signature_substring!r}"
    return hits[0]


class TestNonZRotations:
    def test_shaft_along_x_cylinders(self, step_dir: Path) -> None:
        """Outer cylinder r=8 and hole r=3 both have axis (+1,0,0) reduced to the
        point closest to the origin (y=z=0)."""
        manifest = manifest_for(step_dir / "shaft_along_x.step")
        outer = _group(manifest, '"radius_mm":8.0')
        assert outer.signature.kind == "cylinder"
        assert outer.signature.axis == pytest.approx((1.0, 0.0, 0.0), abs=1e-9)
        assert outer.signature.axis_point_mm == pytest.approx((0.0, 0.0, 0.0), abs=1e-6)
        hole = _group(manifest, '"radius_mm":3.0')
        assert hole.signature.kind == "cylinder"
        assert hole.signature.axis == pytest.approx((1.0, 0.0, 0.0), abs=1e-9)

    def test_shaft_export_direction_irrelevant(self, step_dir: Path) -> None:
        """Same shaft geometry, cylinder construction directions flipped to -X:
        every cylinder group signature must come out identical."""
        groups_a = {
            g.signature.radius_mm: g.signature.model_dump(mode="json")
            for g in manifest_for(step_dir / "shaft_along_x.step").groups
            if g.signature.kind == "cylinder"
        }
        groups_b = {
            g.signature.radius_mm: g.signature.model_dump(mode="json")
            for g in manifest_for(step_dir / "shaft_along_x_revdir.step").groups
            if g.signature.kind == "cylinder"
        }
        assert set(groups_a) == set(groups_b) == {3.0, 8.0}
        assert groups_a == groups_b

    def test_tilted_hole_axis(self, step_dir: Path) -> None:
        """Hole axis line passes through anchor A=(24,30,5) with direction
        d=(0.5, 0, cos30). Canonical axis keeps the +x-first sign; the axis
        point is recomputed as the closest-to-origin point of that line."""
        manifest = manifest_for(step_dir / "tilted_cyl_hole.step")
        hole = _group(manifest, '"radius_mm":5.0')
        assert hole.signature.kind == "cylinder"
        cos30 = math.sqrt(3.0) / 2.0
        axis = (0.5, 0.0, cos30)
        assert hole.signature.axis == pytest.approx(axis, abs=1e-9)
        a = (24.0, 30.0, 5.0)
        dot = sum(ci * di for ci, di in zip(a, axis))
        closest = tuple(ci - dot * di for ci, di in zip(a, axis))
        assert abs(dot) < 30.0  # sanity: the reduction actually moved the point
        assert hole.signature.axis_point_mm == pytest.approx(closest, abs=1e-6)

    def test_tilted_hole_export_direction_irrelevant(self, step_dir: Path) -> None:
        """Tool built from the opposite end along -d: the same axis line, so
        canonical signatures must agree within the merge band (values differ
        from the +d build only by OCCT construction rounding at ~1e-12)."""
        sig_a = _group(manifest_for(step_dir / "tilted_cyl_hole.step"), '"radius_mm":5.0').signature
        sig_b = _group(manifest_for(step_dir / "tilted_cyl_hole_revdir.step"), '"radius_mm":5.0').signature
        assert sig_a.axis == pytest.approx(sig_b.axis, abs=1e-9)
        assert sig_a.axis_point_mm == pytest.approx(sig_b.axis_point_mm, abs=1e-6)
        assert sig_a.radius_mm == pytest.approx(sig_b.radius_mm, abs=1e-9)

    def test_tilted_cone_signature(self, step_dir: Path) -> None:
        """Recess cone r 6->2, H=8, tilted 15 deg about Y: semi-angle
        atan(4/8)=26.565..., canonical axis +x-first, apex preserved."""
        manifest = manifest_for(step_dir / "tilted_cone_recess.step")
        cones = [g for g in manifest.groups if g.signature.kind == "cone"]
        assert cones, "tilted cone missing from manifest"
        cone = cones[0]
        semi = math.degrees(math.atan((6.0 - 2.0) / 8.0))
        assert cone.signature.semi_angle_deg == pytest.approx(semi, abs=1e-6)
        d = (math.sin(math.radians(15.0)), 0.0, math.cos(math.radians(15.0)))
        assert cone.signature.axis == pytest.approx(d, abs=1e-9)

    def test_tilted_cone_export_direction_irrelevant(self, step_dir: Path) -> None:
        sig_a = _group(manifest_for(step_dir / "tilted_cone_recess.step"), '"kind":"cone"').signature
        sig_b = _group(manifest_for(step_dir / "tilted_cone_recess_revdir.step"), '"kind":"cone"').signature
        assert sig_a.axis == pytest.approx(sig_b.axis, abs=1e-9)
        assert sig_a.semi_angle_deg == pytest.approx(sig_b.semi_angle_deg, abs=1e-9)
        assert sig_a.axis_point_mm == pytest.approx(sig_b.axis_point_mm, abs=1e-6)


class TestBsplineSolid:
    def test_real_solid_carries_bspline_face(self, step_dir: Path) -> None:
        """Sewn closed solid: bottom plane + 4 planar sides + warped BSpline top.
        The BSpline face enters the manifest as other/bspline, never merged,
        with its true area reported."""
        manifest = manifest_for(step_dir / "bspline_solid.step")
        bspline = [g for g in manifest.groups if g.signature.subtype == "bspline"]
        assert len(bspline) == 1
        group = bspline[0]
        assert group.signature.kind == "other"
        assert not group.mergeable
        assert group.face_count == 1
        # Bilinear sheet 30x30, corner heights 8/8.5/10/8.5: area between the
        # flat 900 and the two-triangle bound sqrt(30^2+2^2)+sqrt(30^2+0.5^2)
        # per direction pair -> 30*2*30.14... ~ 902.1.
        assert 900.0 < group.total_area_mm2 < 902.2
        planes = [g for g in manifest.groups if g.signature.kind == "plane"]
        assert len(planes) == 5  # bottom + four sides
        assert sum(g.face_count for g in manifest.groups) == manifest.face_count


class TestFaceScanTiming:
    def test_face_scan_cost_reported(self) -> None:
        """Median cost of scan_faces + build_manifest on the flange example
        shape, measured inside an OCP worker subprocess. Reported only."""
        example = Path(__file__).resolve().parents[1] / "examples" / "flange_100x15_6h"
        step = example / "flange_100x15_6h.step"
        assert step.exists()
        timing = _measure_scan_ms(step)
        # Generous guard only: the point of the test is the reported number.
        assert timing < 500.0, f"face scan unexpectedly expensive: {timing:.1f} ms"

    def test_verify_wall_time_reported(self) -> None:
        """Median full-verify wall time of the flange example for context;
        the incremental scan cost above is the deliverable number."""
        example = Path(__file__).resolve().parents[1] / "examples" / "flange_100x15_6h"
        step = example / "flange_100x15_6h.step"
        spec = example / "flange_100x15_6h.spec.json"
        assert spec.exists()

        from cad_witness.engine import load_spec_binding, verify_step

        binding = load_spec_binding(spec)
        timings = []
        for _ in range(5):
            start = time.perf_counter()
            report = verify_step(step, spec, deterministic=True, spec_binding=binding)
            timings.append(time.perf_counter() - start)
            assert report.verdict in {"PASS", "FAIL", "UNSUPPORTED"}
        print(
            f"\nflange full verify wall time: median {statistics.median(timings):.3f} s "
            f"(runs: {[f'{t:.3f}' for t in timings]})"
        )


def _measure_scan_ms(step: Path) -> float:
    """Time scan_faces+build_manifest on the flange shape in one worker process."""
    code = (
        "import sys, time, json, statistics\n"
        "from pathlib import Path\n"
        "from cad_witness.workers.face_scan import scan_faces, _strict_shape\n"
        "from cad_witness.surface_signature import build_manifest\n"
        "shape = _strict_shape(Path(sys.argv[1]))\n"
        "scan_faces(shape)  # warm-up\n"
        "times = []\n"
        "for _ in range(5):\n"
        "    t0 = time.perf_counter()\n"
        "    manifest = build_manifest(scan_faces(shape), observed_step_sha256='0'*64)\n"
        "    times.append((time.perf_counter() - t0) * 1000.0)\n"
        "print(json.dumps({'median_ms': statistics.median(times), 'all_ms': times,\n"
        "                  'face_count': manifest.face_count}))\n"
    )
    result = subprocess.run(
        [PY, "-c", code, str(step)], capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-800:]
    data = json.loads(result.stdout.strip().splitlines()[-1])
    print(
        f"\nface_scan+build_manifest on flange: median {data['median_ms']:.1f} ms for "
        f"{data['face_count']} faces (runs: {[f'{t:.1f}' for t in data['all_ms']]})"
    )
    return float(data["median_ms"])
