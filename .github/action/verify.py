"""Run the packaged CLI and apply the Action's job policy."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

VERDICTS = {
    0: "PASS",
    1: "FAIL",
    2: "INPUT_ERROR",
    3: "UNSUPPORTED",
    4: "INTERNAL_ERROR",
}


def job_exit_code(code: int, *, fail_on_fail: bool, fail_on_unsupported: bool) -> int:
    # Unsupported geometry has not been verified. Both opt-outs are explicit;
    # input, internal, and unknown errors always fail the job.
    if (code == 1 and not fail_on_fail) or (code == 3 and not fail_on_unsupported):
        return 0
    return code


def verify_args(spec: str, step: str, manifest: str) -> list[str]:
    if manifest and not (spec or step):
        return ["--batch", str(Path(manifest).absolute())]
    if spec and step and not manifest:
        return ["--spec", str(Path(spec).absolute()), str(Path(step).absolute())]
    raise ValueError("Provide spec-path and step-path together, or manifest-path alone.")


def boolean_input(env_name: str) -> bool:
    value = os.getenv(env_name, "").lower()
    if value not in {"true", "false"}:
        name = env_name.removeprefix("WITNESS_").lower().replace("_", "-")
        raise ValueError(f"{name} must be true or false.")
    return value == "true"


def append_file(env_name: str, content: str) -> None:
    with Path(os.environ[env_name]).open("a", encoding="utf-8") as target:
        target.write(content)


def report_findings(report_path: Path, code: int) -> tuple[int, int] | None:
    """Count evidence entries and failed entries across single or batch reports."""
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report["exit_code"] != code or report["verdict"] != VERDICTS.get(code):
            return None
        total = failed = 0
        for part in report.get("reports", [report]):
            checks = part["checks"]
            findings = (
                checks["dimensions"]["items"]
                + checks["hole_positions"]["holes"]
                + checks["hole_diameters"]["holes"]
                + checks["topology"]["items"]
                + checks["solid_validity"]["items"]
            )
            extras = len(checks["hole_positions"]["extra_holes"])
            total += len(findings) + extras
            failed += sum(item["status"] == "fail" for item in findings) + extras
        return total, failed
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def write_result(code: int, report_path: Path | None = None) -> None:
    verdict = VERDICTS.get(code, "UNKNOWN")
    append_file("GITHUB_OUTPUT", f"exit-code={code}\nverdict={verdict}\nreport-path={report_path or ''}\n")
    findings = report_findings(report_path, code) if report_path is not None else None
    if findings is None:
        summary = f"CAD Witness exit code: {code}\n"
    else:
        total, failed = findings
        summary = f"CAD Witness: **{verdict}** (exit code {code}) · Findings: {total} total, {failed} failed\n"
    append_file("GITHUB_STEP_SUMMARY", summary)


def install(action_path: Path, runner_temp: Path) -> None:
    # Keep the CLI isolated from other job tools. Repeated calls in the same
    # job can reuse a completed install of the same Action path and Python.
    identity = "\0".join([str(action_path), sys.executable, sys.version])
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    environment = runner_temp / f"cad-witness-env-{key}"
    python = environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    installed = environment / "installed"
    if not (installed.is_file() and python.is_file()):
        venv.create(environment, with_pip=True)
        subprocess.run(
            [str(python), "-m", "pip", "install", "--constraint", str(action_path / "requirements.lock.txt"),
             str(action_path)],
            check=True,
        )
        installed.touch()
    else:
        print("Reusing CAD Witness installation.")
    append_file("GITHUB_OUTPUT", f"python-path={python}\n")


def main() -> int:
    try:
        args = verify_args(*(os.getenv(f"WITNESS_{name}", "") for name in ("SPEC", "STEP", "MANIFEST")))
        fail_on_fail = boolean_input("WITNESS_FAIL_ON_FAIL")
        fail_on_unsupported = boolean_input("WITNESS_FAIL_ON_UNSUPPORTED")
        boolean_input("WITNESS_UPLOAD_REPORT")
    except ValueError as exc:
        print(f"::error::{exc}")
        write_result(2)
        return 2

    runner_temp = Path(os.environ["RUNNER_TEMP"])
    if sys.argv[1:] == ["--install"]:
        install(Path(os.environ["ACTION_PATH"]), runner_temp)
        return 0

    report = Path(tempfile.mkdtemp(prefix="cad-witness-report-", dir=runner_temp)) / "report.json"
    try:
        result = subprocess.run(
            [sys.executable, "-m", "cad_witness.cli", "verify", *args, "--output", str(report), "--deterministic"],
            stdout=subprocess.DEVNULL,
            check=False,
        )
        code = result.returncode
    except OSError:
        print("::error::Could not launch CAD Witness.")
        code = 4
    write_result(code, report if report.is_file() else None)
    print(f"CAD Witness: {VERDICTS.get(code, 'UNKNOWN')} (exit code {code})")
    return job_exit_code(code, fail_on_fail=fail_on_fail, fail_on_unsupported=fail_on_unsupported)


if __name__ == "__main__":
    raise SystemExit(main())
