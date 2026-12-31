# Motor Mounting Flange Closed-Loop Example

This example shows how CAD Witness catches a subtle geometric error on a parametric motor mounting flange and drives a scripted rebuild back to `PASS` without changing the engineering specification.

![Motor mounting flange verification overview](artifacts/comparison_overview.png)

## Part & Specification

- **Outer diameter:** 100 mm (tolerance ±0.100 mm)
- **Thickness:** 15 mm (tolerance ±0.100 mm)
- **Mounting holes:** 6× Ø8 mm through holes, equally spaced on a Ø80 mm pitch circle (PCD)
- **Hole position & diameter tolerance:** ±0.100 mm
- **Committed spec:** [`specs/motor_flange_100x15_6x8_pcd80.spec.json`](specs/motor_flange_100x15_6x8_pcd80.spec.json) (SHA-256 `8ef496e73802ec7a4a7f7fe7a491ef9145fe9aee6742c74c74d0379e117360dd`, unchanged throughout)

## Closed-Loop Workflow (3 Steps)

1. **Defect detection (`FAIL`, exit `1`)** — Hole `H2` (60°) is shifted radially outward by `+2.000 mm` (R 40.0 → 42.0 mm). The solid remains closed and valid with 4 mm edge distance, so the defect is easy to miss in a raw 3D view ([`artifacts/comparison_isometric.png`](artifacts/comparison_isometric.png)). CAD Witness checks [`01_flange_defective.step`](artifacts/01_flange_defective.step) and reports `FAIL` in [`01_report_defective.json`](artifacts/01_report_defective.json) (`tool_version: 0.3.1`):
   - `dimensions`, `hole_diameters`, `topology`, `solid_validity`: `pass`
   - `hole_positions`: `fail` — only `H2` fails:
     - Expected XY: `[20.0, 34.64101615137755]` mm
     - Actual XY: `[21.0, 36.373066958946]` mm
     - Signed delta: `delta_x_mm = +1.000` mm, `delta_y_mm = +1.73205080756845` mm
     - Radial deviation: `radial_delta_mm = 1.9999999999996299` mm (tolerance `±0.100` mm)
2. **Scripted rebuild from the report delta** — `scripts/run_demo.py` reads only `delta_x_mm` and `delta_y_mm` from the JSON report (it does not read the spec or hardcode nominal coordinates) and subtracts them from the parametric model's `H2` center, exporting [`02_flange_fixed.step`](artifacts/02_flange_fixed.step).
3. **Re-verification (`PASS`, exit `0`)** — CAD Witness verifies `02_flange_fixed.step` in [`02_report_fixed.json`](artifacts/02_report_fixed.json). All five checks pass, and `H2` residual radial deviation is `4.5e-13` mm.

## Scope & Limitations

- **Verification only:** CAD Witness verifies delivered STEP geometry and never edits arbitrary STEP files. In this example, the rebuild step is performed by the demo script regenerating its own parametric `build123d` model from the reported delta.
- **No native PCD pattern syntax:** The spec expands the 6-hole bolt circle into 6 explicit `(x_mm, y_mm)` entries. Rigidly rotating the bolt circle around Z fails absolute XY checks.
- **No GD&T:** Only scalar radial XY deviation and signed X/Y deltas are reported (no MMC/LMC true position, flatness, perpendicularity, or runout).
- **Unverified optional counts:** `topology.face_count` and `topology.edge_count` are omitted from the spec and reported under `unverified_items`.
- **Single kernel family:** Worker A and Worker B run in isolated subprocesses, but both belong to the OCCT kernel family. CAD Witness does not claim dual independent geometry kernels.

## Files

