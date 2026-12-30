"""Subprocess protocol live smoke, cap-plane blind-floor exclusion, and fault tests."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from cad_witness.constants import TIE_EPS_MM, is_measured_z_axis
from cad_witness.report_schema import WORKER_VERSIONS
from cad_witness.workers import run_worker_a, run_worker_b, runner
from cad_witness.workers.protocol import WorkerAOutput, WorkerBOutput


@pytest.fixture(scope="module")
def sample_plate_step(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Synthesize a clean 80x60x12 plate with 1 through hole + 1 blind hole in an isolated child process."""
    out_dir = tmp_path_factory.mktemp("step_fixtures")
    step_path = out_dir / "plate_with_blind.step"
    gen_code = (
        "import sys\n"
        "from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder\n"
        "from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut\n"
        "from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir\n"
        "from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs\n"
        "from OCP.Interface import Interface_Static\n"
        "Interface_Static.SetCVal_s('write.step.unit', 'MM')\n"
        "box = BRepPrimAPI_MakeBox(80.0, 60.0, 12.0).Shape()\n"
        "c_thru = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20.0, 30.0, -2.0), gp_Dir(0, 0, 1)), 5.0, 16.0).Shape()\n"
        "c_blind = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60.0, 30.0, 6.0), gp_Dir(0, 0, 1)), 4.0, 8.0).Shape()\n"
        "part = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(box, c_thru).Shape(), c_blind).Shape()\n"
        "w = STEPControl_Writer()\n"
        "w.Transfer(part, STEPControl_AsIs)\n"
        "w.Write(sys.argv[1])\n"
    )
    subprocess.run([sys.executable, "-c", gen_code, str(step_path)], check=True, timeout=30, capture_output=True)
    return step_path


def test_worker_a_and_worker_b_live_smoke_and_blind_floor_exclusion(sample_plate_step: Path) -> None:
    res_a = run_worker_a(sample_plate_step, deterministic=True)
    res_b = run_worker_b(sample_plate_step, deterministic=True)

    assert res_a.diagnostic.status == "ok"
    assert res_a.diagnostic.exit_code == 0
    assert res_a.diagnostic.elapsed_ms is None
    assert res_a.payload_a is not None
    assert res_a.payload_a.load_ok is True
    assert res_a.payload_a.extract_ok is True
    assert res_a.payload_a.data is not None
    assert len(res_a.payload_a.data["holes"]) == 2
    assert res_a.payload_a.data["outline"]["planes_z"] == pytest.approx([0.0, 12.0], abs=1e-6)

    assert res_b.diagnostic.status == "ok"
    assert res_b.diagnostic.exit_code == 0
    assert res_b.diagnostic.elapsed_ms is None
    assert res_b.payload_b is not None
    assert res_b.payload_b.step_length_unit == "mm"
    assert res_b.payload_b.supplement is not None
    supp = res_b.payload_b.supplement
    assert supp.all_shells_closed is True
    assert supp.free_shell_count == 0
    assert supp.free_face_count == 0
    # External caps must be 0.0 and 12.0; blind-hole floor at z=6.0 MUST be segregated into interior_z_planes!
    assert supp.external_bottom_cap_z_mm == pytest.approx(0.0, abs=1e-5)
    assert supp.external_top_cap_z_mm == pytest.approx(12.0, abs=1e-5)
    assert supp.external_cap_thickness_mm == pytest.approx(12.0, abs=1e-5)
    assert any(abs(p.z_mm - 6.0) < 1e-4 for p in supp.interior_z_planes)
    assert {(hole.kind, hole.opening, hole.depth_mm) for hole in supp.raw_holes} == {
        ("through", None, 12.0), ("blind", "+Z", 6.0),
    }


def test_worker_crash_records_exit_code_and_stderr_sha256(sample_plate_step: Path) -> None:
    res_a = run_worker_a(
        sample_plate_step,
        deterministic=True,
        extra_env={"CAD_WITNESS_TEST_FAULT_A": "crash"},
    )
    assert res_a.diagnostic.status == "crash"
    assert res_a.diagnostic.exit_code == 17
    assert res_a.diagnostic.timed_out is False
    assert res_a.diagnostic.stderr_sha256 is not None
    assert len(res_a.diagnostic.stderr_sha256) == 64


