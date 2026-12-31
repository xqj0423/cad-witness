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


@pytest.mark.parametrize("structure", ["plain", "wrong_kind", "eccentric"])
def test_unmatched_recess_is_unsupported(tmp_path, workers, recessed_step, structure):
    kind, step = recessed_step
    spec = tmp_path / "spec.json"
    if structure == "wrong_kind":
        kind = "counterbore" if kind == "countersink" else "countersink"
    else:
        step = tmp_path / "other.step"
        holes = [(20, 20, 8, None, None)]
        if structure == "eccentric":
            holes.append((20.5, 20, 14, 3, "+Z"))
        _step(step, variant=kind, holes=holes)
    _spec(spec, [_recess(kind)])
    report = verify_step(step, spec, batch_workers=workers)
    assert report.exit_code == 3, report.summary_text
    assert report.checks.hole_positions.reason
    assert not report.checks.hole_diameters.holes


def test_far_translated_counterbore_uses_step_coordinates(tmp_path, workers):
    step, spec = tmp_path / "translated.step", tmp_path / "spec.json"
    dx, dy, dz = 1_000_000, -2_000_000, 3_000_000
    _step(step, translation=(dx, dy, dz), holes=[(20, 20, 8, None, None), (20, 20, 14, 3, "+Z")])
    _spec(spec, [_recess("counterbore")])

    wrong_datum = verify_step(step, spec, batch_workers=workers, deterministic=True)
    assert wrong_datum.exit_code == 1, wrong_datum.summary_text

    shifted = json.loads(spec.read_bytes())
    shifted["coordinate_system"]["origin_mm"] = [dx, dy, dz]
    shifted["dimensions"]["bbox_min_mm"] = [dx, dy, dz]
    shifted["holes"][0].update(x_mm=dx + 20, y_mm=dy + 20)
    spec.write_text(json.dumps(shifted), encoding="utf-8")
    report = verify_step(step, spec, batch_workers=workers, deterministic=True)
    assert report.exit_code == 0, report.summary_text
    result = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    observation = result["worker_diagnostics"]["worker_a"]["observation"]
    assert observation["outline"]["planes_z"] == [dz, dz + 10]
    assert observation["holes"][0]["stages"][0]["z_max"] == dz + 10
    assert observation["holes"][0]["evidence"]["end_z"] == dz
    assert result["checks"]["hole_positions"]["holes"][0]["actual_xy_mm"] == [dx + 20, dy + 20]


@pytest.mark.parametrize("count_error", ["all_missing", "recess_missing", "recess_extra"])
def test_recess_count_defects_fail(tmp_path, workers, recessed_step, count_error):
    kind, recess_step = recessed_step
    step, spec = tmp_path / "count.step", tmp_path / "spec.json"
    recess = _recess(kind)
    ordinary = _hole("H2", 36, 20)
    if count_error == "recess_extra":
        step = recess_step
        _spec(spec, [])
    elif count_error == "recess_missing":
        _step(step, holes=[(36, 20, 8, None, None)])
        _spec(spec, [recess, ordinary])
    else:
        _step(step, holes=[])
        _spec(spec, [recess])

    report = verify_step(step, spec, batch_workers=workers, deterministic=True)
    assert (report.verdict, report.exit_code) == ("FAIL", 1), report.summary_text
    result = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    REPORT.validate(result)
    pos = result["checks"]["hole_positions"]
    assert pos["actual_count"] == (0 if count_error == "all_missing" else 1)
    if count_error == "recess_extra":
        assert [hole["kind"] for hole in pos["extra_holes"]] == [kind]
    else:
        assert [hole["hole_id"] for hole in pos["holes"] if hole["issue_kind"] == "missing"] == ["H1"]
        assert result["checks"]["hole_diameters"]["holes"][0]["expected_outer_diameter_mm"] == 14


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


