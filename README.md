# CAD Witness

CAD Witness verifies a delivered STEP model against an engineering specification. It runs offline after installation and produces a JSON report with measured evidence, a verdict, and SHA-256 bindings to the two inputs.

## Motor Flange Closed-Loop Example

![Motor mounting flange closed-loop animation: hole H2 shifted 2.000 mm radially is caught as FAIL against ±0.100 mm tolerance, rebuilt from the report delta, and re-verified as PASS](examples/motor-flange-closed-loop/assets/flange-closed-loop.gif)

A Ø100 × 15 mm flange with a +2.000 mm radial shift on hole `H2` (tolerance ±0.100 mm) fails only `hole_positions: H2` (`exit 1`).
The demo script subtracts the reported `delta_x_mm` / `delta_y_mm` to rebuild its parametric model and re-verifies as `PASS` (`exit 0`, residual deviation `4.5e-13 mm`, spec unchanged).
See the [motor flange closed-loop example](examples/motor-flange-closed-loop/README.md) for the committed STEP files, JSON reports, static overview chart, scripts, and reproduction steps.

## What it checks

1. **Dimensions.** Rectangular envelope or circular-flange outer diameter, and part thickness.
2. **Hole positions.** Hole count and XY positions, opening side, blind-hole and counterbore depth, and countersink included angle.
3. **Hole diameters.** Individual diameters, including the pilot and outer diameters of recessed holes. Supported cylindrical and conical walls can span multiple faces.
4. **Topology.** Solid count, shell closure, free shells, orphan faces, and specified face or edge counts.
5. **Solid validity.** OCCT B-Rep validity checks, positive volume, and closed shells.

The verifier covers rectangular plates and circular flanges in millimeters with an explicit coordinate system. It checks through holes, flat-bottom blind holes, counterbores, and countersinks along ±Z. Counterbores and countersinks require a coaxial through pilot and can open from either side. Side and angled holes outside the supported axis tolerance are unsupported.

A `PASS` applies only to the specified local geometry checks and tolerances. Overall design correctness, structural strength, manufacturability, assembly fit, and GD&T compliance remain outside its scope. Optional items omitted from the spec are marked `not_verified`.

Both observation pipelines use the Open CASCADE (OCCT) kernel family in separate subprocesses. CAD Witness makes no claim of independent geometry kernels, SolidWorks compatibility, or native SolidWorks editability.

## Install

Install from PyPI in a Python 3.12+ environment:

```sh
pip install cad-witness
```

### Install from source

Use a CAD Witness source tree containing `pyproject.toml`, `src/`, `LICENSE`, `docs/design-v0.1.md`, `requirements.lock.txt`, and the `examples/` directory shown below. The CI matrix uses Python 3.12. Installation needs access to the pinned distributions.

At the source root, create a fresh environment with uv and install using the lock file.

~~~sh
uv venv --python 3.12 .venv
uv pip sync requirements.lock.txt
uv pip install --no-deps -e .
uv pip check
~~~

For the examples, activate the environment with `source .venv/bin/activate` in Bash or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell.

## Verify the examples

Both examples are expected to return `PASS` with exit code `0` when run against the supplied specifications. The [schema reference](docs/schema-reference.md) describes the specs and report fields.

### Circular flange

Ø100 × 15 mm with six Ø9 mm through holes on a Ø75 mm pitch circle.

~~~sh
cad-witness verify examples/flange_100x15_6h/flange_100x15_6h.step --spec examples/flange_100x15_6h/flange_100x15_6h.spec.json --json --deterministic
~~~

### Rectangular plate

80 × 60 × 12 mm with a through hole and a flat-bottom blind hole.

~~~sh
cad-witness verify examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step --spec examples/plate_80x60x12_mixed/plate_80x60x12_mixed.spec.json --json --deterministic
~~~

### Verify both parts in one batch

Use [the example batch manifest](examples/batch.json). Its `step` and `spec` paths are relative to the manifest directory. Batch mode reuses the isolated workers within the invocation and is recommended when several parts are ready to verify together.

~~~sh
cad-witness verify --batch examples/batch.json --json --deterministic
~~~

Exit codes are `0` for `PASS`, `1` for `FAIL`, `2` for `INPUT_ERROR`, `3` for `UNSUPPORTED`, and `4` for `INTERNAL_ERROR`. Use the per-part reports to identify the cause of a nonzero batch exit.

## GitHub Action

Use the v0.3.1 Action on Windows and Linux runners. Other runner operating systems return exit code `2`. The first run can take several minutes to install the geometry dependencies. Later runs can reuse pip's download cache.

```yaml
name: Verify delivered STEP
on: [pull_request, workflow_dispatch]

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: xqj0423/cad-witness@v0.3.1
        with:
          spec-path: demo/counterbore/plate_4x_counterbore.spec.json
          step-path: demo/counterbore/plate_cb10_depth5.step
```

Replace the demo paths with files in your checked-out repository. Relative paths are resolved from the workflow workspace. For batch verification, supply only `manifest-path`. Paths inside the manifest are relative to the manifest directory.

| Input | Default | Purpose |
| --- | --- | --- |
| `spec-path` | Empty | JSON or YAML specification for single-part verification. |
| `step-path` | Empty | STEP file for single-part verification. |
| `manifest-path` | Empty | JSON batch manifest. Supply this alone or use both single-part inputs. |
| `fail-on-fail` | `true` | Set to `false` to allow a geometry mismatch without failing the job. |
| `fail-on-unsupported` | `true` | Set to `false` to allow an unsupported result without failing the job. |
| `upload-report` | `true` | Upload the JSON report if one was written, including after a failed verification. |
| `artifact-name` | `cad-witness-report` | Choose a distinct name for each report upload in the workflow run. |
| `python-version` | `3.12` | Python version for the Action. The default matches repository CI. |

| Output | Meaning |
| --- | --- |
| `exit-code` | Original CLI or Action validation exit code. An opt-out preserves this value. |
| `verdict` | `PASS`, `FAIL`, `INPUT_ERROR`, `UNSUPPORTED`, `INTERNAL_ERROR`, or `UNKNOWN`. |
| `report-path` | Absolute path to the JSON report under the runner's temporary directory, empty if no report was written. |

| Exit code | Verdict | Job result |
| --- | --- | --- |
| `0` | `PASS` | Succeeds. |
| `1` | `FAIL` | Fails by default. Set `fail-on-fail: 'false'` to allow it. |
| `2` | `INPUT_ERROR` | Always fails. |
| `3` | `UNSUPPORTED` | Fails by default because unsupported geometry has not been verified. Set `fail-on-unsupported: 'false'` to allow it. |
| `4` | `INTERNAL_ERROR` | Always fails. |
| Other | `UNKNOWN` | Always fails. |

The job summary shows the verdict and the total and failed findings across all reported parts. Findings are measurement, hole and extra-hole entries. If the report cannot be read, the summary shows the exit code alone.

## v0.3.1 validation

CI runs the full suite (609 collected tests) and four GitHub Action self-tests on each supported runner. The self-tests cover a conforming STEP file under a path with spaces and Chinese characters, a nonconforming file, a missing input, and report upload when a mismatch is allowed. The 56 held-out cases were not rerun.

See the [release notes](RELEASE_NOTES.md) for the validation breakdown and the [changelog](CHANGELOG.md) for changes by version. See the [third-party notices](THIRD-PARTY-NOTICES) for dependencies and calibration credits, and the [license](LICENSE) for the CAD Witness software.