def test_worker_timeout_records_timeout_and_never_passes(sample_plate_step: Path) -> None:
    res_b = run_worker_b(
        sample_plate_step,
        timeout_s=0.4,
        deterministic=True,
        extra_env={"CAD_WITNESS_TEST_FAULT_B": "timeout"},
    )
    assert res_b.diagnostic.status == "timeout"
    assert res_b.diagnostic.timed_out is True
    assert res_b.diagnostic.exit_code is None


@pytest.mark.parametrize("stdout", [
    b"invalid-json",
    b'{"protocol_version":"0.1","status":"unsupported","reason":"\xff"}',
    b'{"protocol_version":"0.2","status":"unsupported"}',
    b'{"status":"unsupported"}',
    json.dumps(dict(protocol_version="0.1", status="ok", load_ok=True, extract_ok=True,
                    data=None, observed_step_sha256="a" * 64, runtime_versions={"cadparts-witness": "0.3.0"})).encode(),
])
def test_runner_reports_malformed_payload_without_leaking_stderr(tmp_path, monkeypatch, stdout):
    stderr = str(tmp_path / "private.log").encode()
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, stdout, stderr))
    result = run_worker_a(tmp_path / "example.step", deterministic=True)
    diag = result.diagnostic
    assert diag.status == "crash"
    assert diag.exit_code == 0
    assert not diag.timed_out
    assert diag.stderr_sha256 == hashlib.sha256(stderr).hexdigest()
    assert str(tmp_path) not in diag.model_dump_json()
    assert result.payload_a is None
    if b"\xff" in stdout:
        assert "UTF-8" in diag.error_summary


@pytest.mark.parametrize("output", [WorkerAOutput, WorkerBOutput])
@pytest.mark.parametrize("field", ["protocol_version", "observed_step_sha256", "runtime_versions"])
def test_worker_success_rejects_bad_protocol_digest_and_versions(output, field):
    data = _success_payload(output)
    output.model_validate(data)
    data[field] = {"protocol_version": "0.2", "observed_step_sha256": "Z" * 64, "runtime_versions": {}}[field]
    with pytest.raises(ValidationError):
        output.model_validate(data)


def _success_payload(output):
    worker = "worker_a" if output is WorkerAOutput else "worker_b"
    data = dict(protocol_version="0.1", status="ok", observed_step_sha256="0" * 64,
                runtime_versions=dict.fromkeys(WORKER_VERSIONS[worker], "1.0"))
    if output is WorkerAOutput:
        data.update(load_ok=True, extract_ok=True, data=dict(solids=1, valid=True, holes=[], outline={}))
    else:
        data.update(
            inspection=dict(
                solid_count=1, shell_count=1, face_count=6, edge_count=24, vertex_count=72,
                topology_valid=True, volume_mm3=1.0,
                bbox_mm=dict(min_mm=[0, 0, 0], max_mm=[1, 1, 1], size_mm=[1, 1, 1]), holes=[],
            ),
            supplement=dict(solid_shell_count=1, free_shell_count=0, free_face_count=0, solid_shells_closed=True,
                            free_shells_closed=True, all_shells_closed=True, unique_edge_count=12, raw_holes=[],
                            non_z_cylindrical_face_count=0),
        )
    return data


@pytest.mark.parametrize(("output", "which", "value"), [
    (WorkerAOutput, "data", {}),
    (WorkerAOutput, "solids", "1"),
    (WorkerAOutput, "valid", 1),
    (WorkerAOutput, "holes", {}),
    (WorkerAOutput, "outline", []),
    (WorkerBOutput, "inspection", {}),
    (WorkerBOutput, "solid_count", "1"),
    (WorkerBOutput, "shell_count", True),
    (WorkerBOutput, "face_count", "6"),
    (WorkerBOutput, "edge_count", 12.0),
    (WorkerBOutput, "topology_valid", "true"),
    (WorkerBOutput, "volume_mm3", float("inf")),
    (WorkerBOutput, "bbox_mm", []),
    (WorkerBOutput, "holes", {}),
    (WorkerBOutput, "package", "unknown"),
    (WorkerAOutput, "package", "unknown"),
    (WorkerBOutput, "extra_package", "1.0"),
])
def test_invalid_payload_becomes_worker_crash(tmp_path, monkeypatch, output, which, value):
    packet = _success_payload(output)
    name = "data" if output is WorkerAOutput else "inspection"
    if which in ("data", "inspection"):
        packet[which] = value
    elif which == "package":
        packet["runtime_versions"][next(iter(packet["runtime_versions"]))] = value
    elif which == "extra_package":
        packet["runtime_versions"]["unrelated"] = value
    else:
        packet[name][which] = value
    raw = json.dumps(packet).encode()
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, raw, b""))
    run = run_worker_a if output is WorkerAOutput else run_worker_b
    result = run(tmp_path / "malformed.step", deterministic=True)
    assert result.diagnostic.status == "crash"
    assert result.payload_a is result.payload_b is None


