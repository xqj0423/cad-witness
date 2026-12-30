"""Real STEP recess geometry, specification errors and report evidence."""

import json
import math
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from test_phase2_engine import _hole, _spec, _step

from cad_witness.engine import verify_step
from cad_witness.report_schema import export_report_json_schema, serialize_report_json
from cad_witness.spec_schema import export_spec_json_schema
from cad_witness.workers.reuse import BatchWorkers

SPEC = Draft202012Validator(export_spec_json_schema())
REPORT = Draft202012Validator(export_report_json_schema())


def _recess(kind, opening="+Z"):
    hole = dict(_hole("H1", 20, 20), kind=kind, opening=opening)
    if kind == "counterbore":
        return dict(hole, counterbore_diameter_mm=14, counterbore_depth_mm=3)
    return dict(hole, countersink_diameter_mm=14, countersink_angle_deg=90, angle_tolerance_deg=0.1)


@pytest.fixture(scope="module")
def workers():
    with BatchWorkers() as batch:
        yield batch


@pytest.fixture(scope="module", params=["counterbore", "countersink"])
def recessed_step(tmp_path_factory, request):
    kind = request.param
    step = tmp_path_factory.mktemp(kind) / "plate.step"
    _step(step, holes=[(20, 20, 8, None, None), (20, 20, 14, 3, "+Z")], variant=kind)
    return kind, step


@pytest.mark.parametrize("error", [None, "outer", "shape", "opening", "pilot", "position"])
def test_recess_measurements(tmp_path, workers, recessed_step, error):
    kind, step = recessed_step
    spec = tmp_path / "spec.json"
    hole = _recess(kind)
    if error == "outer":
        hole[kind + "_diameter_mm"] = 13
    elif error == "shape":
        if kind == "counterbore":
            hole["counterbore_depth_mm"] = 4
        else:
            # A 0.15 degree included-angle error exceeds the 0.1 degree tolerance.
            hole["countersink_angle_deg"] = 90.15
    elif error == "opening":
        hole["opening"] = "-Z"
    elif error == "pilot":
        hole["diameter_mm"] = 8.1
    elif error == "position":
        hole["x_mm"] = 19.9
    _spec(spec, [hole])
    SPEC.validate(json.loads(spec.read_bytes()))
    report = verify_step(step, spec, batch_workers=workers, deterministic=True)
    assert report.exit_code == (1 if error else 0), report.summary_text
    result = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    REPORT.validate(result)
    pos = result["checks"]["hole_positions"]["holes"][0]
    dia = result["checks"]["hole_diameters"]["holes"][0]
    assert pos["actual_opening"] == "+Z"
    assert pos["radial_delta_mm"] == pytest.approx(0.1 if error == "position" else 0)
    assert dia["actual_mm"] == pytest.approx(8)
    assert dia["delta_mm"] == pytest.approx(-0.1 if error == "pilot" else 0)
    assert dia["actual_outer_diameter_mm"] == pytest.approx(14)
    assert dia["delta_outer_diameter_mm"] == pytest.approx(1 if error == "outer" else 0)
    assert dia["outer_diameter_tolerance_mm"] == dia["tolerance_mm"] == 0.05
    assert dia["status"] == ("fail" if error in ("outer", "pilot") else "pass")
    shape = "depth" if kind == "counterbore" else "angle"
    assert pos["issue_kind"] == (shape if error == "shape" else error if error in ("opening", "position") else None)
    if kind == "counterbore":
        assert pos["actual_depth_mm"] == pytest.approx(3)
        assert pos["delta_depth_mm"] == pytest.approx(-1 if error == "shape" else 0)
        assert pos["depth_tolerance_mm"] == 0.05
    else:
        assert pos["actual_depth_mm"] is None
        assert pos["actual_angle_deg"] == pytest.approx(90)
        assert pos["delta_angle_deg"] == pytest.approx(-0.15 if error == "shape" else 0, abs=1e-9)
        assert pos["angle_tolerance_deg"] == 0.1
    if not error:
        report.checks.hole_diameters.holes[0].delta_outer_diameter_mm = 1
        with pytest.raises(ValueError):
            serialize_report_json(report, spec_binding=report.spec_binding)


