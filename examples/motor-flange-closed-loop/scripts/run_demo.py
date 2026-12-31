"""Reproducible motor flange closed-loop demo using CAD Witness.

Steps:
  1. Generate a parametric flange STEP with hole H2 shifted radially by +2.0 mm.
  2. Run `cad-witness verify` on the defective STEP against the unchanged spec.
  3. Rebuild the parametric model by subtracting only the report's delta_x_mm /
     delta_y_mm (negative feedback — does not read the spec or hardcode nominals).
  4. Re-verify the rebuilt STEP and confirm byte-for-byte deterministic JSON output.
  5. Run `cad-witness verify --batch` over both STEP files.

Uses only build123d (demo-only dependency) and the installed `cad-witness` CLI.
Does not require vtk or matplotlib.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from modeling import (
    FlangeParams,
    HoleParam,
    export_flange_step,
    inject_radial_hole_defect,
    nominal_motor_flange_params,
)

DEMO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPEC_PATH = DEMO_ROOT / "specs" / "motor_flange_100x15_6x8_pcd80.spec.json"
DEFAULT_OUTPUT_DIR = DEMO_ROOT / "artifacts"
MAX_REPAIR_ITERS = 3


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolve_cli_command() -> list[str]:
    """Use the active environment's `cad-witness` console script, or `python -m cad_witness.cli`."""
    exe = shutil.which("cad-witness")
    if exe:
        return [exe]
    return [sys.executable, "-m", "cad_witness.cli"]


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    return env


def run_cad_witness_single(
    step_path: Path,
    spec_path: Path,
    output_report: Path,
) -> tuple[int, list[str], dict[str, Any]]:
    """Invoke CAD Witness CLI in deterministic mode on a single STEP file."""
    cmd = [
        *resolve_cli_command(),
        "verify",
        str(step_path),
        "--spec",
        str(spec_path),
        "--output",
        str(output_report),
        "--deterministic",
    ]
    proc = subprocess.run(cmd, env=_cli_env(), capture_output=True, text=True, encoding="utf-8", check=False)
    if not output_report.exists():
        raise RuntimeError(f"CAD Witness did not write report {output_report.name}. stderr={proc.stderr!r}")
    report = json.loads(output_report.read_text(encoding="utf-8"))
    return proc.returncode, cmd, report


def run_cad_witness_batch(manifest_path: Path, output_report: Path) -> tuple[int, list[str], dict[str, Any]]:
    """Invoke CAD Witness CLI in batch mode."""
    cmd = [
        *resolve_cli_command(),
        "verify",
        "--batch",
        str(manifest_path),
        "--output",
        str(output_report),
        "--deterministic",
    ]
    proc = subprocess.run(cmd, env=_cli_env(), capture_output=True, text=True, encoding="utf-8", check=False)
    if not output_report.exists():
        raise RuntimeError(f"CAD Witness did not write batch report {output_report.name}. stderr={proc.stderr!r}")
    report = json.loads(output_report.read_text(encoding="utf-8"))
    return proc.returncode, cmd, report


