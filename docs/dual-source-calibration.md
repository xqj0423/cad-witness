# Dual-Source Calibration — Phase 1 Revision Re-run

This first Gate 1 revision re-run followed the protocol and Worker B observations fixes. It reuses the 40 public STEP specimens from the earlier calibration. It measures agreement between the observation pipelines and supplies no Phase 2 verification verdicts.

## Reproduction

On Windows, use Python 3.12.16 and the 76 exact environment pins in [requirements.lock.txt](../requirements.lock.txt). From the project root, set the temporary files and uv cache to the project drive.

```powershell
$cadTemp = Join-Path (Get-Location) '.tmp'
New-Item -ItemType Directory -Force $cadTemp | Out-Null
$env:TEMP = $env:TMP = $env:TMPDIR = $cadTemp
$env:UV_CACHE_DIR = Join-Path $cadTemp 'uv-cache'
$env:PYTHONDONTWRITEBYTECODE = '1'
uv venv --python 3.12.16 .venv
uv pip sync --python .venv\Scripts\python.exe requirements.lock.txt
uv pip install --python .venv\Scripts\python.exe --no-deps -e .
uv pip check --python .venv\Scripts\python.exe
```

The re-run used the existing virtual environment. The following command captured the exact dependency lock and excluded the editable project entry.

```powershell
uv pip freeze --python .venv\Scripts\python.exe |
    Where-Object { $_ -match '^[A-Za-z0-9_.-]+==' } |
    Set-Content -Encoding ascii requirements.lock.txt
```

| Dependency | Locked version |
|---|---|
| Python | 3.12.16 |
| cadparts-witness | 0.3.0 |
| build123d | 0.15.0 |
| nanocct | 8.0.2.2 |
| brep-witness-bench | 0.3.0 |
| cadquery-ocp | 8.0.1.2.0 |
| pydantic | 2.14.4 |
| jsonschema | 4.26.0 |
| PyYAML | 6.0.5 |
| scipy | 1.18.1 |
| pytest | 9.2.0 |
| ruff | 0.17.8 |

## Specimens and measurement selection

- 35 STEP specimens from [BRep Witness Benchmark](https://github.com/xqj0423/brep-witness-bench) by xqj0423 at `0a87a285`, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode).
- Five STEP specimens from [cad_parts](https://github.com/xqj0423/cad_parts) by xqj0423 at `21052fce`, under the MIT License. The project team reports that calibration read the upstream specimens without modifying the original files.

For each calibration specimen, call `run_worker_a(path, deterministic=True)` and `run_worker_b(path, deterministic=True)`, keeping the file SHA-256 and worker diagnostics. All 80 worker subprocesses exited zero. Worker B was successful for all 40 files. Worker A reported `unsupported` on seven files. The aggregate below covers the 33 specimens for which both workers succeeded.

For the 33 dual-success files:

- Pair single-stage through/blind holes by minimum total radial XY distance with one-to-one matching within the same hole kind. Omit compound bores and stepped segments in this calibration. Record each unadjusted `B − A` delta, the underlying observations, and the unsigned radial distance. The axial-depth column includes through-hole spans.
- Compare the difference of Worker A's two `planes_z` with Worker B's raw external cap thickness when both are available. Three dual-success files have no Worker A cap span.
- Compare twice Worker A's circular profile radius with the Worker B raw cylinder diameter when a full-coverage convex cylinder spans the external caps.

## Results

| Absolute difference | Count | Min (mm) | Median (mm) | P95 (mm) | Max (mm) |
|---|---:|---:|---:|---:|---:|
| Hole radial XY | 84 | 0 | 0 | 8.67550e-7 | 2.92110e-6 |
| Hole X | 84 | 0 | 0 | 3.29535e-15 | 1.42109e-14 |
| Hole Y | 84 | 0 | 0 | 8.67550e-7 | 2.92110e-6 |
| Hole diameter | 84 | 0 | 8.88178e-16 | 8.88178e-15 | 1.24345e-14 |
| Hole axial depth | 84 | 0 | 0 | 0 | 3.55271e-15 |
| Thickness | 30 | 0 | 0 | 2.75335e-15 | 7.10543e-15 |
| Circular OD | 5 | 0 | 0 | 0 | 0 |

P95 uses inclusive linear interpolation. The upstream `brep-witness-bench` hole fields themselves are rounded to five decimal places. Their maximum per-coordinate quantization is 5e-6 mm. Those fields describe empirical agreement and are diagnostic telemetry. The second revision added unrounded `supplement.raw_holes` for future boundary decisions. Raw OCCT supplement observations supply the thickness and circular OD comparisons.

The frozen conflict threshold is 0.001 mm. A difference greater than 0.001 mm is a conflict. When the two observations straddle the tolerance boundary, the result is `UNSUPPORTED` even at or below the conflict threshold. The 40-file calibration measures agreement on this sample.