def test_runner_redacts_paths_from_payload_reasons(tmp_path, monkeypatch):
    stdout = json.dumps(dict(protocol_version="0.1", status="unsupported",
                             reason=f"Native import error at {tmp_path / 'secrets.step'}")).encode()
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, stdout, b""))
    output = run_worker_a(tmp_path / "example.step", deterministic=True)
    assert output.diagnostic.error_summary == "Native import error at [redacted path]"
    assert output.payload_a.reason == output.diagnostic.error_summary


def _geometry_fixture(path, shape_code):
    code = """
import math
import sys
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.TopoDS import TopoDS_Compound

Interface_Static.SetCVal_s('write.step.unit', 'MM')
""" + shape_code + """
writer = STEPControl_Writer()
writer.Transfer(part, STEPControl_AsIs)
writer.Write(sys.argv[1])
"""
    subprocess.run([sys.executable, "-c", code, str(path)], check=True, timeout=30, capture_output=True)


def test_shallow_blind_floor_and_stepped_ledge_preserve_exact_cap(tmp_path):
    step = tmp_path / "shallow_stepped.step"
    _geometry_fixture(step, """
base = BRepPrimAPI_MakeBox(30., 30., 10.0499).Shape()
upper = BRepPrimAPI_MakeBox(gp_Pnt(5., 5., 10.0499), 20., 20., 0.0005).Shape()
top = BRepAlgoAPI_Fuse(base, upper).Shape()
bore = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(15., 15., 10.0499), gp_Dir(0., 0., 1.)), 2., 1.).Shape()
part = BRepAlgoAPI_Cut(top, bore).Shape()
""")
    result = run_worker_b(step, deterministic=True)
    assert result.diagnostic.status == "ok", result.diagnostic.error_summary
    supp = result.payload_b.supplement
    assert supp.external_top_cap_z_mm == pytest.approx(10.0504, abs=1e-12)
    assert supp.external_cap_thickness_mm == pytest.approx(10.0504, abs=1e-12)
    internal = [plane for plane in supp.interior_z_planes if abs(plane.z_mm - 10.0499) < 1e-10]
    assert sum(plane.face_count for plane in internal) == 2
    assert any(plane.area_mm2 % 1 > 0 for plane in internal)


@pytest.mark.parametrize("angle", [360, 356, 359.95])
def test_outer_cylinder_raw_observation_and_full_coverage(tmp_path, angle):
    step = tmp_path / "cylinder.step"
    _geometry_fixture(step, f"""
part = BRepPrimAPI_MakeCylinder(5.123456789, 10.123456789, math.radians({angle})).Shape()
""")
    result = run_worker_b(step, deterministic=True)
    assert result.diagnostic.status == "ok", result.diagnostic.error_summary
    supp = result.payload_b.supplement
    assert len(supp.outer_cylinders) == 1
    cylinder = supp.outer_cylinders[0]
    assert cylinder.diameter_mm == pytest.approx(10.246913578, abs=1e-11)
    assert cylinder.angular_coverage_deg == pytest.approx(angle, abs=1e-8)
    assert cylinder.is_full_360 is (angle == 360)
    assert cylinder.matches_external_caps
    assert cylinder.continuous_cap_to_cap is (angle == 360)
    assert cylinder.z_max_mm == pytest.approx(10.123456789, abs=1e-11)
    assert supp.unique_edge_count < result.payload_b.inspection["edge_count"]


def test_wireframe_with_units_is_unsupported(tmp_path):
    step = tmp_path / "wire.step"
    _geometry_fixture(step, """
part = BRepBuilderAPI_MakePolygon(gp_Pnt(0, 0, 0), gp_Pnt(1, 0, 0), gp_Pnt(1, 1, 0)).Wire()
""")
    for run in (run_worker_a, run_worker_b):
        result = run(step, deterministic=True)
        assert result.diagnostic.status == "unsupported", result.diagnostic.error_summary


