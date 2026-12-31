import itertools
import runpy
from pathlib import Path

import pytest

action = runpy.run_path(str(Path(__file__).resolve().parents[1] / ".github" / "action" / "verify.py"))
job_exit_code = action["job_exit_code"]
verify_args = action["verify_args"]
boolean_input = action["boolean_input"]


@pytest.mark.parametrize("code", [0, 1, 2, 3, 4, 7, 255])
@pytest.mark.parametrize(("fail_on_fail", "fail_on_unsupported"), list(itertools.product([False, True], repeat=2)))
def test_job_exit_code(code, fail_on_fail, fail_on_unsupported):
    expected_codes = {1: code if fail_on_fail else 0, 3: code if fail_on_unsupported else 0}
    assert job_exit_code(code, fail_on_fail=fail_on_fail, fail_on_unsupported=fail_on_unsupported) == (
        expected_codes.get(code, code)
    )


@pytest.mark.parametrize(
    ("spec", "step", "manifest"),
    [
        ("", "", ""),
        ("spec.json", "", ""),
        ("", "part.step", ""),
        ("spec.json", "", "batch.json"),
        ("", "part.step", "batch.json"),
        ("spec.json", "part.step", "batch.json"),
    ],
)
def test_invalid_input_combinations(spec, step, manifest):
    with pytest.raises(ValueError, match="Provide spec-path and step-path together"):
        verify_args(spec, step, manifest)


def test_single_input_arguments_preserve_unicode_and_spaces(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert verify_args("规格 文件.json", "样件 1.step", "") == [
        "--spec", str(tmp_path / "规格 文件.json"), str(tmp_path / "样件 1.step"),
    ]


def test_batch_input_arguments_preserve_unicode_and_spaces(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert verify_args("", "", "批次 1.json") == ["--batch", str(tmp_path / "批次 1.json")]


@pytest.mark.parametrize(("value", "expected"), [("true", True), ("TRUE", True), ("false", False)])
def test_boolean_input(value, expected, monkeypatch):
    monkeypatch.setenv("WITNESS_FAIL_ON_FAIL", value)
    assert boolean_input("WITNESS_FAIL_ON_FAIL") is expected


def test_invalid_boolean_input(monkeypatch):
    monkeypatch.setenv("WITNESS_UPLOAD_REPORT", "off")
    with pytest.raises(ValueError, match="upload-report must be true or false"):
        boolean_input("WITNESS_UPLOAD_REPORT")
