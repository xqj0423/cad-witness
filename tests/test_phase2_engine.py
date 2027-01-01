import json
import math
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_cli_skeleton import _make_minimal_step, _write_valid_spec

from cad_witness.engine import load_spec_binding, verify_step
from cad_witness.report_schema import serialize_report_json


def test_holeless_plate_passes_all_checks_and_serializes(tmp_path):
    step, spec = tmp_path / "plate.step", tmp_path / "spec.json"
    _make_minimal_step(step)
    _write_valid_spec(spec)
    report = verify_step(step, spec, deterministic=True)
    result = json.loads(serialize_report_json(report, spec_binding=load_spec_binding(spec)))
    assert result["exit_code"] == 0
    assert all(
        check["status"] == "pass"
        for name, check in result["checks"].items()
        if name != "completeness"
    )
    assert result["checks"]["completeness"]["status"] == "not_verified"
    assert result["checks"]["completeness"]["mode"] == "open"
    assert result["checks"]["topology"]["measured"]["unique_edge_count"] == 12


_SHAPE_SCRIPT = """
import json
import math
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.Geom import Geom_BezierSurface
from OCP.GeomConvert import GeomConvert
from OCP.gp import gp_Ax2, gp_Dir, gp_Pln, gp_Pnt, gp_Trsf, gp_Vec
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.collections import Array2_gp_Pnt
from OCP.TopoDS import TopoDS_Compound, TopoDS_Shell

params = json.loads(sys.argv[2])
x, y, t = params.get("size", [50, 40, 10])
flange = params.get("flange")
variant = params.get("variant")
shape = (BRepPrimAPI_MakeCylinder(x / 2, t).Shape() if flange
         else BRepPrimAPI_MakeBox(x, y, t).Shape())
for hole in params.get("holes", []):
    hx, hy, diameter, depth, opening = hole
    z = -1 if opening is None or opening == "-Z" else t - depth
    height = t + 2 if opening is None else depth + 1
    direction = params.get("axis", (0, 0, 1))
    if direction[0] == 1:
        hx, hy, z, height = -1, hy, t / 2, x + 2
    if opening == "-Z":
        height = depth + 1
    axis = gp_Ax2(gp_Pnt(hx, hy, z), gp_Dir(*direction))
    if variant == "countersink" and opening:
        # This frustum starts at the pilot rim and extends to the selected cap.
        axis = gp_Ax2(gp_Pnt(hx, hy, depth if opening == "-Z" else t - depth),
                      gp_Dir(0, 0, -1 if opening == "-Z" else 1))
        pilot = params.get("pilot", 8) / 2
        if params.get("split") == 2:
            half = BRepPrimAPI_MakeCone(axis, pilot, diameter / 2, depth, math.pi).Shape()
            opposite = gp_Ax2(axis.Location(), axis.Direction(), axis.XDirection().Reversed())
            other = BRepPrimAPI_MakeCone(opposite, pilot, diameter / 2, depth, math.pi).Shape()
            tool = BRepAlgoAPI_Fuse(half, other).Shape()
        else:
            tool = BRepPrimAPI_MakeCone(axis, pilot, diameter / 2, depth).Shape()
    elif variant == "cone":
        tool = BRepPrimAPI_MakeCone(axis, diameter / 2, diameter / 3, height).Shape()
    elif params.get("split", 1) > 1:
        n = params["split"]
        angle = math.tau / n
        wedges = [
            BRepPrimAPI_MakeCylinder(
                gp_Ax2(gp_Pnt(hx, hy, z), gp_Dir(*direction), gp_Dir(math.cos(i * angle), math.sin(i * angle), 0)),
                diameter / 2, height, angle,
            ).Shape()
            for i in range(n)
        ]
        tool = wedges[0]
        for wedge in wedges[1:]:
            tool = BRepAlgoAPI_Fuse(tool, wedge).Shape()
    else:
        tool = BRepPrimAPI_MakeCylinder(axis, diameter / 2, height).Shape()
    shape = BRepAlgoAPI_Cut(shape, tool).Shape()
if variant == "slot":
    tools = [
        BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(cx, 20, -1), gp_Dir(0, 0, 1)), 3, t + 2).Shape()
        for cx in (20, 30)
    ]
    bridge = BRepPrimAPI_MakeBox(gp_Pnt(20, 17, -1), 10, 6, t + 2).Shape()
    tool = BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(tools[0], bridge).Shape(), tools[1]).Shape()
    shape = BRepAlgoAPI_Cut(shape, tool).Shape()
if variant == "wire":
    shape = BRepBuilderAPI_MakeEdge(gp_Pnt(0, 0, 0), gp_Pnt(x, y, t)).Shape()
if variant == "bspline":
    poles = Array2_gp_Pnt(1, 2, 1, 2)
    for u, px in enumerate((0, x), 1):
        for v, py in enumerate((0, y), 1):
            poles.SetValue(u, v, gp_Pnt(px, py, 0))
    spline = GeomConvert.SurfaceToBSplineSurface_s(Geom_BezierSurface(poles))
    face = BRepBuilderAPI_MakeFace(spline, 1e-7).Face()
    shape = BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, t), True, False).Shape()
if variant in {"open_shell", "free_face", "two_solids"}:
    builder = BRep_Builder()
    if variant == "open_shell":
        shell = TopoDS_Shell()
        builder.MakeShell(shell)
        faces = TopExp_Explorer(shape, TopAbs_FACE)
        faces.Next()
        while faces.More():
            builder.Add(shell, faces.Current())
            faces.Next()
        shape = shell
    else:
        compound = TopoDS_Compound()
        builder.MakeCompound(compound)
        builder.Add(compound, shape)
        extra = (BRepPrimAPI_MakeBox(gp_Pnt(x + 10, 0, 0), 4, 4, 4).Shape() if variant == "two_solids"
                 else BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0, 0, t + 5), gp_Dir(0, 0, 1)), 0, 4, 0, 4).Shape())
        builder.Add(compound, extra)
        shape = compound
if "translation" in params:
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(*params["translation"]))
    shape = BRepBuilderAPI_Transform(shape, transform, True).Shape()
writer = STEPControl_Writer()
Interface_Static.SetCVal_s("write.step.unit", "MM")
if params.get("ap242"):
    assert Interface_Static.SetCVal_s("write.step.schema", "AP242DIS")
writer.Transfer(shape, STEPControl_AsIs)
writer.Write(sys.argv[1])
"""