def test_bottom_opening_and_mixed_holes(tmp_path, workers, recessed_step):
    kind, _ = recessed_step
    step, spec = tmp_path / "bottom.step", tmp_path / "spec.json"
    _step(step, variant=kind, holes=[(20, 20, 8, None, None), (20, 20, 14, 3, "-Z"), (36, 20, 8, None, None)])
    _spec(spec, [_hole("H2", 36, 20), _recess(kind, "-Z")])
    data = json.loads(spec.read_bytes())
    if kind == "countersink":
        del data["holes"][1]["angle_tolerance_deg"]
        data["hole_tolerances"]["angle_deg"] = 0
    else:
        del data["hole_tolerances"]["depth_mm"]
        data["holes"][1]["depth_tolerance_mm"] = 0
    SPEC.validate(data)
    spec.write_text(json.dumps(data), encoding="utf-8")
    report = verify_step(step, spec, batch_workers=workers)
    assert report.exit_code == 0, report.summary_text
    assert report.checks.hole_positions.actual_count == 2


@pytest.mark.parametrize("structure", ["plain", "wrong_kind", "eccentric", "missing"])
def test_unmatched_recess_is_unsupported(tmp_path, workers, recessed_step, structure):
    kind, step = recessed_step
    spec = tmp_path / "spec.json"
    if structure == "wrong_kind":
        kind = "counterbore" if kind == "countersink" else "countersink"
    else:
        step = tmp_path / "other.step"
        holes = [] if structure == "missing" else [(20, 20, 8, None, None)]
        if structure == "eccentric":
            holes.append((20.5, 20, 14, 3, "+Z"))
        _step(step, variant=kind, holes=holes)
    _spec(spec, [_recess(kind)])
    report = verify_step(step, spec, batch_workers=workers)
    assert report.exit_code == 3, report.summary_text
    assert report.checks.hole_positions.reason
    assert not report.checks.hole_diameters.holes


@pytest.mark.parametrize(("kind", "change"), [
    ("counterbore", {"counterbore_diameter_mm": 8}),
    ("counterbore", {"counterbore_depth_mm": 10}),
    ("counterbore", {"counterbore_depth_mm": 0}),
    ("counterbore", {"opening": None}),
    ("counterbore", {"countersink_angle_deg": 90}),
    ("countersink", {"countersink_diameter_mm": 7}),
    ("countersink", {"countersink_diameter_mm": 28}),
    ("countersink", {"countersink_angle_deg": 0}),
    ("countersink", {"countersink_angle_deg": 180}),
    ("countersink", {"countersink_angle_deg": 20}),
    ("countersink", {"depth_mm": 3}),
    ("countersink", {"opening": "X"}),
    ("countersink", {"angle_tolerance_deg": -1}),
    ("countersink", {"angle_tolerance_deg": None}),
])
def test_invalid_recess_input(tmp_path, kind, change):
    spec = tmp_path / "spec.json"
    _spec(spec, [_recess(kind) | change])
    report = verify_step(tmp_path / "unused.step", spec)
    assert report.exit_code == 2
    assert report.errors[0].code.startswith("SPEC")
    assert all(not worker.ran for worker in report.worker_diagnostics.values())