def test_phase_two_tied_assignment_contract():
    # The two bijections have equal XY cost. Evaluate tolerance outcomes on both,
    # including the assignment that fails the diameter constraints.
    cost = math.sqrt(2)
    distances = ((cost, cost), (cost, cost))
    assignments = ((0, 1), (1, 0))
    totals = [sum(distances[i][j] for i, j in enumerate(a)) for a in assignments]
    assert all(total <= min(totals) + TIE_EPS_MM for total in totals)
    expected_diameters = (5, 6)
    actual_diameters = (5, 6)
    outcomes = [all(abs(expected_diameters[i] - actual_diameters[j]) <= TIE_EPS_MM
                    for i, j in enumerate(a)) for a in assignments]
    assert outcomes == [True, False]
    outcomes = [all(abs(expected_diameters[i] - actual_diameters[j]) <= 1 + TIE_EPS_MM
                    for i, j in enumerate(a)) for a in assignments]
    assert outcomes == [True, True]
    design = (Path(__file__).parents[1] / "docs/design-v0.1.md").read_text(encoding="utf-8")
    assert "All tied optimal assignments pass → **PASS**" in design
    assert "Tied optimal assignments disagree → **UNSUPPORTED**" in design and "REJ-AMBIG" in design


@pytest.mark.parametrize("staggered", [False, True])
def test_reject_staggered_half_cylinders_as_full_360(tmp_path, staggered):
    step = tmp_path / "two_halves.step"
    _geometry_fixture(step, f"""
staggered = {staggered}
low_axis = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))
high_axis = gp_Ax2(gp_Pnt(0, 0, 5 if staggered else 0), gp_Dir(0, 0, 1), gp_Dir(-1, 0, 0))
height = 5 if staggered else 10
a = BRepPrimAPI_MakeCylinder(low_axis, 10, height, math.pi).Shape()
b = BRepPrimAPI_MakeCylinder(high_axis, 10, height, math.pi).Shape()
if staggered:
    part = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(part)
    builder.Add(part, a)
    builder.Add(part, b)
else:
    part = BRepAlgoAPI_Fuse(a, b).Shape()
""")
    result = run_worker_b(step, deterministic=True)
    assert result.diagnostic.status == "ok", result.diagnostic.error_summary
    cylinders = result.payload_b.supplement.outer_cylinders
    assert len(cylinders) == 1
    cylinder = cylinders[0]
    assert cylinder.face_count == 2
    assert cylinder.angular_coverage_deg == pytest.approx(180 if staggered else 360)
    assert cylinder.is_full_360 is not staggered
    assert cylinder.continuous_cap_to_cap is not staggered


def test_worker_b_raw_holes_preserve_8p050004_without_5_decimal_rounding(tmp_path):
    step = tmp_path / "raw_hole.step"
    _geometry_fixture(step, """
box = BRepPrimAPI_MakeBox(40, 40, 10).Shape()
bore = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0, 0, 1)), 4.025002, 12).Shape()
part = BRepAlgoAPI_Cut(box, bore).Shape()
""")
    result = run_worker_b(step, deterministic=True)
    assert result.diagnostic.status == "ok", result.diagnostic.error_summary
    assert result.payload_b.inspection["holes"][0]["diameter_mm"] == 8.05
    hole, = result.payload_b.supplement.raw_holes
    assert hole.diameter_mm == pytest.approx(8.050004, abs=1e-7)
    assert hole.center_xy_mm == pytest.approx((20, 20))
    assert hole.depth_mm == pytest.approx(10)
    assert hole.continuous_axial_wall and hole.is_full_360 and hole.kind == "through" and hole.opening is None


