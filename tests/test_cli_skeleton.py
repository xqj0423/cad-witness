"""CLI skeleton integration tests (exit codes, deterministic JSON, batch mode)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from threading import Barrier, Event

import pytest

from cad_witness import cli, engine
from cad_witness.cli import main


def _write_valid_spec(path: Path) -> None:
    spec = {
        "schema_version": "0.1",
        "part_id": "CLI-TEST-01",
        "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed",
            "datum_name": "plate_min_corner_bottom_z",
            "origin_mm": [0.0, 0.0, 0.0],
            "x_axis": [1.0, 0.0, 0.0],
            "y_axis": [0.0, 1.0, 0.0],
            "z_axis": [0.0, 0.0, 1.0],
        },
        "part_type": "rectangular_plate",
        "dimensions": {
            "length_x_mm": 50.0,
            "width_y_mm": 40.0,
            "thickness_mm": 10.0,
            "bbox_min_mm": [0.0, 0.0, 0.0],
            "tolerances": {"envelope_mm": 0.05, "thickness_mm": 0.05},
        },
        "holes": [],
    }
    path.write_text(json.dumps(spec), encoding="utf-8")


def _make_minimal_step(step_path: Path) -> None:
    code = (
        "import sys\n"
        "from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox\n"
        "from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs\n"
        "from OCP.Interface import Interface_Static\n"
        "Interface_Static.SetCVal_s('write.step.unit', 'MM')\n"
        "w = STEPControl_Writer()\n"
        "w.Transfer(BRepPrimAPI_MakeBox(50.0, 40.0, 10.0).Shape(), STEPControl_AsIs)\n"
        "w.Write(sys.argv[1])\n"
    )
    subprocess.run([sys.executable, "-c", code, str(step_path)], check=True, timeout=30, capture_output=True)


def test_cli_exit_2_on_bad_unit_and_truncated_step(tmp_path: Path, capsys) -> None:
    spec_p = tmp_path / "bad_unit.json"
    spec_p.write_text(json.dumps({"schema_version": "0.1", "units": "inch"}), encoding="utf-8")
    step_p = tmp_path / "dummy.step"
    step_p.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    rc = main(["verify", str(step_p), "--spec", str(spec_p), "--json", "--deterministic"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "INPUT_ERROR"
    assert payload["exit_code"] == 2
    assert payload["checks"]["dimensions"]["status"] == "not_run"

    # Valid spec + truncated STEP -> exit 2
    valid_spec = tmp_path / "valid.json"
    _write_valid_spec(valid_spec)
    trunc_step = tmp_path / "trunc.step"
    trunc_step.write_text("ISO-10303-21;\nHEADER;\n", encoding="utf-8")
    rc2 = main(["verify", str(trunc_step), "--spec", str(valid_spec), "--json", "--deterministic"])
    assert rc2 == 2
    payload2 = json.loads(capsys.readouterr().out)
    assert payload2["errors"][0]["code"] == "STEP_TRUNCATED"


@pytest.mark.parametrize("mode", ["single", "batch", "invalid_argument"])
def test_json_stdout_is_utf8_and_matches_output_file(tmp_path, mode):
    step = tmp_path / "\u96f6\u4ef6.step"
    spec = tmp_path / "invalid.json"
    spec.write_text("{}", encoding="utf-8")
    report = tmp_path / "report.json"
    args = [str(step), "--spec", str(spec)]
    if mode == "batch":
        manifest = tmp_path / "batch.json"
        manifest.write_text(json.dumps([{"step": step.name, "spec": spec.name}]), encoding="utf-8")
        args = ["--batch", str(manifest)]
    elif mode == "invalid_argument":
        args += ["--worker-timeout", "nan"]

    proc = subprocess.run(
        [sys.executable, "-m", "cad_witness.cli", "verify", *args,
         "--json", "--deterministic", "--output", str(report)],
        capture_output=True, env={**os.environ, "PYTHONIOENCODING": "ascii"}, timeout=30,
    )
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == report.read_bytes()
    assert step.name.encode("utf-8") in proc.stdout
    assert json.loads(proc.stdout)["verdict"] == "INPUT_ERROR"


def _write_one_hole_spec(path, original_spec, *, solid_count=None):
    spec = json.loads(original_spec.read_text(encoding="utf-8"))
    spec["hole_tolerances"] = {"position_mm": 0.05, "diameter_mm": 0.05}
    spec["holes"] = [{"id": "H1", "kind": "through", "axis": "+Z", "x_mm": 20, "y_mm": 20, "diameter_mm": 8}]
    if solid_count is not None:
        spec["topology"] = {"solid_count": solid_count}
    path.write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("solid_count", [None, 1], ids=["default_one_solid", "explicit_one_solid"])
def test_cli_records_confirmed_missing_hole_on_an_unperforated_step(valid_case, tmp_path, capsys, solid_count):
    step_path, original_spec = valid_case
    spec_path = tmp_path / "with_hole.json"
    _write_one_hole_spec(spec_path, original_spec, solid_count=solid_count)

    assert main(["verify", str(step_path), "--spec", str(spec_path), "--json"]) == 1
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["dimensions"]["status"] == "pass"
    assert checks["hole_positions"]["status"] == checks["hole_diameters"]["status"] == "fail"
    position, diameter = checks["hole_positions"]["holes"][0], checks["hole_diameters"]["holes"][0]
    assert (position["hole_id"], position["issue_kind"], position["actual_xy_mm"]) == ("H1", "missing", None)
    assert diameter["hole_id"] == "H1" and diameter["actual_mm"] is None


@pytest.mark.parametrize("batch", [False, True], ids=["single", "mixed_batch"])
def test_cli_multisolid_spec_with_unperforated_single_solid_keeps_holes_unsupported(
    valid_case, tmp_path, capsys, batch,
):
    step_path, original_spec = valid_case
    multi, default = tmp_path / "multi.json", tmp_path / "default.json"
    _write_one_hole_spec(multi, original_spec, solid_count=2)
    _write_one_hole_spec(default, original_spec)
    if batch:
        manifest = tmp_path / "batch.json"
        manifest.write_text(
            json.dumps([{"step": str(step_path), "spec": spec.name} for spec in (multi, default)]),
            encoding="utf-8",
        )
        assert main(["verify", "--batch", str(manifest), "--json"]) == 1
    else:
        assert main(["verify", str(step_path), "--spec", str(multi), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    if batch:
        payload, one_solid = payload["reports"]
        assert one_solid["exit_code"] == 1
        assert one_solid["checks"]["hole_positions"]["holes"][0]["issue_kind"] == "missing"
    assert payload["exit_code"] == 1
    assert payload["checks"]["topology"]["status"] == "fail"
    for name in ("hole_positions", "hole_diameters"):
        assert payload["checks"][name]["status"] == "unsupported"
        assert payload["checks"][name]["holes"] == []
        assert "solid_count > 1" in payload["checks"][name]["reason"]


def test_cli_deterministic_byte_identical_and_batch(tmp_path: Path, capsys) -> None:
    spec_p = tmp_path / "valid.json"
    _write_valid_spec(spec_p)
    step_p = tmp_path / "plate.step"
    _make_minimal_step(step_p)

    out1 = tmp_path / "r1.json"
    out2 = tmp_path / "r2.json"
    rc1 = main(["verify", str(step_p), "--spec", str(spec_p), "--deterministic", "--output", str(out1)])
    _ = capsys.readouterr()
    rc2 = main(["verify", str(step_p), "--spec", str(spec_p), "--deterministic", "--output", str(out2)])
    _ = capsys.readouterr()

    assert rc1 == rc2 == 0
    assert out1.read_bytes() == out2.read_bytes()
    rep = json.loads(out1.read_text(encoding="utf-8"))
    assert rep["worker_diagnostics"]["worker_a"]["status"] == "ok"
    assert rep["worker_diagnostics"]["worker_b"]["status"] == "ok"
    assert rep["checks"]["topology"]["measured"]["face_count"] == 6
    assert rep["checks"]["topology"]["measured"]["edge_count"] == 12
    assert rep["checks"]["topology"]["measured"]["edge_occurrence_count"] == 24
    assert rep["dependency_versions"]["cadparts-witness"] == "0.3.0"
    assert rep["dependency_versions"]["brep-witness-bench"] == "0.3.0"

    # Batch mode
    manifest = tmp_path / "batch.json"
    manifest.write_text(
        json.dumps([{"step": "plate.step", "spec": "valid.json"}]),
        encoding="utf-8",
    )
    rc_b = main(["verify", "--batch", str(manifest), "--json", "--deterministic"])
    assert rc_b == 0
    batch_rep = json.loads(capsys.readouterr().out)
    assert batch_rep["counts"]["total"] == 1
    assert batch_rep["counts"]["passed"] == 1


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("alias", ["step", "spec", "relative", "case", "symlink", "hardlink",
                                   "manifest", "batch_step", "batch_spec"])
def test_output_refuses_input_alias_before_any_write(tmp_path, monkeypatch, capsys, alias):
    input_dir = tmp_path / "inputs"
    input_dir.mkdir()
    spec, step, manifest = (input_dir / name for name in ("valid.json", "plate.step", "batch.json"))
    _write_valid_spec(spec)
    step.write_bytes(b"retained STEP bytes")
    manifest.write_text('[{"step":"plate.step","spec":"valid.json"}]', encoding="utf-8")
    monkeypatch.chdir(input_dir)
    candidates = {"step": step, "spec": spec, "manifest": manifest, "relative": Path("plate.step"),
                  "case": Path("PLATE.STEP"), "batch_step": step, "batch_spec": spec}
    if alias == "case" and os.name != "nt":
        pytest.skip("Windows case-folding contract")
    if alias == "hardlink":
        candidates[alias] = tmp_path / "hardlink.step"
        os.link(step, candidates[alias])
    if alias == "symlink":
        candidates[alias] = tmp_path / "linked.step"
        try:
            candidates[alias].symlink_to(step)
        except OSError:
            if os.name != "nt":
                raise
            # Windows can grant junction creation while restricting file symlinks.
            junction = tmp_path / "input-junction"
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(input_dir)],
                           check=True, capture_output=True, timeout=10)
            candidates[alias] = junction / step.name
    out = candidates[alias]
    expected = {path: _sha(path) for path in (spec, step, manifest, out)}
    batch = alias.startswith("batch") or alias == "manifest"
    args = ["--batch", str(manifest)] if batch else [str(step), "--spec", str(spec)]
    assert main(["verify", *args, "--output", str(out)]) == 2
    assert "--output must not refer" in capsys.readouterr().err
    assert expected == {path: _sha(path) for path in expected}
    assert not list(tmp_path.rglob("*.tmp"))


def test_output_atomic_cleanup_preserves_prior_report(tmp_path, monkeypatch, capsys):
    target, spec = tmp_path / "report.json", tmp_path / "missing.json"
    target.write_bytes(b"previous report")
    before = _sha(target)

    def reject_replace(source, destination):
        assert Path(source).parent == target.parent
        assert json.loads(Path(source).read_bytes())["verdict"] == "INPUT_ERROR"
        assert destination == target
        assert _sha(target) == before
        raise PermissionError("injected failure")

    monkeypatch.setattr(cli.os, "replace", reject_replace)
    assert main(["verify", "missing.step", "--spec", str(spec), "--output", str(target)]) == 2
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert report["errors"][0]["code"] == "OUTPUT_WRITE_ERROR"
    assert "Cannot write --output report" in capture.err
    assert _sha(target) == before
    assert sorted(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("manifest", [
    '[{"step":"a.step","step":"b.step","spec":"v.json"}]',
    '{"cases":[{"step":"a.step","spec":"v.json"}],"cases":[]}',
    '[{"step":null,"spec":"v.json"}]',
    '[{"step":"a.step","spec":null}]',
])
def test_batch_rejects_duplicate_keys_and_null_paths(tmp_path, capsys, manifest):
    path = tmp_path / "batch.json"
    path.write_text(manifest, encoding="utf-8")
    assert main(["verify", "--batch", str(path), "--json"]) == 2
    capture = capsys.readouterr()
    assert "invalid batch manifest" in capture.err.lower()
    assert str(tmp_path) not in capture.err
    error = json.loads(capture.out)
    assert (error["verdict"], error["exit_code"], error["errors"][0]["code"]) == (
        "INPUT_ERROR", 2, "INVALID_BATCH_MANIFEST",
    )


@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf"])
def test_cli_rejects_nonpositive_and_nonfinite_timeouts(capsys, timeout):
    assert main(["verify", "plate.step", "--spec", "valid.json", "--worker-timeout", timeout]) == 2
    assert "must be finite and > 0" in capsys.readouterr().err


@pytest.fixture(scope="module")
def valid_case(tmp_path_factory):
    folder = tmp_path_factory.mktemp("valid_case")
    spec, step = folder / "valid.json", folder / "plate.step"
    _write_valid_spec(spec)
    _make_minimal_step(step)
    return step, spec


@pytest.mark.parametrize(("mutation", "code"), [("non-mm", "STEP_UNSUPPORTED_UNIT"),
                                                ("missing", "STEP_UNSUPPORTED_UNIT"),
                                                ("syntax", "STEP_LOAD_ERROR")])
def test_step_load_and_unit_context_fail_closed(valid_case, tmp_path, capsys, mutation, code):
    original, spec = valid_case
    text = original.read_text(encoding="ascii")
    if mutation == "syntax":
        text = text.replace("CARTESIAN_POINT(", "CARTESIAN_POINT(@", 1)
    else:
        text = re.sub(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)",
                      "SI_UNIT(.CENTI.,.METRE.)", text, count=1)
        # Add an unused millimetre entity. It must not override the representation's length unit.
        extra = "#990001=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));\n"
        text = text.replace("ENDSEC;\nEND-ISO", extra + "ENDSEC;\nEND-ISO")
        if mutation == "missing":
            text = re.sub(r"(GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(\s*)#\d+,", r"\1", text, count=1)
    step = tmp_path / "modified.step"
    step.write_text(text, encoding="ascii")
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 2
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert code in {row["code"] for row in report["errors"]}
    assert all(c["status"] == "not_run" for c in report["checks"].values())
    assert all(d["observation"] is None for d in report["worker_diagnostics"].values())
    assert str(tmp_path) not in capture.out + capture.err


def test_worker_b_supplement_error_is_unsupported_and_a_observation_survives(valid_case, monkeypatch, capsys):
    step, spec = valid_case
    monkeypatch.setenv("CAD_WITNESS_TEST_FAULT_B", "supplement")
    args = ["verify", str(step), "--spec", str(spec), "--deterministic"]
    assert main([*args, "--json"]) == 3
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert report["worker_diagnostics"]["worker_b"]["status"] == "error"
    assert report["worker_diagnostics"]["worker_b"]["exit_code"] == 0
    assert report["worker_diagnostics"]["worker_a"]["observation"]["outline"]["planes_z"] == [0, 10]
    assert all(
        c["status"] == "unsupported"
        for name, c in report["checks"].items()
        if name != "completeness"
    )
    assert report["checks"]["completeness"]["status"] == "not_verified"
    assert main(args) == 3
    console = capsys.readouterr()
    assert "during Worker B supplement" in console.out
    assert str(step.parent) not in capture.out + capture.err + console.out + console.err


def test_worker_a_crash_preserves_b_measurements(valid_case, monkeypatch, capsys):
    step, spec = valid_case
    monkeypatch.setenv("CAD_WITNESS_TEST_FAULT_A", "crash")
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["worker_diagnostics"]["worker_b"]["status"] == "ok"
    failure = report["worker_diagnostics"]["worker_a"]
    assert (failure["status"], failure["exit_code"], failure["timed_out"]) == ("crash", 17, False)
    assert len(failure["stderr_sha256"]) == 64
    assert report["checks"]["topology"]["measured"]["edge_count"] == 12


def test_single_verify_dispatches_both_workers_concurrently(valid_case, monkeypatch, capsys):
    step, spec = valid_case
    barrier = Barrier(2)
    run_a, run_b = engine.run_worker_a, engine.run_worker_b

    def start_a(path, **kwargs):
        barrier.wait(timeout=10)
        return run_a(path, **kwargs)

    def start_b(path, **kwargs):
        barrier.wait(timeout=10)
        return run_b(path, **kwargs)

    monkeypatch.setattr(engine, "run_worker_a", start_a)
    monkeypatch.setattr(engine, "run_worker_b", start_b)
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [report["worker_diagnostics"][w]["status"] for w in ("worker_a", "worker_b")] == ["ok", "ok"]


def test_real_step_change_between_worker_reads_is_unsupported(valid_case, tmp_path, monkeypatch, capsys):
    source, spec = valid_case
    step = tmp_path / "mutable.step"
    raw = source.read_bytes()
    step.write_bytes(raw)
    run_a, run_b = engine.run_worker_a, engine.run_worker_b
    a_finished = Event()

    def run_a_then_signal(path, **kwargs):
        try:
            return run_a(path, **kwargs)
        finally:
            a_finished.set()

    def replace_step_before_b(path, **kwargs):
        # Force a real difference between the two child snapshots even when
        # the independent subprocesses are launched concurrently.
        assert a_finished.wait(timeout=30)
        path.write_bytes(raw.replace(b"HEADER;", b"HEADER;\n/* changed after Worker A */", 1))
        return run_b(path, **kwargs)

    monkeypatch.setattr(engine, "run_worker_a", run_a_then_signal)
    monkeypatch.setattr(engine, "run_worker_b", replace_step_before_b)
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 3
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert "SHA-256 mismatch (TOCTOU)" in report["summary_text"]
    a, b = (report["worker_diagnostics"][w] for w in ("worker_a", "worker_b"))
    assert a["observed_step_sha256"] == report["inputs"]["step_sha256"]
    assert b["observed_step_sha256"] == _sha(step) != a["observed_step_sha256"]
    assert (a["status"], b["status"]) == ("ok", "ok")


def test_valid_empty_part_21_transfer_is_unsupported(valid_case, tmp_path, capsys):
    original, spec = valid_case
    empty = tmp_path / "empty-transfer.step"
    header, _ = original.read_text(encoding="ascii").split("\nDATA;", 1)
    # A syntactically valid entity can still leave the STEP document without shape roots.
    data = "\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\nEND-ISO-10303-21;\n"
    empty.write_text(header + data, encoding="ascii")
    assert main(["verify", str(empty), "--spec", str(spec), "--json", "--deterministic"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert {diag["status"] for diag in report["worker_diagnostics"].values()} == {"unsupported"}
    assert report["errors"] == []


@pytest.mark.parametrize("arguments", [[], ["--spec"], ["--worker-timeout", "abc"], ["--worker-timeout", "nan"]])
def test_cli_argument_failures_emit_json_to_stdout_and_output(tmp_path, capsys, arguments):
    out = tmp_path / "error.json"
    assert main(["verify", "part.step", *arguments, "--json", "--output", str(out)]) == 2
    capture = capsys.readouterr()
    assert out.read_text() == capture.out
    error = json.loads(capture.out)
    assert error["verdict"] == "INPUT_ERROR" and error["exit_code"] == 2 and error["errors"]


@pytest.mark.parametrize("batch", [False, True])
def test_collision_emits_machine_readable_error_and_preserves_sha(tmp_path, capsys, batch):
    step, spec = tmp_path / "part.step", tmp_path / "valid.json"
    step.write_text("not changed")
    _write_valid_spec(spec)
    before = _sha(step)
    manifest = tmp_path / "batch.json"
    manifest.write_text('[{"step":"part.step","spec":"valid.json"}]')
    args = ["--batch", str(manifest)] if batch else [str(step), "--spec", str(spec)]
    assert main(["verify", *args, "--output", str(step), "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["errors"][0]["code"] == "OUTPUT_INPUT_COLLISION"
    assert _sha(step) == before


def test_invalid_batch_with_output_preserves_machine_readable_error(tmp_path, capsys):
    manifest = tmp_path / "batch.json"
    manifest.write_text('[{"step":null,"spec":"valid.json"}]')
    out = tmp_path / "error.json"
    assert main(["verify", "--batch", str(manifest), "--output", str(out)]) == 2
    assert json.loads(capsys.readouterr().out) == json.loads(out.read_bytes())
    assert json.loads(out.read_bytes())["errors"][0]["code"] == "INVALID_BATCH_MANIFEST"


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("destination", ["directory", "blocked_parent"])
def test_unwritable_output_is_input_error(valid_case, tmp_path, capsys, batch, destination):
    step, spec = valid_case
    if destination == "directory":
        output = tmp_path / "report.json"
        output.mkdir()
    else:
        occupied = tmp_path / "occupied"
        occupied.write_bytes(b"keep this file")
        output = occupied / "report.json"
    args = [str(step), "--spec", str(spec)]
    if batch:
        manifest = tmp_path / "batch.json"
        manifest.write_text(json.dumps([{"step": str(step), "spec": str(spec)}]), encoding="utf-8")
        args = ["--batch", str(manifest)]
    before = sorted(tmp_path.iterdir())

    assert main(["verify", *args, "--output", str(output), "--json"]) == 2
    capture = capsys.readouterr()
    report = json.loads(capture.out)
    assert (report["verdict"], report["exit_code"], report["errors"][0]["code"]) == (
        "INPUT_ERROR", 2, "OUTPUT_WRITE_ERROR",
    )
    assert "Traceback" not in capture.err
    assert sorted(tmp_path.iterdir()) == before
    if destination == "directory":
        assert output.is_dir() and not list(output.iterdir())
    else:
        assert occupied.read_bytes() == b"keep this file"


def test_bad_yaml_key_emits_input_error(tmp_path, capsys):
    spec = tmp_path / "invalid.yaml"
    spec.write_text("{[a, b]: 1}")
    assert main(["verify", str(tmp_path / "ignored.step"), "--spec", str(spec), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "SPEC_PARSE_ERROR"


def test_explicitly_tilted_spec_vector_reports_input_error(valid_case, tmp_path, capsys):
    step, original = valid_case
    data = json.loads(original.read_bytes())
    data["holes"] = [{
        "id": "H1", "x_mm": 10, "y_mm": 10, "axis": [0.001, 0, 1], "diameter_mm": 5,
        "kind": "through", "position_tolerance_mm": 0.05, "diameter_tolerance_mm": 0.05,
    }]
    spec = tmp_path / "tilted.json"
    spec.write_text(json.dumps(data))
    assert main(["verify", str(step), "--spec", str(spec), "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["errors"][0]["field"] == "holes.0.axis"


def test_batch_single_item_exception_does_not_crash_other_items(valid_case, tmp_path, monkeypatch, capsys):
    step, spec = valid_case
    bad_step = tmp_path / "raise-in-engine.step"
    bad_step.write_bytes(step.read_bytes())
    manifest = tmp_path / "cases.json"
    manifest.write_text(json.dumps([{"step": str(bad_step), "spec": str(spec)},
                                    {"step": str(step), "spec": str(spec)}]))
    real_verify = cli.verify_step

    def verify_with_injected_failure(path, *args, **kwargs):
        if path == bad_step:
            raise RuntimeError(f"Native error at {bad_step}")
        return real_verify(path, *args, **kwargs)

    monkeypatch.setattr(cli, "verify_step", verify_with_injected_failure)
    assert main(["verify", "--batch", str(manifest), "--deterministic", "--json"]) == 4
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert [child["verdict"] for child in report["reports"]] == ["INTERNAL_ERROR", "PASS"]
    assert [child["exit_code"] for child in report["reports"]] == [4, 0]
    assert str(tmp_path) not in raw



def test_unparsed_huge_int_batch_manifest_refuses_overwriting_existing_output_and_preserves_sha(tmp_path, capsys):
    output = tmp_path / "dummy-input.step"
    output.write_bytes(b"isolated dummy input")
    before = _sha(output)
    manifest = tmp_path / "batch.json"
    manifest.write_text('[{"huge":' + "9" * 5000 + ',"step":"dummy-input.step","spec":"dummy-spec.json"}]')
    assert main(["verify", "--batch", str(manifest), "--output", str(output), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "INVALID_BATCH_MANIFEST"
    assert _sha(output) == before


def test_batch_case1_huge_int_spec_yields_2_and_0_preserving_both_json_reports(valid_case, tmp_path, capsys):
    step, valid = valid_case
    bad = tmp_path / "huge.json"
    bad.write_text('{"value":' + "9" * 5000 + "}")
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([{"step": str(step), "spec": str(spec)} for spec in (bad, valid)]))
    assert main(["verify", "--batch", str(manifest), "--deterministic", "--json"]) == 2
    reports = json.loads(capsys.readouterr().out)["reports"]
    assert [child["exit_code"] for child in reports] == [2, 0]
    assert reports[0]["errors"][0]["code"] == "SPEC_PARSE_ERROR"


def test_cli_json_with_missing_output_value_emits_structured_input_error(tmp_path, capsys):
    untouched = tmp_path / "unrelated.json"
    untouched.write_bytes(b"dummy report")
    before = _sha(untouched)
    assert main(["verify", "a.step", "--spec", "b.json", "--json", "--output"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "INPUT_ERROR" and report["exit_code"] == 2
    assert report["errors"][0]["code"] == "INVALID_CLI_ARGUMENTS"
    assert _sha(untouched) == before


def test_engine_rejects_loaded_binding_from_another_spec_path_with_same_basename(tmp_path):
    from cad_witness.engine import load_spec_binding, verify_step

    original = tmp_path / "spec.json"
    _write_valid_spec(original)
    other = tmp_path / "other" / original.name
    other.parent.mkdir()
    other.write_bytes(original.read_bytes())
    report = verify_step(tmp_path / "unread.step", other, spec_binding=load_spec_binding(original))
    assert report.exit_code == 2 and report.errors[0].code == "SPEC_BINDING_PATH_MISMATCH"
    assert all(not worker.ran for worker in report.worker_diagnostics.values())


@pytest.mark.parametrize("part_id", ["A", "B", "A/B", "A / B"])
def test_valid_short_part_ids_a_and_b_are_not_redacted_and_bind_cleanly(valid_case, tmp_path, capsys, part_id):
    step, valid = valid_case
    packet = json.loads(valid.read_bytes())
    packet["part_id"] = part_id
    spec = tmp_path / "part.json"
    spec.write_text(json.dumps(packet))
    assert main(["verify", str(step), "--spec", str(spec), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["inputs"]["part_id"] == part_id


def test_batch_case1_deep_json_recursion_error_yields_2_and_0_preserving_both_json_reports(
    valid_case, tmp_path, capsys,
):
    step, valid = valid_case
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 5000 + "]" * 5000)
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([{"step": str(step), "spec": str(path)} for path in (deep, valid)]))
    assert main(["verify", "--batch", str(manifest), "--json"]) == 2
    reports = json.loads(capsys.readouterr().out)["reports"]
    assert [case["exit_code"] for case in reports] == [2, 0]
    assert reports[0]["errors"][0] == {
        "code": "SPEC_PARSE_ERROR", "field": None, "message": "Specification exceeds maximum nesting depth",
    }


def test_batch_serialization_failure_isolated_as_internal_error(valid_case, tmp_path, monkeypatch, capsys):
    step, spec = valid_case
    bad = tmp_path / "tampered.step"
    bad.write_bytes(step.read_bytes())
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([{"step": str(path), "spec": str(spec)} for path in (bad, step)]))
    real_verify = cli.verify_step

    def corrupt_after_verification(path, *args, **kwargs):
        report = real_verify(path, *args, **kwargs)
        if path == bad:
            report.checks.hole_positions.actual_count = 99
        return report

    monkeypatch.setattr(cli, "verify_step", corrupt_after_verification)
    assert main(["verify", "--batch", str(manifest), "--json"]) == 4
    reports = json.loads(capsys.readouterr().out)["reports"]
    assert [case["exit_code"] for case in reports] == [4, 0]
    assert reports[0]["errors"][0]["code"] == "CASE_INTERNAL_ERROR"