@pytest.mark.parametrize(("outer", "verdict", "code"), [(10, "PASS", 0), (11, "FAIL", 1)])
def test_solidworks_split_counterbores(workers, outer, verdict, code):
    root = Path(__file__).parents[1] / "demo" / "counterbore"
    report = verify_step(
        root / f"plate_cb{outer}_depth5.step", root / "plate_4x_counterbore.spec.json",
        deterministic=True, batch_workers=workers,
    )
    assert (report.verdict, report.exit_code) == (verdict, code), report.summary_text
    result = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    REPORT.validate(result)
    positions = result["checks"]["hole_positions"]
    diameters = result["checks"]["hole_diameters"]
    raw = result["worker_diagnostics"]["worker_b"]["observation"]["supplement"]["raw_holes"]
    assert len(raw) == 4 and all(h["recess_face_count"] == h["face_count"] == 2 for h in raw)
    assert positions["actual_count"] == 4 and positions["status"] == "pass"
    assert len(diameters["holes"]) == 4
    for pos, dia in zip(positions["holes"], diameters["holes"], strict=True):
        assert pos["kind"] == "counterbore" and pos["actual_opening"] == "+Z"
        assert pos["actual_depth_mm"] == 5 and pos["delta_depth_mm"] == 0
        assert dia["merged_face_count"] == 2
        assert dia["actual_mm"] == pytest.approx(5.5, abs=1e-12)
        assert dia["actual_outer_diameter_mm"] == pytest.approx(outer, abs=1e-12)
        assert dia["delta_outer_diameter_mm"] == pytest.approx(outer - 10, abs=1e-12)
        assert dia["status"] == verdict.lower()


@pytest.mark.parametrize("opening", ["+Z", "-Z"])
def test_split_countersink_and_pilot(tmp_path, workers, opening):
    step, spec = tmp_path / "split.step", tmp_path / "spec.json"
    _step(step, variant="countersink", split=2, holes=[(20, 20, 8, None, None), (20, 20, 14, 3, opening)])
    _spec(spec, [_recess("countersink", opening)])
    report = verify_step(step, spec, batch_workers=workers, deterministic=True)
    result = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    counts = result["worker_diagnostics"]["worker_b"]["observation"]["inspection"]["surface_type_counts"]
    assert counts["cone"] == counts["cylinder"] == 2
    assert report.exit_code == 0, report.summary_text
    raw, = result["worker_diagnostics"]["worker_b"]["observation"]["supplement"]["raw_holes"]
    assert raw["recess_face_count"] == raw["face_count"] == 2
    REPORT.validate(result)
    pos, = result["checks"]["hole_positions"]["holes"]
    dia, = result["checks"]["hole_diameters"]["holes"]
    assert pos["actual_opening"] == opening
    assert pos["actual_angle_deg"] == pytest.approx(90)
    assert dia["actual_mm"] == pytest.approx(8)
    assert dia["actual_outer_diameter_mm"] == pytest.approx(14)


@pytest.mark.parametrize(("low", "high", "start", "end"), [
    (0.1, 5, math.pi, math.tau),  # short at the bottom
    (0, 4.9, math.pi, math.tau),  # short at the top
    (0, 5, math.pi + 0.1, math.tau),  # gap
    (0, 5, math.pi - 0.1, math.tau),  # overlap despite full union
    (0, 5, 0, math.pi),  # duplicate half, total span still 360 degrees
])
def test_incompatible_recess_wall_patches(low, high, start, end):
    from cad_witness.workers.worker_b import _complete_recess_wall

    wall = dict(z_min=0, z_max=5, sections=[(0, 5, [(0, math.pi)]), (low, high, [(start, end)])])
    assert not _complete_recess_wall(wall)


@pytest.mark.parametrize("opening", ["+Z", "-Z"])
def test_plain_split_blind_hole(tmp_path, workers, opening):
    step, spec = tmp_path / "blind.step", tmp_path / "spec.json"
    _step(step, split=2, holes=[(20, 20, 8, 3, opening)])
    _spec(spec, [_hole("H1", 20, 20, depth=3, opening=opening)])
    report = verify_step(step, spec, batch_workers=workers)
    assert report.exit_code == 0, report.summary_text
    pos, = report.checks.hole_positions.holes
    assert (pos.kind, pos.actual_opening, pos.actual_depth_mm) == ("blind", opening, 3)
    assert report.checks.hole_diameters.holes[0].merged_face_count == 2
