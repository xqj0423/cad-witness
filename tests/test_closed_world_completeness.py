"""Stage 2B completeness wiring: synthetic manifests, report anti-forgery, and
one real-STEP derivation-unsupported CLI case.

Most cases use synthetic manifests to stay fast; the real CLI matrix lives in
test_closed_world_misacceptance.py.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from closed_world_fixtures import generate_step
from pydantic import ValidationError
from test_closed_world_expectations import (
    _manifest,
    _obs_group,
    _plate_spec,
    _sig_cylinder,
    _sig_plane,
)
from test_report_schema import _pass_data, _valid_rect_spec

from cad_witness.completeness import evaluate_completeness
from cad_witness.constants import CheckStatus, ExitCode, Verdict
from cad_witness.engine import verify_step
from cad_witness.observations import WorkerBObservation
from cad_witness.report_schema import (
    SpecBinding,
    VerificationReport,
    WorkerDiagnostic,
    export_report_json_schema,
    serialize_report_json,
    validate_report_strict,
)
from cad_witness.spec_schema import SpecificationV01, parse_spec_bytes
from cad_witness.surface_expectations import DerivationUnsupported, derive_expected_surfaces
from cad_witness.surface_match import match_surfaces
from cad_witness.workers import runner

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def _diagnostics_ok() -> dict[str, WorkerDiagnostic]:
    return {
        "worker_b": WorkerDiagnostic(
            worker="worker_b_brep_ocp", ran=True, status="ok", exit_code=0, timed_out=False,
        )
    }


def _synthetic_b(manifest, *, volume: float = 57600.0, centroid=(40.0, 30.0, 6.0)) -> WorkerBObservation:
    return WorkerBObservation.model_validate({
        "inspection": {
            "solid_count": 1, "shell_count": 1, "face_count": manifest.face_count,
            "edge_count": 12, "vertex_count": 8, "topology_valid": True,
            "volume_mm3": volume, "centroid_mm": list(centroid),
            "bbox_mm": {"min_mm": [0.0, 0.0, 0.0], "max_mm": [80.0, 60.0, 12.0], "size_mm": [80.0, 60.0, 12.0]},
            "holes": [],
        },
        "supplement": {
            "solid_shell_count": 1, "free_shell_count": 0, "free_face_count": 0,
            "solid_shells_closed": True, "free_shells_closed": True, "all_shells_closed": True,
            "unique_edge_count": 12, "non_z_cylindrical_face_count": 0, "raw_holes": [],
            "exact_bbox_min_mm": [0.0, 0.0, 0.0], "exact_bbox_max_mm": [80.0, 60.0, 12.0],
            "external_bottom_cap_z_mm": 0.0, "external_top_cap_z_mm": 12.0,
            "external_cap_thickness_mm": 12.0,
            "surface_manifest": manifest.model_dump(mode="json"),
        },
    })


def _closed(spec: SpecificationV01) -> SpecificationV01:
    return spec.model_copy(update={"completeness": "closed"})


def test_ambiguous_synthetic_manifest_is_unsupported() -> None:
    spec = _closed(_plate_spec([
        {"id": "H1", "x_mm": 30.0, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"},
        {"id": "H2", "x_mm": 30.02, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"},
    ]))
    groups = [
        _obs_group(0, _sig_plane((0.0, 0.0, 1.0), 0.0), 4800.0),
        _obs_group(1, _sig_plane((0.0, 0.0, 1.0), 12.0), 4800.0),
        _obs_group(2, _sig_plane((1.0, 0.0, 0.0), 0.0), 720.0),
        _obs_group(3, _sig_plane((1.0, 0.0, 0.0), 80.0), 720.0),
        _obs_group(4, _sig_plane((0.0, 1.0, 0.0), 0.0), 960.0),
        _obs_group(5, _sig_plane((0.0, 1.0, 0.0), 60.0), 960.0),
        _obs_group(6, _sig_cylinder((30.01, 30.0, 0.0), 4.0), math.tau * 4.0 * 12.0),
    ]
    manifest = _manifest(groups)
    result = match_surfaces(manifest, derive_expected_surfaces(spec))
    assert result.ambiguous
    check = evaluate_completeness(spec, _synthetic_b(manifest), _diagnostics_ok())
    assert check.mode == "closed"
    assert check.status == CheckStatus.UNSUPPORTED
    assert check.ambiguous
    assert "ambiguous" in (check.reason or "") or "parameter windows" in (check.reason or "")


def test_synthetic_manifest_missing_is_unsupported() -> None:
    spec = _closed(_plate_spec())
    check = evaluate_completeness(spec, None, _diagnostics_ok())
    assert check.status == CheckStatus.UNSUPPORTED
    assert "Worker B" in (check.reason or "")


def test_flange_blind_hole_derivation_is_unsupported() -> None:
    payload = {
        "schema_version": "0.1", "part_id": "FLANGE-BLIND", "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed", "datum_name": "flange_center_bottom_z",
            "origin_mm": [0.0, 0.0, 0.0], "x_axis": [1.0, 0.0, 0.0],
            "y_axis": [0.0, 1.0, 0.0], "z_axis": [0.0, 0.0, 1.0],
        },
        "part_type": "circular_flange",
        "dimensions": {
            "outer_diameter_mm": 100.0, "thickness_mm": 15.0, "center_xy_mm": [0.0, 0.0],
            "z_min_mm": 0.0,
            "tolerances": {"outer_diameter_mm": 0.05, "thickness_mm": 0.05, "center_xy_mm": 0.05},
        },
        "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05, "depth_mm": 0.05},
        "holes": [{
            "id": "H1", "x_mm": 25.0, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 8.0,
            "kind": "blind", "depth_mm": 5.0, "opening": "+Z",
        }],
        "completeness": "closed",
    }
    spec = parse_spec_bytes(json.dumps(payload).encode())
    with pytest.raises(DerivationUnsupported, match="through holes only"):
        derive_expected_surfaces(spec)


def _forged_closed_pass_data() -> dict:
    data = _pass_data()
    data["checks"]["completeness"] = {
        "status": "pass", "mode": "closed", "reason": "forged completeness pass",
        "observation_source": "worker_b_brep_ocp",
        "source_limitation": "Completeness is single-source: Worker B (brep-witness-bench / cadquery-ocp) only.",
        "unaccounted_groups": [], "unaccounted_area_mm2": 0.0, "gate_mm2": 0.5,
        "threshold_abs_mm2": 0.5, "threshold_rel": 1e-4,
        "tiny_face_count": 0, "tiny_face_total_area_mm2": 0.0,
        "tiny_face_limit": 8, "tiny_face_area_limit_mm2": 0.1,
        "deficit_area_mm2": 0.0, "deficit_evidence": [], "ambiguous": [],
        "intervals": [
            {"name": "volume", "actual": 100.0, "expected_low": 90.0, "expected_high": 110.0,
             "guard_mm": 1e-3, "outside_amount": 0.0, "status": "pass"},
            {"name": "total_area", "actual": 500.0, "expected_low": 450.0, "expected_high": 550.0,
             "guard_mm": 1e-3, "outside_amount": 0.0, "status": "pass"},
            {"name": "centroid_x", "actual": 40.0, "expected_low": 39.9, "expected_high": 40.1,
             "guard_mm": 1e-9, "outside_amount": 0.0, "status": "pass"},
            {"name": "centroid_y", "actual": 30.0, "expected_low": 29.9, "expected_high": 30.1,
             "guard_mm": 1e-9, "outside_amount": 0.0, "status": "pass"},
        ],
    }
    return data


def _closed_rect_binding() -> SpecBinding:
    data = _valid_rect_spec()
    data["holes"] = []
    data["completeness"] = "closed"
    return SpecBinding(
        spec=SpecificationV01.model_validate(data), spec_sha256="b" * 64, spec_file="spec.json",
    )


def test_forged_closed_completeness_pass_rejected_by_strict_binding() -> None:
    data = _forged_closed_pass_data()
    binding = _closed_rect_binding()
    # Self-consistent fake evidence passes local structural validation...
    report = VerificationReport.model_validate(data)
    # ...but strict revalidation recomputes completeness from the bound spec and
    # raw Worker B observation, where no surface manifest exists.
    with pytest.raises(ValueError, match="completeness evidence or verdict contradicts"):
        validate_report_strict(report, spec_binding=binding)
    with pytest.raises(ValueError, match="completeness evidence or verdict contradicts"):
        serialize_report_json(report, spec_binding=binding)


@pytest.mark.parametrize("case", ["status_pass_interval_fail", "over_gate_pass", "open_with_evidence"])
def test_inconsistent_completeness_evidence_rejected_locally(case: str) -> None:
    data = _forged_closed_pass_data()
    comp = data["checks"]["completeness"]
    if case == "status_pass_interval_fail":
        comp["intervals"][0]["status"] = "fail"
        comp["intervals"][0]["outside_amount"] = 20.0
    elif case == "over_gate_pass":
        comp["unaccounted_area_mm2"] = 1.0
        comp["unaccounted_groups"] = [{
            "group_index": 9, "surface_type": "plane", "area_mm2": 1.0,
            "centroid_mm": [1.0, 1.0, 1.0], "bbox_min_mm": [0.0, 0.0, 0.0],
            "bbox_max_mm": [1.0, 1.0, 1.0],
        }]
    else:
        comp.update(mode="open", status="not_verified")
        comp["unaccounted_groups"] = [{
            "group_index": 9, "surface_type": "plane", "area_mm2": 1.0,
            "centroid_mm": [1.0, 1.0, 1.0], "bbox_min_mm": [0.0, 0.0, 0.0],
            "bbox_max_mm": [1.0, 1.0, 1.0],
        }]
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)
    if case != "over_gate_pass":
        import jsonschema

        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(data, export_report_json_schema())


def _write_flange_blind_step(path: Path) -> None:
    code = (
        "import sys\n"
        "from OCP.Interface import Interface_Static\n"
        "Interface_Static.SetCVal_s('write.step.unit', 'MM')\n"
        "from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder\n"
        "from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut\n"
        "from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir\n"
        "from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs\n"
        "disk = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 50.0, 15.0).Shape()\n"
        "hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(25.0, 0, 10.0), gp_Dir(0, 0, 1)), 4.0, 6.0).Shape()\n"
        "part = BRepAlgoAPI_Cut(disk, hole).Shape()\n"
        "w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])\n"
    )
    proc = subprocess.run([PY, "-c", code, str(path)], capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr[-800:]


def test_closed_flange_blind_cli_is_unsupported_with_passing_base_checks(tmp_path: Path) -> None:
    step = tmp_path / "flange_blind.step"
    _write_flange_blind_step(step)
    spec = tmp_path / "flange_blind.spec.json"
    spec.write_text(json.dumps({
        "schema_version": "0.1", "part_id": "FLANGE-BLIND", "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed", "datum_name": "flange_center_bottom_z",
            "origin_mm": [0.0, 0.0, 0.0], "x_axis": [1.0, 0.0, 0.0],
            "y_axis": [0.0, 1.0, 0.0], "z_axis": [0.0, 0.0, 1.0],
        },
        "part_type": "circular_flange",
        "dimensions": {
            "outer_diameter_mm": 100.0, "thickness_mm": 15.0, "center_xy_mm": [0.0, 0.0],
            "z_min_mm": 0.0,
            "tolerances": {"outer_diameter_mm": 0.05, "thickness_mm": 0.05, "center_xy_mm": 0.05},
        },
        "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05, "depth_mm": 0.05},
        "holes": [{
            "id": "H1", "x_mm": 25.0, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 8.0,
            "kind": "blind", "depth_mm": 5.0, "opening": "+Z",
        }],
        "completeness": "closed",
        "topology": {"solid_count": 1, "require_closed_shell": True},
    }), encoding="utf-8")
    proc = subprocess.run(
        [PY, "-m", "cad_witness.cli", "verify", str(step), "--spec", str(spec), "--json", "--deterministic"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.stdout, proc.stderr[-800:]
    payload = json.loads(proc.stdout)
    assert proc.returncode == payload["exit_code"] == 3
    assert payload["verdict"] == "UNSUPPORTED"
    checks = {name: check["status"] for name, check in payload["checks"].items()}
    assert all(status == "pass" for name, status in checks.items() if name != "completeness")
    assert checks["completeness"] == "unsupported"
    assert "derivation is unsupported" in payload["checks"]["completeness"]["reason"]


@pytest.mark.parametrize(("step_rel", "spec_rel", "verdict", "completeness_status"), [
    ("examples/flange_100x15_6h/flange_100x15_6h.step",
     "examples/flange_100x15_6h/flange_100x15_6h.spec.json", "PASS", "not_verified"),
    ("examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step",
     "examples/plate_80x60x12_mixed/plate_80x60x12_mixed.spec.json", "PASS", "not_verified"),
    ("examples/flange_100x15_6h/flange_100x15_6h.step",
     "examples/flange_100x15_6h/flange_100x15_6h.closed.spec.json", "PASS", "pass"),
])
def test_examples_open_default_unchanged_and_closed_flange_passes(
    step_rel: str, spec_rel: str, verdict: str, completeness_status: str,
) -> None:
    proc = subprocess.run(
        [PY, "-m", "cad_witness.cli", "verify", str(ROOT / step_rel), "--spec", str(ROOT / spec_rel),
         "--json", "--deterministic"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.stdout, proc.stderr[-800:]
    payload = json.loads(proc.stdout)
    assert proc.returncode == payload["exit_code"] == 0
    assert payload["verdict"] == verdict
    assert payload["checks"]["completeness"]["status"] == completeness_status
    base = {name: check["status"] for name, check in payload["checks"].items() if name != "completeness"}
    assert set(base.values()) == {"pass"}


def test_face_scan_fault_preserves_base_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    example = ROOT / "examples" / "flange_100x15_6h"
    step = example / "flange_100x15_6h.step"
    open_spec = example / "flange_100x15_6h.spec.json"
    closed_spec = example / "flange_100x15_6h.closed.spec.json"
    baseline = verify_step(step, open_spec, deterministic=True)
    base_checks = baseline.checks.model_dump(exclude={"completeness"})
    assert (baseline.verdict, baseline.exit_code) == (Verdict.PASS, ExitCode.PASS)
    assert len(base_checks) == 5
    assert all(check["status"] == CheckStatus.PASS for check in base_checks.values())

    run = subprocess.run
    fault_script = """