@pytest.mark.parametrize(
    ("step_name", "verdict", "code", "outer", "angle", "opening", "pos_status", "dia_status", "issue_kind"),
    [
        ("plate_cs10p5_ang90.step", "PASS", 0, 10.5, 90.0, "+Z", "pass", "pass", None),
        ("plate_cs10p5_ang100.step", "FAIL", 1, 10.5, 100.0, "+Z", "fail", "pass", "angle"),
        ("plate_cs11p5_ang90.step", "FAIL", 1, 11.5, 90.0, "+Z", "pass", "fail", None),
        ("plate_cs10p5_ang90_negz.step", "FAIL", 1, 10.5, 90.0, "-Z", "fail", "pass", "opening"),
    ],
)
def test_solidworks_split_countersinks(
    workers, step_name, verdict, code, outer, angle, opening, pos_status, dia_status, issue_kind,
):
    import hashlib

    from cad_witness.report_schema import VerificationReport, validate_report_strict

    root = Path(__file__).parents[1] / "demo" / "countersink"
    spec_path = root / "plate_4x_countersink.spec.json"
    SPEC.validate(json.loads(spec_path.read_bytes()))
    step_path = root / step_name
    report = verify_step(step_path, spec_path, deterministic=True, batch_workers=workers)
    assert (report.verdict, report.exit_code) == (verdict, code), report.summary_text
    serialized = serialize_report_json(report, spec_binding=report.spec_binding)
    result = json.loads(serialized)
    REPORT.validate(result)
    validate_report_strict(VerificationReport.model_validate(result), spec_binding=report.spec_binding)

    if step_name == "plate_cs10p5_ang90.step":
        repeat = verify_step(step_path, spec_path, deterministic=True, batch_workers=workers)
        repeat_serialized = serialize_report_json(repeat, spec_binding=repeat.spec_binding)
        assert hashlib.sha256(serialized.encode("utf-8")).hexdigest() == (
            hashlib.sha256(repeat_serialized.encode("utf-8")).hexdigest()
        )
        assert serialized == repeat_serialized

    for ok_check in ("dimensions", "topology", "solid_validity"):
        assert result["checks"][ok_check]["status"] == "pass"
    positions = result["checks"]["hole_positions"]
    diameters = result["checks"]["hole_diameters"]
    assert positions["actual_count"] == 4 and positions["status"] == pos_status
    assert diameters["status"] == dia_status and len(diameters["holes"]) == 4

    raw = result["worker_diagnostics"]["worker_b"]["observation"]["supplement"]["raw_holes"]
    assert len(raw) == 4
    for h in raw:
        assert h["kind"] == "countersink" and h["opening"] == opening
        assert h["recess_face_count"] == h["face_count"] == 2
        assert h["semi_angle_deg"] == pytest.approx(angle / 2, abs=1e-9)

    for pos, dia in zip(positions["holes"], diameters["holes"], strict=True):
        assert pos["kind"] == "countersink" and pos["actual_opening"] == opening
        assert pos["status"] == pos_status and pos["issue_kind"] == issue_kind
        assert pos["actual_angle_deg"] == pytest.approx(angle, abs=1e-9)
        assert pos["delta_angle_deg"] == pytest.approx(angle - 90.0, abs=1e-9)
        assert dia["merged_face_count"] == 2 and dia["status"] == dia_status
        assert dia["actual_mm"] == pytest.approx(5.5, abs=1e-9)
        assert dia["actual_outer_diameter_mm"] == pytest.approx(outer, abs=1e-9)
        assert dia["delta_outer_diameter_mm"] == pytest.approx(outer - 10.5, abs=1e-9)
        if issue_kind == "opening":
            hint = pos["repair_hint"] or ""
            assert "open from +Z instead of -Z" in hint
            assert "included angle deviation" not in hint
            assert "signed XY deviation" not in hint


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