def _step(path, **params):
    result = subprocess.run(
        [sys.executable, "-c", _SHAPE_SCRIPT, str(path), json.dumps(params)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=40,
    )
    assert result.returncode == 0, result.stderr


def _hole(hole_id, x, y, diameter=8, *, depth=None, opening=None):
    result = dict(
        id=hole_id, kind="through" if opening is None else "blind", x_mm=x, y_mm=y, diameter_mm=diameter, axis="+Z"
    )
    if opening is not None:
        result.update(depth_mm=depth, opening=opening)
    return result


def _spec(path, holes=(), *, flange=False, tolerance=0.05, topology=None):
    _write_valid_spec(path)
    data = json.loads(path.read_bytes())
    data.update(
        holes=list(holes), hole_tolerances=dict(position_mm=tolerance, diameter_mm=tolerance, depth_mm=tolerance)
    )
    if topology:
        data["topology"] = topology
    if flange:
        data.update(
            part_type="circular_flange",
            dimensions=dict(
                outer_diameter_mm=100,
                center_xy_mm=[0, 0],
                z_min_mm=0,
                thickness_mm=15,
                tolerances=dict(outer_diameter_mm=tolerance, thickness_mm=tolerance, center_xy_mm=tolerance),
            ),
        )
        data["coordinate_system"]["datum_name"] = "flange_center_bottom_z"
    path.write_text(json.dumps(data), encoding="utf-8")


def _verify(step, spec):
    report = verify_step(step, spec, deterministic=True)
    return json.loads(serialize_report_json(report, spec_binding=load_spec_binding(spec)))


@pytest.mark.parametrize("opening", [None, "+Z", "-Z"])
def test_real_through_and_blind_holes_pass(tmp_path, opening):
    step, spec = tmp_path / "plate.step", tmp_path / "spec.json"
    holes = [_hole("H1", 20, 20)]
    built = [(20, 20, 8, None, None)]
    if opening:
        holes.append(_hole("H2", 35, 20, depth=3, opening=opening))
        built.append((35, 20, 8, 3, opening))
    _step(step, holes=built, ap242=opening is None)
    _spec(spec, holes)
    result = _verify(step, spec)
    assert result["exit_code"] == 0, result["summary_text"]
    assert result["checks"]["hole_positions"]["actual_count"] == len(holes)


@pytest.mark.parametrize("split", [2, 4])
def test_split_round_bore_is_reconciled_once(tmp_path, split):
    step, spec = tmp_path / "plate.step", tmp_path / "spec.json"
    _step(step, holes=[(20, 20, 8, None, None)], split=split)
    _spec(spec, [_hole("H1", 20, 20)])
    result = _verify(step, spec)
    assert result["exit_code"] == 0, result["summary_text"]
    assert result["checks"]["hole_diameters"]["holes"][0]["merged_face_count"] == split


def test_flagship_flange_with_six_holes_passes(tmp_path):
    step, spec = tmp_path / "flange.step", tmp_path / "spec.json"
    xy = [(32 * math.cos(i * math.tau / 6), 32 * math.sin(i * math.tau / 6)) for i in range(6)]
    _step(step, size=[100, 100, 15], flange=True, holes=[(x, y, 9, None, None) for x, y in xy])
    _spec(spec, [_hole(f"H{i}", x, y, 9) for i, (x, y) in enumerate(xy, 1)], flange=True)
    result = _verify(step, spec)
    assert result["exit_code"] == 0, result["summary_text"]
    assert result["checks"]["dimensions"]["outer_cylinder_is_full_360"]


@pytest.mark.parametrize(
    ("variant", "exit_code"),
    [
        ("wire", 3),
        ("open_shell", 1),
        ("free_face", 1),
        ("two_solids", 1),
        ("slot", 3),
        ("cone", 3),
    ],
)
def test_distinguishes_wireframe_open_topology_and_unsupported_surfaces(tmp_path, variant, exit_code):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, variant=variant, holes=[(20, 20, 8, None, None)] if variant == "cone" else [])
    _spec(spec)
    result = _verify(step, spec)
    assert result["exit_code"] == exit_code, result["summary_text"]
    if variant in {"open_shell", "free_face"}:
        assert result["checks"]["topology"]["status"] == result["checks"]["solid_validity"]["status"] == "fail"
    if variant == "wire":
        assert all(
            check["status"] == "unsupported"
            for name, check in result["checks"].items()
            if name != "completeness"
        )
        assert result["checks"]["completeness"]["status"] == "not_verified"