| Path | Description |
| --- | --- |
| `specs/motor_flange_100x15_6x8_pcd80.spec.json` | Independent engineering specification (unchanged) |
| `artifacts/01_flange_defective.step` | Defective flange STEP (`H2` radial shift `+2.000` mm) |
| `artifacts/02_flange_fixed.step` | Rebuilt flange STEP after subtracting report delta |
| `artifacts/01_report_defective.json` | CAD Witness report for the defective STEP (`FAIL`, exit `1`) |
| `artifacts/02_report_fixed.json` | CAD Witness report for the rebuilt STEP (`PASS`, exit `0`) |
| `artifacts/batch_manifest.json` | Batch manifest referencing both STEP files |
| `artifacts/03_report_batch.json` | Batch verification report (`FAIL`, exit `1`, `total=2, passed=1, failed=1`) |
| `artifacts/comparison_isometric.png` | Raw 3D side-by-side renders without overlays |
| `artifacts/comparison_overview.png` | Top-view overlay, zoomed `H2` error, and five-check scorecard |
| `assets/flange-closed-loop.gif` | 4-beat looping animation (1200×675, 12 fps, 9.5 s) used in the root README |
| `scripts/modeling.py` | Parametric `build123d` flange generator |
| `scripts/run_demo.py` | End-to-end closed-loop runner (does not require `vtk` or `matplotlib`) |
| `scripts/render_comparison.py` | Optional static comparison image renderer |
| `scripts/render_animation.py` | Optional GIF (and 30 s MP4 via `ffmpeg`) animation renderer |

## Demo-Only Dependencies

These packages are **not** required by CAD Witness core:

- **Closed-loop runner (`scripts/run_demo.py`):** `build123d` (plus `cad-witness` installed in the active environment).
- **Optional static image renderer (`scripts/render_comparison.py`):** `build123d`, `matplotlib`, `numpy`, `vtk`.
- **Optional animation renderer (`scripts/render_animation.py`):** `build123d`, `numpy`, `Pillow`, `vtk` (plus `ffmpeg` on `PATH` only if exporting an MP4).

## Reproduce

From the repository root (or a clean clone with `cad-witness` installed):

### Verify the committed artifacts directly

```sh
cad-witness verify examples/motor-flange-closed-loop/artifacts/01_flange_defective.step \
  --spec examples/motor-flange-closed-loop/specs/motor_flange_100x15_6x8_pcd80.spec.json \
  --deterministic
# Expected: FAIL (exit code 1)

cad-witness verify examples/motor-flange-closed-loop/artifacts/02_flange_fixed.step \
  --spec examples/motor-flange-closed-loop/specs/motor_flange_100x15_6x8_pcd80.spec.json \
  --deterministic
# Expected: PASS (exit code 0)

cad-witness verify --batch examples/motor-flange-closed-loop/artifacts/batch_manifest.json \
  --deterministic
# Expected: FAIL (exit code 1; total=2, passed=1, failed=1)
```

### Confirm byte-for-byte deterministic output

```sh
cad-witness verify examples/motor-flange-closed-loop/artifacts/02_flange_fixed.step \
  --spec examples/motor-flange-closed-loop/specs/motor_flange_100x15_6x8_pcd80.spec.json \
  --output /tmp/report_a.json --deterministic
cad-witness verify examples/motor-flange-closed-loop/artifacts/02_flange_fixed.step \
  --spec examples/motor-flange-closed-loop/specs/motor_flange_100x15_6x8_pcd80.spec.json \
  --output /tmp/report_b.json --deterministic
# Compare SHA-256 of report_a.json and report_b.json: identical bytes
```

On PowerShell, use `$env:TEMP\report_a.json` / `$env:TEMP\report_b.json` and `Get-FileHash -Algorithm SHA256`.

### Re-run the full closed-loop rebuild into a temporary directory

```sh
python examples/motor-flange-closed-loop/scripts/run_demo.py --output-dir /tmp/flange-run
```

Expected output:

- `01_flange_defective.step`: `FAIL`, exit code `1`, only `hole_positions: H2` fails (`radial_delta_mm` ≈ `2.0 mm`)
- `02_flange_fixed.step`: `PASS`, exit code `0`, all five checks `pass`, `H2` residual deviation `4.5e-13 mm`
- Repeated `--deterministic` reports share identical SHA-256 hashes
- Batch run: `FAIL`, exit code `1`, `total=2, passed=1, failed=1`

### Optional: re-render the static comparison PNGs or animation GIF

```sh
python examples/motor-flange-closed-loop/scripts/render_comparison.py --artifacts-dir /tmp/flange-run
python examples/motor-flange-closed-loop/scripts/render_animation.py --artifacts-dir /tmp/flange-run --gif-out /tmp/flange-closed-loop.gif
```