_SPLIT_SHOULDER_SCRIPT = """
import json, math, sys
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

cfg = json.loads(sys.argv[2])
sx, sy, t = cfg.get("size", [50.0, 40.0, 10.0])


def split_cyl(hx, hy, z0, r, h, n=2):
    w = math.tau / n
    wedges = [
        BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(hx, hy, z0), gp_Dir(0, 0, 1), gp_Dir(math.cos(i * w), math.sin(i * w), 0)),
            r, h, w,
        ).Shape()
        for i in range(n)
    ]
    out = wedges[0]
    for wedge in wedges[1:]:
        out = BRepAlgoAPI_Fuse(out, wedge).Shape()
    return out


def split_cone(hx, hy, z_small, r_small, r_large, depth, opening):
    zdir = gp_Dir(0, 0, 1 if opening == "+Z" else -1)
    wedges = [
        BRepPrimAPI_MakeCone(
            gp_Ax2(gp_Pnt(hx, hy, z_small), zdir, gp_Dir(math.cos(i * math.pi), math.sin(i * math.pi), 0)),
            r_small, r_large, depth, math.pi,
        ).Shape()
        for i in range(2)
    ]
    return BRepAlgoAPI_Fuse(wedges[0], wedges[1]).Shape()


mode = cfg["mode"]
if mode == "mirror_cbore":
    hx, hy, dp, do, dep = cfg["hx"], cfg["hy"], cfg["dp"], cfg["do"], cfg["dep"]
    h1 = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), hx, sy, t).Shape()
    h2 = BRepPrimAPI_MakeBox(gp_Pnt(hx, 0, 0), sx - hx, sy, t).Shape()
    tp = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(hx, hy, -1), gp_Dir(0, 0, 1)), dp / 2, t + 2).Shape()
    to = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(hx, hy, t - dep), gp_Dir(0, 0, 1)), do / 2, dep + 1).Shape()
    shape = BRepAlgoAPI_Fuse(
        BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(h1, tp).Shape(), to).Shape(),
        BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(h2, tp).Shape(), to).Shape(),
    ).Shape()
elif mode == "split_tool_cbore":
    hx, hy, dp, do, dep = cfg["hx"], cfg["hy"], cfg["dp"], cfg["do"], cfg["dep"]
    shape = BRepPrimAPI_MakeBox(sx, sy, t).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(hx, hy, -1, dp / 2, t + 2)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(hx, hy, t - dep, do / 2, dep + 1)).Shape()
elif mode == "flange_mixed":
    shape = BRepPrimAPI_MakeCylinder(sx / 2, t).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(30, 0, -1, 3.0, t + 2)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cone(30, 0, t - 3.0, 3.0, 6.0, 3.0, "+Z")).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(-30, 0, -1, 3.0, t + 2)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(-30, 0, -1, 5.5, 6.0)).Shape()
elif mode == "all_four_kinds":
    shape = BRepPrimAPI_MakeBox(sx, sy, t).Shape()
    t1 = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0, 0, 1)), 4, t + 2).Shape()
    t2 = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(40, 20, t - 5), gp_Dir(0, 0, 1)), 4, 6).Shape()
    shape = BRepAlgoAPI_Cut(shape, t1).Shape()
    shape = BRepAlgoAPI_Cut(shape, t2).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(60, 20, -1, 3.0, t + 2)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(60, 20, t - 4.0, 5.5, 5.0)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cyl(80, 20, -1, 3.0, t + 2)).Shape()
    shape = BRepAlgoAPI_Cut(shape, split_cone(80, 20, 3.0, 3.0, 6.0, 3.0, "-Z")).Shape()
else:
    raise ValueError(mode)

writer = STEPControl_Writer()
Interface_Static.SetCVal_s("write.step.unit", "MM")
writer.Transfer(shape, STEPControl_AsIs)
writer.Write(sys.argv[1])
"""


def _make_split_shoulder_step(path: Path, cfg: dict) -> None:
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _SPLIT_SHOULDER_SCRIPT, str(path), json.dumps(cfg)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("mode", "depth", "outer", "expected_code"),
    [
        ("mirror_cbore", 3.0, 14.0, 0),
        ("split_tool_cbore", 3.05, 14.0, 0),
        ("split_tool_cbore", 3.051, 14.0, 1),
        ("mirror_cbore", 3.0, 14.2, 1),
    ],
)
def test_split_planar_shoulder_counterbore(tmp_path, workers, mode, depth, outer, expected_code):
    step, spec = tmp_path / f"{mode}.step", tmp_path / "spec.json"
    _make_split_shoulder_step(step, {"mode": mode, "hx": 25.0, "hy": 20.0, "dp": 8.0, "do": outer, "dep": depth})
    hole = dict(_recess("counterbore", "+Z"), x_mm=25.0, y_mm=20.0)
    _spec(spec, [hole])
    report = verify_step(step, spec, batch_workers=workers, deterministic=True)
    assert report.exit_code == expected_code, report.summary_text
    serialized = json.loads(serialize_report_json(report, spec_binding=report.spec_binding))
    REPORT.validate(serialized)
    supp = serialized["worker_diagnostics"]["worker_b"]["observation"]["supplement"]
    assert any(p["face_count"] >= 2 for p in supp["interior_z_planes"])


