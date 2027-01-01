"""External-outline regression: local hole facts must not authorize an unknown whole part."""

import copy
import json

import pytest
from build123d import Align, Circle, Cylinder, Pos, Rectangle, RectangleRounded, SlotOverall, export_step, extrude

from cad_witness.engine import load_spec_binding, verify_step
from cad_witness.report_schema import VerificationReport, serialize_report_json, validate_report_strict

CENTERS = ((-45, -25), (45, -25), (-45, 25), (45, 25))


def _fixture(tmp_path, variant, *, shifted=False, actual_count=4, expected_count=4):
    spec = {
        "schema_version": "0.1", "part_id": "local-bore-check", "units": "mm",
        "coordinate_system": dict(handedness="right_handed", datum_name="min corner", origin_mm=[-60, -40, 0],
                                  x_axis=[1, 0, 0], y_axis=[0, 1, 0], z_axis=[0, 0, 1]),
        "part_type": "rectangular_plate",
        "dimensions": dict(length_x_mm=120, width_y_mm=80, thickness_mm=8, bbox_min_mm=[-60, -40, 0],
                           tolerances=dict(envelope_mm=0.001, thickness_mm=0.001)),
        "hole_tolerances": dict(position_mm=0.001, diameter_mm=0.001),
        "holes": [dict(id=f"mount-{chr(97 + i)}", x_mm=x, y_mm=y, axis="+Z", diameter_mm=10, kind="through")
                  for i, (x, y) in enumerate(CENTERS[:expected_count])],
    }
    outline = RectangleRounded(120, 80, 6) if variant.startswith("r6") else Rectangle(120, 80)
    if variant == "notched":
        outline -= Pos(0, -39) * Rectangle(10, 8)
    if variant == "chamfered":
        outline -= Pos(-60, -40) * Rectangle(8, 8, rotation=45)
    for i, (x, y) in enumerate(CENTERS[:actual_count]):
        if variant == "r6_intersection" and i == 0:
            x, y = -57, -37
        outline -= Pos(x + (2 if shifted and i == 0 else 0), y) * Circle(5)
    if actual_count > 4:
        outline -= Circle(5)
    if variant == "r6_slot":
        outline -= SlotOverall(20, 6)
    part = extrude(outline, amount=8)
    if variant == "r6_boss":
        part += Pos(0, 0, 8) * Cylinder(8, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
    if variant == "extra_convex":
        part += Pos(0, 38, 0) * Cylinder(5, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
    assert part.is_valid
    path, spec_path = tmp_path / "sample.step", tmp_path / "spec.json"
    export_step(part, path)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return path, spec_path


def _run(path, spec_path):
    report = verify_step(path, spec_path, deterministic=True)
    return json.loads(serialize_report_json(report, spec_binding=load_spec_binding(spec_path)))


@pytest.mark.parametrize(("variant", "shifted", "code", "dims", "positions"), [
    ("sharp", False, 0, "pass", "pass"),
    ("sharp", True, 1, "pass", "fail"),
    ("r6", False, 3, "unsupported", "pass"),
    ("r6", True, 1, "unsupported", "fail"),
    ("notched", False, 3, "unsupported", "pass"),
    ("chamfered", False, 3, "unsupported", "pass"),
])
def test_only_local_holes_can_pass_unknown_outline(tmp_path, variant, shifted, code, dims, positions):
    report = _run(*_fixture(tmp_path, variant, shifted=shifted))
    assert report["exit_code"] == code
    checks = report["checks"]
    assert checks["dimensions"]["status"] == dims
    assert checks["hole_positions"]["status"] == positions
    assert checks["hole_diameters"]["status"] == "pass"
    if shifted:
        hole = next(h for h in checks["hole_positions"]["holes"] if h["hole_id"] == "mount-a")
        assert hole["status"] == "fail" and hole["delta_x_mm"] == pytest.approx(2)
        assert hole["delta_y_mm"] == pytest.approx(0)


@pytest.mark.parametrize(("actual", "expected", "code"), [(0, 0, 3), (0, 4, 1), (3, 4, 1), (5, 4, 1)])
def test_rounded_plate_hole_inventory(tmp_path, actual, expected, code):
    report = _run(*_fixture(tmp_path, "r6", actual_count=actual, expected_count=expected))
    assert report["exit_code"] == code
    assert report["checks"]["dimensions"]["status"] == "unsupported"
    pos = report["checks"]["hole_positions"]
    assert pos["actual_count"] == actual and pos["expected_count"] == expected
    assert pos["status"] == ("pass" if actual == expected else "fail")


@pytest.mark.parametrize("variant", ["r6_intersection", "r6_slot", "r6_boss", "extra_convex"])
def test_unresolved_geometry_never_approves_whole_part(tmp_path, variant):
    report = _run(*_fixture(tmp_path, variant))
    assert report["exit_code"] == 3
    assert report["verdict"] == "UNSUPPORTED"
    assert report["checks"]["dimensions"]["status"] == "unsupported"
    assert report["checks"]["hole_positions"]["status"] == "unsupported"
    assert report["checks"]["hole_diameters"]["status"] == "unsupported"


def test_round_plate_report_revalidation_refuses_ineligible_evidence(tmp_path):
    step, spec = _fixture(tmp_path, "r6")
    report = _run(step, spec)
    binding = load_spec_binding(spec)
    assert report["checks"]["hole_positions"]["status"] == "pass"
    for tamper in ("concave", "wrong_outer_center", "delete_census", "erase_outer", "wrong_sha", "timeout",
                   "partial_hole", "duplicate_index", "conflicting_source"):
        data = copy.deepcopy(report)
        diagnostics = data["worker_diagnostics"]
        a, b = diagnostics["worker_a"]["observation"], diagnostics["worker_b"]["observation"]
        if tamper == "concave":
            b["inspection"]["fillet_arcs"][0]["concavity"] = "concave_internal"
        elif tamper == "wrong_outer_center":
            b["supplement"]["outer_cylinders"][0]["center_xy_mm"] = [0, 0]
        elif tamper == "delete_census":
            b["inspection"].pop("surface_type_counts")
        elif tamper == "erase_outer":
            b["supplement"]["outer_cylinders"] = []
            b["inspection"]["fillet_arcs"] = []
        elif tamper == "wrong_sha":
            diagnostics["worker_a"]["observed_step_sha256"] = "f" * 64
        elif tamper == "timeout":
            diagnostics["worker_b"]["timed_out"] = True
        elif tamper == "partial_hole":
            b["supplement"]["raw_holes"][0].update(angular_coverage_deg=180, is_full_360=False,
                                                   continuous_axial_wall=False)
        elif tamper == "duplicate_index":
            holes = data["checks"]["hole_positions"]["holes"]
            holes[1]["worker_a_hole_index"] = holes[0]["worker_a_hole_index"]
        elif tamper == "conflicting_source":
            a["holes"][0]["x"] += 2
        with pytest.raises(ValueError):
            validate_report_strict(VerificationReport.model_validate(data), spec_binding=binding)