@pytest.mark.parametrize("axis", [(0.001, 0, 1), (0.258819045, 0, 0.965925826), (1, 0, 0)])
def test_non_z_openings_are_unsupported(tmp_path, axis):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, holes=[(20, 20, 4, None, None)], axis=axis)
    _spec(spec, [_hole("H1", 20, 20, 4)])
    result = _verify(step, spec)
    assert result["exit_code"] == 3, result["summary_text"]
    assert result["checks"]["hole_positions"]["status"] == "unsupported"


@pytest.mark.parametrize("nominal_count", [0, 1, 3])
def test_real_missing_and_extra_holes_have_bound_evidence(tmp_path, nominal_count):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, holes=[(15, 20, 8, None, None), (30, 20, 8, None, None)])
    _spec(spec, [_hole(f"H{i}", x, 20) for i, x in enumerate((15, 30, 43)[:nominal_count], 1)])
    result = _verify(step, spec)
    assert result["exit_code"] == 1, result["summary_text"]
    positions = result["checks"]["hole_positions"]
    if nominal_count == 3:
        finding = next(hole for hole in positions["holes"] if hole["status"] == "fail")
        assert (finding["hole_id"], finding["issue_kind"], finding["actual_xy_mm"]) == ("H3", "missing", None)
        assert "H3" in finding["repair_hint"]
    else:
        assert len(positions["extra_holes"]) == 2 - nominal_count
        assert result["checks"]["hole_diameters"]["status"] == "pass"
        assert "Remove" in positions["extra_holes"][0]["detail"]


@pytest.mark.parametrize(
    ("built", "issue", "key", "delta"),
    [
        ((22, 20, 8, None, None), "position", "delta_x_mm", 2),
        ((20, 22, 8, None, None), "position", "delta_y_mm", 2),
        ((20 + math.sqrt(2), 20 + math.sqrt(2), 8, None, None), "position", "radial_delta_mm", 2),
        ((20, 20, 8, 4, "+Z"), "depth", "delta_depth_mm", 1),
        ((20, 20, 8, 3, "-Z"), "opening", "delta_depth_mm", 0),
        ((20, 20, 8, None, None), "kind", "delta_depth_mm", None),
    ],
)
def test_real_hole_defects_report_signed_deltas_and_repair(tmp_path, built, issue, key, delta):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, holes=[built])
    nominal = _hole("H1", 20, 20) if issue == "position" else _hole("H1", 20, 20, depth=3, opening="+Z")
    _spec(spec, [nominal])
    result = _verify(step, spec)
    assert result["exit_code"] == 1, result["summary_text"]
    finding = result["checks"]["hole_positions"]["holes"][0]
    assert (finding["hole_id"], finding["issue_kind"]) == ("H1", issue)
    assert finding[key] == (pytest.approx(delta, abs=1e-9) if delta is not None else None)
    assert "H1" in finding["repair_hint"]