from cad_witness.workers import face_scan, worker_b

def fail_scan(shape):
    raise RuntimeError("injected face_scan failure")

face_scan.scan_faces = fail_scan
raise SystemExit(worker_b.main())
"""

    def run_with_scan_fault(args, **kwargs):
        if args[1:] == ["-m", "cad_witness.workers.worker_b"]:
            args = [args[0], "-c", fault_script]
        return run(args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", run_with_scan_fault)
    fault_open = verify_step(step, open_spec, deterministic=True)
    fault_closed = verify_step(step, closed_spec, deterministic=True)
    worker = baseline.worker_diagnostics["worker_b"]
    expected_observation = worker.observation
    assert expected_observation["supplement"]["surface_manifest"] is not None
    for report in (fault_open, fault_closed):
        worker = report.worker_diagnostics["worker_b"]
        assert worker.status == "ok"
        supplement = worker.observation["supplement"]
        assert supplement["surface_manifest"] is None
        assert supplement == (expected_observation["supplement"] | {"surface_manifest": None})
        assert report.checks.model_dump(exclude={"completeness"}) == base_checks
    assert fault_open.checks.completeness.status == CheckStatus.NOT_VERIFIED
    assert (fault_open.verdict, fault_open.exit_code) == (baseline.verdict, baseline.exit_code)
    assert fault_closed.checks.completeness.status == CheckStatus.UNSUPPORTED
    assert "requires the Worker B surface manifest" in fault_closed.checks.completeness.reason
    assert (fault_closed.verdict, fault_closed.exit_code) == (Verdict.UNSUPPORTED, ExitCode.UNSUPPORTED)


@pytest.mark.parametrize(("tilt_deg", "completeness_status", "verdict"), [
    (-0.05, CheckStatus.PASS, Verdict.UNSUPPORTED),
    (-0.2, CheckStatus.FAIL, Verdict.FAIL),
])
def test_closed_through_hole_axis_window(
    tmp_path: Path, tilt_deg: float, completeness_status: CheckStatus, verdict: Verdict,
) -> None:
    step = tmp_path / "tilted.step"
    generate_step("tilted_cyl_hole", step, tilt_deg=tilt_deg)
    spec_data = _plate_spec([
        {"id": "H1", "x_mm": 24.0, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 10.0, "kind": "through"},
    ]).model_dump(exclude_none=True)
    spec_data["dimensions"].update(length_x_mm=60.0, thickness_mm=10.0)
    spec_data["hole_tolerances"]["angle_deg"] = 0.1
    spec_data["completeness"] = "closed"
    spec = tmp_path / "tilted.spec.json"
    spec.write_text(json.dumps(spec_data), encoding="utf-8")

    report = verify_step(step, spec, deterministic=True)
    check = report.checks.completeness
    assert report.checks.hole_positions.status == CheckStatus.UNSUPPORTED
    assert check.status == completeness_status
    assert report.verdict == verdict
    cylinders = [group for group in check.unaccounted_groups if group.surface_type == "cylinder"]
    if completeness_status == CheckStatus.PASS:
        assert not cylinders
    else:
        assert len(cylinders) == 1
        assert check.unaccounted_area_mm2 > check.gate_mm2
