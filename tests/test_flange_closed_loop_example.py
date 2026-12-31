import hashlib
import json
import math
from pathlib import Path

EXAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples" / "motor-flange-closed-loop"
SPEC_PATH = EXAMPLE_DIR / "specs" / "motor_flange_100x15_6x8_pcd80.spec.json"
DEFECTIVE_REPORT_PATH = EXAMPLE_DIR / "artifacts" / "01_report_defective.json"
FIXED_REPORT_PATH = EXAMPLE_DIR / "artifacts" / "02_report_fixed.json"
BATCH_REPORT_PATH = EXAMPLE_DIR / "artifacts" / "03_report_batch.json"

EXPECTED_SPEC_SHA256 = "8ef496e73802ec7a4a7f7fe7a491ef9145fe9aee6742c74c74d0379e117360dd"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_flange_example_spec_hash_unchanged():
    assert _sha256(SPEC_PATH) == EXPECTED_SPEC_SHA256


def test_flange_example_defective_report_catches_only_h2():
    report = json.loads(DEFECTIVE_REPORT_PATH.read_text(encoding="utf-8"))
    assert report["verdict"] == "FAIL"
    assert report["exit_code"] == 1
    assert report["inputs"]["spec_sha256"] == EXPECTED_SPEC_SHA256

    checks = report["checks"]
    for name in ("dimensions", "hole_diameters", "topology", "solid_validity"):
        assert checks[name]["status"] == "pass"
    assert checks["hole_positions"]["status"] == "fail"
    assert checks["hole_positions"]["extra_holes"] == []

    failed_holes = [h for h in checks["hole_positions"]["holes"] if h["status"] != "pass"]
    assert [h["hole_id"] for h in failed_holes] == ["H2"]

    h2 = failed_holes[0]
    assert h2["status"] == "fail"
    assert h2["position_tolerance_mm"] == 0.1
    assert math.isclose(h2["radial_delta_mm"], 2.0, abs_tol=1e-6)
    assert math.isclose(h2["delta_x_mm"], 1.0, abs_tol=1e-6)
    assert math.isclose(h2["delta_y_mm"], math.sqrt(3.0), abs_tol=1e-6)


def test_flange_example_fixed_report_passes_all_checks():
    report = json.loads(FIXED_REPORT_PATH.read_text(encoding="utf-8"))
    assert report["verdict"] == "PASS"
    assert report["exit_code"] == 0
    assert report["inputs"]["spec_sha256"] == EXPECTED_SPEC_SHA256

    checks = report["checks"]
    for name in ("dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity"):
        assert checks[name]["status"] == "pass"

    holes = checks["hole_positions"]["holes"]
    assert len(holes) == 6
    assert all(h["status"] == "pass" for h in holes)
    h2 = next(h for h in holes if h["hole_id"] == "H2")
    assert h2["radial_delta_mm"] < 1e-9


def test_flange_example_batch_report_matches_single_verdicts():
    batch = json.loads(BATCH_REPORT_PATH.read_text(encoding="utf-8"))
    assert batch["verdict"] == "FAIL"
    assert batch["exit_code"] == 1
    assert batch["counts"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "input_errors": 0,
        "unsupported": 0,
        "internal_errors": 0,
    }