@pytest.mark.parametrize("change", [0.049, -0.049, 0.05, -0.05, 0.051, -0.051])
def test_real_plate_boundary_applies_to_thickness_length_diameter_and_xy(tmp_path, change):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, size=[50 + change, 40, 10 + change], holes=[(20 + change, 20, 8 + change, None, None)])
    _spec(spec, [_hole("H1", 20, 20)])
    result = _verify(step, spec)
    expected = 0 if abs(change) <= 0.05 else 1
    assert result["exit_code"] == expected, result["summary_text"]
    status = "pass" if expected == 0 else "fail"
    assert {result["checks"][name]["status"] for name in ("dimensions", "hole_positions", "hole_diameters")} == {status}
    assert next(item for item in result["checks"]["dimensions"]["items"] if item["name"] == "thickness")[
        "delta"
    ] == pytest.approx(change, abs=1e-9)


@pytest.mark.parametrize(
    ("nominal", "field"),
    [({"solid_count": 2}, "solid_count"), ({"face_count": 7}, "face_count"), ({"edge_count": 13}, "edge_count")],
)
def test_declared_topology_mismatch_is_confirmed_even_when_a_crashes(tmp_path, monkeypatch, nominal, field):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _make_minimal_step(step)
    _spec(spec, topology=nominal)
    monkeypatch.setenv("CAD_WITNESS_TEST_FAULT_A", "crash")
    result = _verify(step, spec)
    assert result["exit_code"] == 1, result["summary_text"]
    item = next(i for i in result["checks"]["topology"]["items"] if i["name"] == field)
    assert (item["status"], item["delta"]) == ("fail", -1)
    assert result["checks"]["hole_positions"]["status"] == "unsupported"


def test_square_does_not_pass_flange_od_from_its_bbox(tmp_path):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, size=[100, 100, 15])
    _spec(spec, flange=True)
    result = _verify(step, spec)
    assert result["exit_code"] == 1, result["summary_text"]
    assert result["checks"]["dimensions"]["outer_cylinder_is_full_360"] is False
    assert result["checks"]["dimensions"]["items"][0]["actual"] is None


@pytest.mark.parametrize("different", [False, True], ids=["all_ties_pass", "different_hole_ids_fail"])
def test_real_symmetric_assignment_detects_outcome_sensitive_ties(tmp_path, different):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, holes=[(25, 14, 8, None, None), (25, 26, 10 if different else 8, None, None)])
    _spec(spec, [_hole("H1", 19, 20), _hole("H2", 31, 20, 10 if different else 8)], tolerance=9)
    data = json.loads(spec.read_bytes())
    data["hole_tolerances"]["diameter_mm"] = 0.05
    spec.write_text(json.dumps(data), encoding="utf-8")
    result = _verify(step, spec)
    assert result["exit_code"] == (3 if different else 0), result["summary_text"]
    if different:
        assert re.search(r"H1.*H2", result["checks"]["hole_positions"]["ambiguity_detail"])


def test_bspline_solid_surface_is_outside_supported_contract(tmp_path):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, variant="bspline")
    _spec(spec)
    result = _verify(step, spec)
    assert result["exit_code"] == 3, result["summary_text"]
    assert result["checks"]["dimensions"]["status"] == "unsupported"


@pytest.mark.parametrize("delta", [-0.051, -0.05, 0.05, 0.051])
def test_real_flange_od_boundary(tmp_path, delta):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, size=[100 + delta, 100 + delta, 15], flange=True)
    _spec(spec, flange=True)
    result = _verify(step, spec)
    assert result["exit_code"] == (0 if abs(delta) <= 0.05 else 1), result["summary_text"]
    item = next(i for i in result["checks"]["dimensions"]["items"] if i["name"] == "outer_diameter")
    assert item["delta"] == pytest.approx(delta, abs=1e-9)


