"""Report contract regressions using development-owned STEP fixtures."""

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from test_cli_skeleton import _make_minimal_step, _write_valid_spec
from test_phase2_engine import _hole, _spec, _step

from cad_witness.cli import main
from cad_witness.engine import load_spec_binding
from cad_witness.report_schema import BatchVerificationReport, VerificationReport, validate_report_strict

_REPORT_VALIDATOR = Draft202012Validator(json.loads(
    (Path(__file__).resolve().parents[1] / "schemas" / "report.v0.2.schema.json").read_bytes()
))


def _run_cli(*args):
    exe = Path(sys.executable).with_name("cad-witness.exe" if sys.platform == "win32" else "cad-witness")
    result = subprocess.run(
        [str(exe), "verify", *map(str, args), "--json", "--deterministic"],
        capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    return result.returncode, json.loads(result.stdout)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def plate_inputs(tmp_path_factory):
    directory = tmp_path_factory.mktemp("report-contract")
    step, valid = directory / "plate.step", directory / "valid.json"
    _make_minimal_step(step)
    _write_valid_spec(valid)
    spec = json.loads(valid.read_bytes())
    for name, change in (("bad-version", {"schema_version": "9.9"}), ("bad-unit", {"units": "inch"})):
        (directory / f"{name}.json").write_text(json.dumps(spec | change), encoding="utf-8")
    return directory, step, valid


@pytest.fixture(scope="module")
def emitted_hole_report(tmp_path_factory):
    directory = tmp_path_factory.mktemp("report-hole-contract")
    step, spec = directory / "plate.step", directory / "spec.json"
    _step(step, holes=[(20, 20, 8, None, None)])
    _spec(spec, [_hole("H1", 20, 20)], topology={"face_count": 7})
    status, report = _run_cli(step, "--spec", spec)
    assert status == report["exit_code"] == 0
    return report, load_spec_binding(spec)


def _check_item(report, check, name):
    group = report["checks"][check]
    items = group["holes"] if check in {"hole_positions", "hole_diameters"} else group["items"]
    return next(item for item in items if item.get("name", item.get("hole_id")) == name)


def test_cli_pass_schema_accepts_actual_non_engineering_null_tolerances(emitted_hole_report):
    report, binding = emitted_hole_report
    legacy = copy.deepcopy(report)
    for check, name in (
        ("topology", "closed_shell"), ("solid_validity", "closed_shell"),
        ("solid_validity", "occt_valid"), ("solid_validity", "positive_volume"),
    ):
        assert _check_item(report, check, name)["tolerance"] is None
        _check_item(legacy, check, name)["tolerance"] = 0
    for candidate in (report, legacy):
        _REPORT_VALIDATOR.validate(candidate)
        validate_report_strict(VerificationReport.model_validate(candidate), spec_binding=binding)


@pytest.mark.parametrize(("check", "name", "field", "value"), [
    ("topology", "closed_shell", "tolerance", 0.05),
    ("solid_validity", "occt_valid", "actual", False),
    ("solid_validity", "positive_volume", "actual", 0),
    ("solid_validity", "positive_volume", "tolerance", 0.05),
    ("dimensions", "length_x", "tolerance", None),
    ("topology", "solid_count", "tolerance", None),
    ("topology", "face_count", "tolerance", None),
    ("hole_positions", "H1", "position_tolerance_mm", None),
    ("hole_diameters", "H1", "tolerance_mm", None),
    ("dimensions", "length_x", "evidence_source", None),
])
def test_exported_schema_and_strict_binding_reject_invalid_pass_item(emitted_hole_report, check, name, field, value):
    original, binding = emitted_hole_report
    report = copy.deepcopy(original)
    _check_item(report, check, name)[field] = value
    assert not _REPORT_VALIDATOR.is_valid(report)
    with pytest.raises(ValueError):
        validate_report_strict(VerificationReport.model_validate(report), spec_binding=binding)


def test_dimension_cannot_borrow_the_null_tolerance_rule_for_positive_volume(emitted_hole_report):
    original, binding = emitted_hole_report
    report = copy.deepcopy(original)
    _check_item(report, "dimensions", "length_x").update(
        name="positive_volume", expected=0, actual=1, delta=1, tolerance=None,
    )
    assert not _REPORT_VALIDATOR.is_valid(report)
    with pytest.raises(ValueError):
        validate_report_strict(VerificationReport.model_validate(report), spec_binding=binding)


@pytest.mark.parametrize(("stem", "code", "field"), [
    ("bad-version", "SPEC_SCHEMA_ERROR", "schema_version"),
    ("bad-unit", "SPEC_UNSUPPORTED_UNITS", "units"),
])
def test_single_bad_spec_preserves_digests_and_exact_diagnosis(plate_inputs, stem, code, field):
    directory, step, _ = plate_inputs
    spec = directory / f"{stem}.json"
    status, report = _run_cli(step, "--spec", spec)
    assert status == 2
    _assert_input_error(report, _sha(step), _sha(spec), code)
    assert report["errors"][0]["field"] == field


def _assert_input_error(report, step_sha, spec_sha, code):
    assert report["exit_code"] == 2
    assert report["verdict"] == "INPUT_ERROR"
    assert report["errors"][0]["code"] == code
    assert (report["inputs"]["step_sha256"], report["inputs"]["spec_sha256"]) == (step_sha, spec_sha)
    assert {group["status"] for group in report["checks"].values()} == {"not_run"}
    assert all(not worker["ran"] for worker in report["worker_diagnostics"].values())
    _REPORT_VALIDATOR.validate(report)
    validate_report_strict(VerificationReport.model_validate(report))


def test_formal_mixed_batch_preserves_per_file_digests_and_isolates_spec_errors(plate_inputs):
    directory, step, valid = plate_inputs
    unreadable = directory / "step-directory.step"
    unreadable.mkdir()
    missing = directory / "missing.json"
    other_valid = directory / "step-directory-spec.json"
    other_valid.write_bytes(valid.read_bytes())
    specs = [directory / "bad-version.json", directory / "bad-unit.json", missing, other_valid, valid]
    steps = [step, step, step, unreadable, step]
    manifest = directory / "batch.json"
    manifest.write_text(json.dumps([dict(step=s.name, spec=p.name) for s, p in zip(steps, specs, strict=True)]),
                        encoding="utf-8")
    status, batch = _run_cli("--batch", manifest)
    assert status == batch["exit_code"] == 2
    assert [r["exit_code"] for r in batch["reports"]] == [2, 2, 2, 2, 0]
    for index, code in enumerate(["SPEC_SCHEMA_ERROR", "SPEC_UNSUPPORTED_UNITS", "SPEC_NOT_FOUND", "STEP_NOT_FILE"]):
        _assert_input_error(
            batch["reports"][index],
            _sha(step) if index != 3 else None,
            _sha(specs[index]) if index != 2 else None,
            code,
        )
    _REPORT_VALIDATOR.validate(batch["reports"][-1])
    validate_report_strict(BatchVerificationReport.model_validate(batch),
                           spec_bindings=[None, None, None, load_spec_binding(other_valid), load_spec_binding(valid)])


@pytest.mark.parametrize("unreadable_side", ["step", "spec"])
def test_read_permission_error_keeps_only_readable_sides_digest(plate_inputs, monkeypatch, capsys, unreadable_side):
    _, step, spec = plate_inputs
    input_path = step if unreadable_side == "step" else spec
    expected_step_sha = None if unreadable_side == "step" else _sha(step)
    expected_spec_sha = None if unreadable_side == "spec" else _sha(spec)
    read_bytes = Path.read_bytes

    def simulate_permission_error(self):
        if self == input_path:
            raise PermissionError("unreadable fixture")
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", simulate_permission_error)
    assert main(["verify", str(step), "--spec", str(spec), "--deterministic", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    code = "STEP_READ_ERROR" if unreadable_side == "step" else "SPEC_READ_ERROR"
    _assert_input_error(report, expected_step_sha, expected_spec_sha, code)


def test_rejected_spec_digest_comes_from_parsed_bytes_even_if_path_changes(plate_inputs, tmp_path, monkeypatch, capsys):
    _, step, valid = plate_inputs
    spec = tmp_path / "changing.json"
    rejected = b'{"units": "inch"}'
    replacement = valid.read_bytes()
    spec.write_bytes(rejected)
    read_bytes = Path.read_bytes

    def replace_after_read(self):
        data = read_bytes(self)
        if self == spec:
            self.write_bytes(replacement)
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    assert main(["verify", str(step), "--spec", str(spec), "--json", "--deterministic"]) == 2
    report = json.loads(capsys.readouterr().out)
    _assert_input_error(report, _sha(step), hashlib.sha256(rejected).hexdigest(), "SPEC_UNSUPPORTED_UNITS")
    assert read_bytes(spec) == replacement