def test_split_shoulder_counterbore_on_flange_and_four_kind_plate(tmp_path, workers):
    flange_step, flange_spec = tmp_path / "flange.step", tmp_path / "flange.spec.json"
    _make_split_shoulder_step(flange_step, {"mode": "flange_mixed", "size": [100.0, 100.0, 15.0]})
    _spec(
        flange_spec,
        [
            dict(_recess("countersink", "+Z"), id="H1", x_mm=30, y_mm=0, diameter_mm=6, countersink_diameter_mm=12),
            dict(
                _recess("counterbore", "-Z"),
                id="H2",
                x_mm=-30,
                y_mm=0,
                diameter_mm=6,
                counterbore_diameter_mm=11,
                counterbore_depth_mm=5,
            ),
        ],
        flange=True,
    )
    flange_report = verify_step(flange_step, flange_spec, batch_workers=workers, deterministic=True)
    assert flange_report.exit_code == 0, flange_report.summary_text
    REPORT.validate(json.loads(serialize_report_json(flange_report, spec_binding=flange_report.spec_binding)))

    mixed_step, mixed_spec = tmp_path / "mixed.step", tmp_path / "mixed.spec.json"
    _make_split_shoulder_step(mixed_step, {"mode": "all_four_kinds", "size": [100.0, 60.0, 12.0]})
    _spec(
        mixed_spec,
        [
            _hole("H1", 20, 20, 8),
            _hole("H2", 40, 20, 8, depth=5, opening="+Z"),
            dict(
                _recess("counterbore", "+Z"),
                id="H3",
                x_mm=60,
                y_mm=20,
                diameter_mm=6,
                counterbore_diameter_mm=11,
                counterbore_depth_mm=4,
            ),
            dict(_recess("countersink", "-Z"), id="H4", x_mm=80, y_mm=20, diameter_mm=6, countersink_diameter_mm=12),
        ],
    )
    data = json.loads(mixed_spec.read_bytes())
    data["dimensions"].update(length_x_mm=100, width_y_mm=60, thickness_mm=12)
    mixed_spec.write_text(json.dumps(data), encoding="utf-8")
    mixed_report = verify_step(mixed_step, mixed_spec, batch_workers=workers, deterministic=True)
    assert mixed_report.exit_code == 0, mixed_report.summary_text
    REPORT.validate(json.loads(serialize_report_json(mixed_report, spec_binding=mixed_report.spec_binding)))