@pytest.mark.parametrize(("thickness", "diameter", "split"), [(9, 7.5, 2), (11, 8.5, 1)])
def test_real_diameter_and_thickness_fail_independently(tmp_path, thickness, diameter, split):
    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _step(step, size=[50, 40, thickness], holes=[(20, 20, diameter, None, None)], split=split)
    _spec(spec, [_hole("H1", 20, 20)])
    result = _verify(step, spec)
    assert result["exit_code"] == 1, result["summary_text"]
    assert result["checks"]["hole_diameters"]["holes"][0]["delta_mm"] == pytest.approx(diameter - 8)
    assert next(i for i in result["checks"]["dimensions"]["items"] if i["name"] == "thickness")["status"] == "fail"


def test_executable_mixed_batch_retains_exact_case_verdicts(tmp_path):
    good, bad, broken, wire = (tmp_path / name for name in ("good.step", "bad.step", "broken.step", "wire.step"))
    spec, manifest = tmp_path / "spec.json", tmp_path / "batch.json"
    _make_minimal_step(good)
    _step(bad, size=[50, 40, 11])
    _step(wire, variant="wire")
    broken.write_text("ISO-10303-21;\nHEADER;\n", encoding="ascii")
    _spec(spec)
    manifest.write_text(
        json.dumps([{"step": path.name, "spec": spec.name} for path in (good, bad, broken, wire)]), encoding="utf-8"
    )
    entrypoint = Path(sys.executable).with_name("cad-witness.exe" if sys.platform == "win32" else "cad-witness")
    command = [str(entrypoint), "verify", "--batch", str(manifest), "--json", "--deterministic"]
    proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert proc.returncode == 2, proc.stderr
    report = json.loads(proc.stdout)
    assert [case["exit_code"] for case in report["reports"]] == [0, 1, 2, 3]
    assert report["counts"] == dict(total=4, passed=1, failed=1, input_errors=1, unsupported=1, internal_errors=0)
    assert len(report["reports"][2]["checks"]) == 6
    assert all(check["status"] == "not_run" for check in report["reports"][2]["checks"].values())


@pytest.mark.parametrize(
    ("valid", "volume", "failed"),
    [
        (True, 0.0, "positive_volume"),
        (False, 100.0, "occt_valid"),
    ],
)
def test_missing_worker_a_does_not_hide_invalid_b_observations(tmp_path, monkeypatch, valid, volume, failed):
    from cad_witness import engine

    step, spec = tmp_path / "part.step", tmp_path / "spec.json"
    _make_minimal_step(step)
    _spec(spec)
    actual_worker_b = engine.run_worker_b

    def observe_invalid_solid(*args, **kwargs):
        output = actual_worker_b(*args, **kwargs)
        output.diagnostic.observation["inspection"].update(topology_valid=valid, volume_mm3=volume)
        return output

    monkeypatch.setenv("CAD_WITNESS_TEST_FAULT_A", "crash")
    monkeypatch.setattr(engine, "run_worker_b", observe_invalid_solid)
    result = _verify(step, spec)
    assert result["exit_code"] == 1
    checks = result["checks"]
    assert checks["dimensions"]["status"] == checks["hole_positions"]["status"] == "unsupported"
    assert next(i for i in checks["solid_validity"]["items"] if i["name"] == failed)["status"] == "fail"


@pytest.mark.parametrize("flange", [False, True], ids=["missing_polygon_vertices", "missing_circle_center"])
def test_dimensions_require_worker_a_profile_measurements_even_with_valid_worker_b(flange):
    from test_report_schema import _legal_flange_data, _pass_data, _rect_binding

    from cad_witness.checks import evaluate_checks
    from cad_witness.report_schema import VerificationReport, _report_observations

    data, binding = _legal_flange_data() if flange else (_pass_data(), _rect_binding())
    data["worker_diagnostics"]["worker_a"]["observation"]["outline"]["profiles"] = [
        {"type": "circle", "radius": 50} if flange else {"type": "polygon"}
    ]
    # Keep the previously measured fields pending before evaluating the incomplete observation.
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["dimensions"] = {"status": "unsupported"}
    report = VerificationReport.model_validate(data)
    a, b = _report_observations(report.inputs, report.worker_diagnostics)
    evaluate_checks(binding.spec, report.inputs, report.worker_diagnostics, a, b, report.checks)
    result = json.loads(serialize_report_json(report, spec_binding=binding))
    assert result["checks"]["dimensions"]["status"] == "unsupported"
    assert "external cap outlines" in result["checks"]["dimensions"]["reason"]