def extract_failures(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract non-passing findings from a CAD Witness report."""
    failures: list[dict[str, Any]] = []
    checks = report["checks"]

    for item in checks["dimensions"].get("items", []):
        if item.get("status") not in ("pass", "not_verified"):
            failures.append({"check": "dimensions", **item})

    for hole in checks["hole_positions"].get("holes", []):
        if hole.get("status") not in ("pass", "not_verified"):
            failures.append({"check": "hole_positions", **hole})

    for hole in checks["hole_diameters"].get("holes", []):
        if hole.get("status") not in ("pass", "not_verified"):
            failures.append({"check": "hole_diameters", **hole})

    for item in checks["topology"].get("items", []):
        if item.get("status") not in ("pass", "not_verified"):
            failures.append({"check": "topology", **item})

    for item in checks["solid_validity"].get("items", []):
        if item.get("status") not in ("pass", "not_verified"):
            failures.append({"check": "solid_validity", **item})

    for extra in checks["hole_positions"].get("extra_holes", []):
        failures.append({"check": "hole_positions.extra_hole", **extra})

    return failures


def rebuild_params_from_report(
    params: FlangeParams,
    report: dict[str, Any],
) -> tuple[FlangeParams, list[dict[str, Any]]]:
    """Compute corrective parameter updates solely from CAD Witness report deltas.

    Does not read the specification file or hardcode nominal coordinates.
    Applies negative feedback: param_new = param_current - delta_measured.
    """
    checks = report["checks"]
    actions: list[dict[str, Any]] = []

    outer_d = params.outer_diameter_mm
    thickness = params.thickness_mm
    for item in checks["dimensions"].get("items", []):
        if item.get("status") == "fail" and item.get("delta") is not None:
            name = item["name"]
            delta = float(item["delta"])
            if name == "outer_diameter":
                actions.append({"target": "outer_diameter_mm", "delta_measured": delta, "new": outer_d - delta})
                outer_d -= delta
            elif name == "thickness":
                actions.append({"target": "thickness_mm", "delta_measured": delta, "new": thickness - delta})
                thickness -= delta

    holes_by_id = {h.hole_id: h for h in params.holes}

    for hole in checks["hole_positions"].get("holes", []):
        if hole.get("status") != "fail":
            continue
        hid = hole["hole_id"]
        dx = hole.get("delta_x_mm")
        dy = hole.get("delta_y_mm")
        if hid in holes_by_id and dx is not None and dy is not None:
            h = holes_by_id[hid]
            err_x = float(dx)
            err_y = float(dy)
            new_x = h.x_mm - err_x
            new_y = h.y_mm - err_y
            radial_err = float(hole.get("radial_delta_mm", math.hypot(err_x, err_y)))
            actions.append(
                {
                    "target": f"hole.{hid}.center_xy_mm",
                    "reported_delta_xy_mm": [err_x, err_y],
                    "correction_dx_dy_mm": [-err_x, -err_y],
                    "reported_radial_delta_mm": radial_err,
                    "position_tolerance_mm": float(hole["position_tolerance_mm"]),
                    "repair_hint": hole.get("repair_hint"),
                    "new_xy_mm": [new_x, new_y],
                }
            )
            holes_by_id[hid] = HoleParam(
                hole_id=h.hole_id,
                x_mm=new_x,
                y_mm=new_y,
                diameter_mm=h.diameter_mm,
            )

    for hole in checks["hole_diameters"].get("holes", []):
        if hole.get("status") != "fail":
            continue
        hid = hole["hole_id"]
        if hid in holes_by_id and hole.get("delta_mm") is not None:
            h = holes_by_id[hid]
            delta_d = float(hole["delta_mm"])
            new_d = h.diameter_mm - delta_d
            actions.append(
                {
                    "target": f"hole.{hid}.diameter_mm",
                    "delta_measured_mm": delta_d,
                    "new_mm": new_d,
                    "repair_hint": hole.get("repair_hint"),
                }
            )
            holes_by_id[hid] = HoleParam(
                hole_id=h.hole_id,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                diameter_mm=new_d,
            )

    repaired_holes = [holes_by_id[h.hole_id] for h in params.holes]
    return FlangeParams(outer_diameter_mm=outer_d, thickness_mm=thickness, holes=repaired_holes), actions


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the motor flange closed-loop CAD Witness demo.")
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC_PATH, help="Path to the acceptance spec JSON.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Directory for STEP/JSON outputs.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    spec_path = args.spec.resolve()
    out_dir = args.output_dir.resolve()
    if not spec_path.exists():
        raise FileNotFoundError(f"Acceptance spec not found: {spec_path}")
    out_dir.mkdir(parents=True, exist_ok=True)

    defective_step = out_dir / "01_flange_defective.step"
    defective_report = out_dir / "01_report_defective.json"
    fixed_step = out_dir / "02_flange_fixed.step"
    fixed_report = out_dir / "02_report_fixed.json"
    fixed_report_repeat = out_dir / "02_report_fixed_repeat.json"
    batch_manifest = out_dir / "batch_manifest.json"
    batch_report = out_dir / "03_report_batch.json"

    spec_sha = sha256_file(spec_path)
    print(f"Spec SHA-256: {spec_sha}")

    print("\n=== Step 1: Build baseline flange & inject +2.0 mm radial shift on H2 ===")
    base_params = nominal_motor_flange_params(
        outer_diameter_mm=100.0,
        thickness_mm=15.0,
        pcd_mm=80.0,
        hole_diameter_mm=8.0,
        hole_count=6,
        start_angle_deg=0.0,
    )
    defective_params, defect_meta = inject_radial_hole_defect(base_params, hole_id="H2", radial_shift_mm=2.0)
    export_flange_step(defective_params, defective_step)
    print(f"Exported {defective_step.name} (SHA-256: {sha256_file(defective_step)})")
    print(
        f"Injected defect: hole {defect_meta['hole_id']} at {defect_meta['angle_deg']:.1f} deg "
        f"shifted radially +{defect_meta['radial_shift_mm']:.3f} mm "
        f"(R: {defect_meta['nominal_radius_mm']:.3f} -> {defect_meta['defective_radius_mm']:.3f} mm)"
    )

    print("\n=== Step 2: Verify defective STEP with CAD Witness ===")
    def_exit, _, def_report = run_cad_witness_single(defective_step, spec_path, defective_report)
    def_failures = extract_failures(def_report)
    print(f"Verdict: {def_report['verdict']} (exit_code={def_exit}, tool_version={def_report['tool_version']})")
    for f in def_failures:
        delta_val = f.get("radial_delta_mm", f.get("delta_mm", f.get("delta")))
        tol_val = f.get("position_tolerance_mm", f.get("tolerance_mm", f.get("tolerance")))
        print(f"  FAILED [{f['check']}] {f.get('hole_id', f.get('name'))}: delta={delta_val} mm (tol=+/-{tol_val} mm)")
        if f.get("repair_hint"):
            print(f"    hint: {f['repair_hint']}")
    if def_exit != 1 or def_report["verdict"] != "FAIL":
        raise RuntimeError(f"Expected defective STEP to FAIL with exit 1, got {def_report['verdict']} ({def_exit})")

    print("\n=== Step 3: Rebuild parametric model from report delta & re-verify ===")
    current_params = defective_params
    current_report = def_report
    fix_exit = -1
    fix_report: dict[str, Any] = {}

    for iteration in range(1, MAX_REPAIR_ITERS + 1):
        repaired_params, actions = rebuild_params_from_report(current_params, current_report)
        if not actions:
            raise RuntimeError(f"Iteration {iteration}: no actionable failures found to rebuild")
        export_flange_step(repaired_params, fixed_step)
        fix_exit, _, fix_report = run_cad_witness_single(fixed_step, spec_path, fixed_report)
        print(
            f"Iteration {iteration}: applied {len(actions)} correction(s) -> "
            f"Verdict: {fix_report['verdict']} (exit_code={fix_exit})"
        )
        for act in actions:
            print(f"  Correction on {act['target']}: dxy={act.get('correction_dx_dy_mm')} mm")
        if fix_exit == 0 and fix_report["verdict"] == "PASS":
            break
        current_params = repaired_params
        current_report = fix_report
    else:
        raise RuntimeError(f"Model did not pass within {MAX_REPAIR_ITERS} rebuild iterations")

    print(f"Fixed STEP SHA-256: {sha256_file(fixed_step)}")
    h2_fixed = next(h for h in fix_report["checks"]["hole_positions"]["holes"] if h["hole_id"] == "H2")
    print(f"Fixed H2 radial_delta_mm: {h2_fixed['radial_delta_mm']}")

    print("\n=== Step 4: Determinism check (repeat --deterministic run) ===")
    rep_exit, _, _ = run_cad_witness_single(fixed_step, spec_path, fixed_report_repeat)
    rep_sha_1 = sha256_file(fixed_report)
    rep_sha_2 = sha256_file(fixed_report_repeat)
    fixed_report_repeat.unlink(missing_ok=True)
    print(f"Report SHA-256 run 1: {rep_sha_1}")
    print(f"Report SHA-256 run 2: {rep_sha_2}")
    if rep_exit != 0 or rep_sha_1 != rep_sha_2:
        raise RuntimeError("Deterministic report SHA-256 mismatch across repeated runs")

    print("\n=== Step 5: Batch verification ===")
    try:
        rel_spec = os.path.relpath(spec_path, out_dir).replace("\\", "/")
    except ValueError:
        local_spec = out_dir / spec_path.name
        shutil.copy2(spec_path, local_spec)
        rel_spec = local_spec.name
    manifest = {
        "cases": [
            {"step": defective_step.name, "spec": rel_spec},
            {"step": fixed_step.name, "spec": rel_spec},
        ]
    }
    batch_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    batch_exit, _, batch_data = run_cad_witness_batch(batch_manifest, batch_report)
    print(f"Batch Verdict: {batch_data['verdict']} (exit_code={batch_exit}, counts={batch_data['counts']})")
    if batch_exit != 1 or batch_data["counts"]["passed"] != 1 or batch_data["counts"]["failed"] != 1:
        raise RuntimeError(f"Unexpected batch verification result: exit={batch_exit}, counts={batch_data['counts']}")

    assert sha256_file(spec_path) == spec_sha, "Acceptance spec SHA-256 changed during run!"
    print("\nClosed-loop demo completed cleanly. Spec SHA-256 unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