def test_repair_hint_respects_float_guard_and_omits_passing_subdimensions(tmp_path, workers):
    # Case 1: pilot diameter within tol + 1e-9 guard while counterbore outer diameter fails.
    cb_step, cb_spec = tmp_path / "cb_guard.step", tmp_path / "cb_guard.spec.json"
    _step(cb_step, variant="counterbore", holes=[(20, 20, 8.0500000005, None, None), (20, 20, 15.0, 3.0, "+Z")])
    _spec(cb_spec, [_recess("counterbore", "+Z")])
    cb_report = verify_step(cb_step, cb_spec, batch_workers=workers, deterministic=True)
    assert cb_report.exit_code == 1, cb_report.summary_text
    dia_hint = cb_report.checks.hole_diameters.holes[0].repair_hint or ""
    assert "counterbore diameter deviation" in dia_hint
    assert "H1: diameter deviation" not in dia_hint

    # Case 2: countersink with only reversed opening omits angle/XY floating-point noise.
    cs_step, cs_spec = tmp_path / "cs_open.step", tmp_path / "cs_open.spec.json"
    _step(cs_step, variant="countersink", holes=[(20, 20, 8, None, None), (20, 20, 14, 3, "-Z")])
    _spec(cs_spec, [_recess("countersink", "+Z")])
    cs_report = verify_step(cs_step, cs_spec, batch_workers=workers, deterministic=True)
    assert cs_report.exit_code == 1, cs_report.summary_text
    pos = cs_report.checks.hole_positions.holes[0]
    assert pos.issue_kind == "opening"
    pos_hint = pos.repair_hint or ""
    assert "open from +Z instead of -Z" in pos_hint
    assert "included angle deviation" not in pos_hint
    assert "signed XY deviation" not in pos_hint

    # Case 3: outer diameter hint checks outer_diameter_tolerance_mm explicitly.
    from cad_witness.checks import _compare_hole
    from cad_witness.matching import ObservedHole
    from cad_witness.observations import RawHoleObservation, WorkerAHole, WorkerAHoleStage

    raw_a = WorkerAHole(
        x=20.0, y=20.0, diameter=14.08, depth=10.0, type="counterbore", axis=(0.0, 0.0, 1.0),
        through=True, opening="+Z",
        stages=[
            WorkerAHoleStage(
                x=20.0, y=20.0, axis_drift_mm=0.0, diameter=14.08, depth=3.0, z_min=7.0, z_max=10.0, faces=[0],
            ),
            WorkerAHoleStage(
                x=20.0, y=20.0, axis_drift_mm=0.0, diameter=8.12, depth=7.0, z_min=0.0, z_max=7.0, faces=[1],
            ),
        ],
    )
    raw_b = RawHoleObservation(
        center_xy_mm=(20.0, 20.0), axis=(0.0, 0.0, 1.0), radius_mm=4.06, diameter_mm=8.12,
        z_min_mm=0.0, z_max_mm=7.0, depth_mm=7.0, angular_coverage_deg=360.0,
        is_full_360=True, continuous_axial_wall=True, face_count=1, kind="counterbore",
        outer_diameter_mm=14.08, recess_depth_mm=3.0, recess_face_count=1, opening="+Z",
    )
    nominal = {
        "kind": "counterbore", "xy": (20.0, 20.0), "axis": (0.0, 0.0, 1.0),
        "diameter": 8.0, "diameter_tolerance": 0.05,
        "outer_diameter": 14.0, "outer_tolerance": 0.1,
        "depth": 3.0, "depth_tolerance": 0.05,
        "angle": None, "angle_tolerance": None,
        "opening": "+Z", "position_tolerance": 0.05,
    }
    _, dia = _compare_hole("H1", nominal, ObservedHole(a_index=0, b_index=0, a=raw_a, b=raw_b))
    assert dia.status == "fail"
    assert "diameter deviation" in (dia.repair_hint or "")
    assert "counterbore diameter deviation" not in (dia.repair_hint or "")


def test_round_rims_matches_is_measured_z_axis_threshold():
    import subprocess
    import sys

    probe = """
import json
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Plane
from cad_witness.workers.worker_b import _round_rims

out = {}
for label, tilt in (("within_tol", 5e-6), ("over_tol", 2e-5)):
    shape = BRepPrimAPI_MakeBox(50, 40, 10).Shape()
    p_cyl = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0, 0, 1)), 4, 12).Shape()
    o_cyl = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 20, 7), gp_Dir(0, 0, 1)), 7, 4).Shape()
    shape = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(shape, p_cyl).Shape(), o_cyl).Shape()
    trsf = gp_Trsf()
    trsf.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), tilt)
    shape = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_faces)
    shoulder = None
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        f = TopoDS.Face(exp.Current())
        exp.Next()
        s = BRepAdaptor_Surface(f, True)
        if s.GetType() == GeomAbs_Plane and 6.0 < s.Plane().Location().Z() < 8.0:
            shoulder = f
            break
    assert shoulder is not None
    out[label] = len(_round_rims([shoulder], edge_faces))
print(json.dumps(out))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"within_tol": 2, "over_tol": 0}