def test_measured_tilted_axis_0p001_0_1_is_rejected_as_non_z(tmp_path, capsys):
    from test_cli_skeleton import _write_valid_spec

    from cad_witness.cli import main
    assert not is_measured_z_axis((0.001, 0, 1))
    assert is_measured_z_axis((0, 0, 5))
    assert is_measured_z_axis((0, 0, -1))

    step, spec = tmp_path / "tilted_cylinder.step", tmp_path / "spec.json"
    _geometry_fixture(step, """
box = BRepPrimAPI_MakeBox(50, 40, 10).Shape()
axis = gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0.001, 0, 1))
bore = BRepPrimAPI_MakeCylinder(axis, 3, 12).Shape()
part = BRepAlgoAPI_Cut(box, bore).Shape()
""")
    _write_valid_spec(spec)
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert "Measured cylindrical axis exceeds" in report["summary_text"]
    supplement = report["worker_diagnostics"]["worker_b"]["observation"]["supplement"]
    assert supplement["non_z_cylindrical_face_count"] == 1 and supplement["raw_holes"] == []


def test_reject_outer_cylinder_with_midspan_side_slot_inner_cutout_as_full_360(tmp_path):
    step = tmp_path / "window.step"
    _geometry_fixture(step, """
cylinder = BRepPrimAPI_MakeCylinder(50, 15).Shape()
window = BRepPrimAPI_MakeBox(gp_Pnt(-3, 45, 5), 6, 12, 5).Shape()
part = BRepAlgoAPI_Cut(cylinder, window).Shape()
""")
    result = run_worker_b(step, deterministic=True)
    assert result.diagnostic.status == "ok", result.diagnostic.error_summary
    assert result.payload_b and result.payload_b.supplement
    cylinder, = result.payload_b.supplement.outer_cylinders
    assert cylinder.face_count == 1
    assert cylinder.angular_coverage_deg == pytest.approx(360)
    assert cylinder.z_min_mm == 0 and cylinder.z_max_mm == 15
    assert cylinder.has_inner_cutout
    assert cylinder.expected_full_lateral_area_mm2 == pytest.approx(math.tau * 50 * 15)
    assert cylinder.lateral_area_mm2 < cylinder.expected_full_lateral_area_mm2 * (1 - 1e-4)
    assert not cylinder.is_full_360 and not cylinder.continuous_cap_to_cap


@pytest.mark.parametrize("bad", ["missing_raw_holes", "string_vertex_count", "boolean_vertex_count",
                                "float_vertex_count", "negative_vertex_count"])
def test_worker_b_missing_raw_holes_or_string_vertex_count_is_protocol_crash_exit_3_preserving_worker_a(
    tmp_path, capsys, monkeypatch, bad,
):
    _assert_worker_b_crash_preserves_worker_a(tmp_path, capsys, monkeypatch, bad)


def test_worker_b_unsupported_with_string_vertex_count_is_protocol_crash_exit_3_preserving_worker_a(
    tmp_path, capsys, monkeypatch,
):
    _assert_worker_b_crash_preserves_worker_a(
        tmp_path, capsys, monkeypatch, "string_vertex_count", status="unsupported",
    )


def _assert_worker_b_crash_preserves_worker_a(tmp_path, capsys, monkeypatch, bad, *, status="ok"):
    from test_cli_skeleton import _make_minimal_step, _write_valid_spec

    from cad_witness.cli import main

    spec, step = tmp_path / "spec.json", tmp_path / "part.step"
    _write_valid_spec(spec)
    _make_minimal_step(step)
    packet = _success_payload(WorkerBOutput)
    packet["status"] = status
    if bad == "missing_raw_holes":
        del packet["supplement"]["raw_holes"]
    else:
        packet["inspection"]["vertex_count"] = {
            "string_vertex_count": "72", "boolean_vertex_count": True,
            "float_vertex_count": 1.0, "negative_vertex_count": -1,
        }[bad]
    real_run = subprocess.run

    def inject_b(args, *pos, **kw):
        if args[-1] == "cad_witness.workers.worker_b":
            return subprocess.CompletedProcess(args, 0, json.dumps(packet).encode(), b"")
        return real_run(args, *pos, **kw)

    monkeypatch.setattr(runner.subprocess, "run", inject_b)
    assert main(["verify", str(step), "--spec", str(spec), "--deterministic", "--json"]) == 3
    report = json.loads(capsys.readouterr().out)
    diagnostics = report["worker_diagnostics"]
    assert report["verdict"] == "UNSUPPORTED" and report["errors"] == []
    assert diagnostics["worker_b"]["status"] == "crash"
    assert diagnostics["worker_a"]["status"] == "ok" and diagnostics["worker_a"]["observation"]["holes"] == []
