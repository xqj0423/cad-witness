# CAD Witness v0.2.1

CAD Witness verifies a delivered STEP model against an engineering specification. It runs offline after installation and produces a JSON report with measured evidence, a verdict, and SHA-256 bindings to the two inputs.

## What it checks

1. **Dimensions.** Rectangular envelope or circular-flange outer diameter, and part thickness.
2. **Hole positions.** Hole count and XY positions, opening side, blind-hole and counterbore depth, and countersink included angle.
3. **Hole diameters.** Individual diameters, including the pilot and outer diameters of recessed holes. Supported cylindrical and conical walls can span multiple faces.
4. **Topology.** Solid count, shell closure, free shells, orphan faces, and specified face or edge counts.
5. **Solid validity.** OCCT B-Rep validity checks, positive volume, and closed shells.

The verifier covers rectangular plates and circular flanges in millimeters with an explicit coordinate system. It checks through holes, flat-bottom blind holes, counterbores, and countersinks along ±Z. Counterbores and countersinks require a coaxial through pilot and can open from either side. Side and angled holes outside the supported axis tolerance are unsupported.

A `PASS` applies only to the specified local geometry checks and tolerances. Overall design correctness, structural strength, manufacturability, assembly fit, and GD&T compliance remain outside its scope. Optional items omitted from the spec are marked `not_verified`.

Both observation pipelines use the Open CASCADE (OCCT) kernel family in separate subprocesses. CAD Witness makes no claim of independent geometry kernels, SolidWorks compatibility, or native SolidWorks editability.

## Install from source on Windows

Use a CAD Witness source tree containing `pyproject.toml`, `src/`, `LICENSE`, `docs/design-v0.1.md`, `requirements.lock.txt`, and the `examples/` directory shown below. The recorded Windows setup uses uv and Python 3.12.16. Package metadata requires Python 3.12 or later. Installation needs access to the pinned distributions.

Open PowerShell at the source root and run these commands in a fresh environment.

~~~powershell
uv venv --python 3.12.16 .venv
uv pip sync --python .venv/Scripts/python.exe requirements.lock.txt
uv pip install --python .venv/Scripts/python.exe --no-deps -e .
uv pip check --python .venv/Scripts/python.exe
~~~

## Verify the examples

Both examples are expected to return `PASS` with exit code `0` when run against the supplied specifications. The [schema reference](docs/schema-reference.md) describes the specs and report fields.

### Circular flange

Ø100 × 15 mm with six Ø9 mm through holes on a Ø75 mm pitch circle.

~~~powershell
& ./.venv/Scripts/cad-witness.exe verify examples/flange_100x15_6h/flange_100x15_6h.step --spec examples/flange_100x15_6h/flange_100x15_6h.spec.json --json --deterministic
~~~

### Rectangular plate

80 × 60 × 12 mm with a through hole and a flat-bottom blind hole.

~~~powershell
& ./.venv/Scripts/cad-witness.exe verify examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step --spec examples/plate_80x60x12_mixed/plate_80x60x12_mixed.spec.json --json --deterministic
~~~

### Verify both parts in one batch

Use [the example batch manifest](examples/batch.json). Its `step` and `spec` paths are relative to the manifest directory. Batch mode reuses the isolated workers within the invocation and is recommended when several parts are ready to verify together.

~~~powershell
& ./.venv/Scripts/cad-witness.exe verify --batch examples/batch.json --json --deterministic
~~~

Exit codes are `0` for `PASS`, `1` for `FAIL`, `2` for `INPUT_ERROR`, `3` for `UNSUPPORTED`, and `4` for `INTERNAL_ERROR`. Use the per-part reports to identify the cause of a nonzero batch exit.

## v0.2.1 validation

The v0.2.1 audit matched all 52 input robustness cases and all 224 public frozen cases. The full Windows suite passed 567 tests. Counterbore plates exported by build123d and OCP returned the expected verdicts for both nominal and oversize parts. The 56 held-out cases were not rerun.

See the [release notes](RELEASE_NOTES.md) for the validation breakdown and the [changelog](CHANGELOG.md) for changes by version. See the [third-party notices](THIRD-PARTY-NOTICES) for dependencies and calibration credits, and the [license](LICENSE) for the CAD Witness software.
