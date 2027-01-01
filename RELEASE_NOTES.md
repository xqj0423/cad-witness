# CAD Witness v0.4.1 release notes

## Fixes

- Closed a false PASS for a notched plate with the same bounding box as the declared rectangle. Both end caps must be true four-corner axis-aligned rectangles for dimensions to PASS.
- A rounded R6 plate with a hole shifted 2 mm now FAILs and reports the hole and signed delta (mount-a, delta X = +2.000 mm), instead of losing the hole evidence at the unsupported-outline gate.
- A correct R6 plate remains UNSUPPORTED overall with independently validated hole positions and diameters: corner-radius specifications are not supported yet. Rounded outlines admit complete through-holes only, clear of the corners; counterbores, countersinks, blind holes, and holes too close to a corner remain UNSUPPORTED.

Use the optional stdio MCP server `cad-witness-mcp` from an agent loop to verify a delivered STEP model with `verify_step`, `get_capabilities`, and the `cad-witness://spec-schema` resource; install it with `pip install "cad-witness[mcp]"`.

A `PASS` proves only the five declared checks under the supplied specification and tolerances; geometry omitted from the specification is not verified, and `UNSUPPORTED` never equals `PASS`. CAD Witness only verifies the delivered STEP file and does not edit it.

Install the CLI and GitHub Action with `pip install cad-witness`. In a Windows or Linux job, add `uses: xqj0423/cad-witness@v0.4.1` with `spec-path` and `step-path` for one part or `manifest-path` for a batch.

| Input | Default | Purpose |
| --- | --- | --- |
| `spec-path` | Empty | JSON or YAML specification for one part. |
| `step-path` | Empty | STEP file for one part. |
| `manifest-path` | Empty | JSON batch manifest. Supply this alone or use both single-part inputs. |
| `fail-on-fail` | `true` | Fail the job on a verification mismatch. |
| `fail-on-unsupported` | `true` | Fail the job on an unsupported result. |
| `upload-report` | `true` | Upload the JSON report if one was written. |
| `artifact-name` | `cad-witness-report` | Name of the report artifact. Use a distinct name for each upload in a run. |
| `python-version` | `3.12` | Python version used by the Action. |

| Output | Meaning |
| --- | --- |
| `exit-code` | Original CLI or Action validation exit code, even when the job allows the result. |
| `verdict` | Verification verdict or error classification. |
| `report-path` | Absolute JSON report path on the runner, empty if no report was written. |

| Exit code | Verdict | Job result |
| --- | --- | --- |
| `0` | `PASS` | Succeeds. |
| `1` | `FAIL` | Fails unless `fail-on-fail` is set to `false`. |
| `2` | `INPUT_ERROR` | Always fails. |
| `3` | `UNSUPPORTED` | Fails because the geometry could not be verified. Set `fail-on-unsupported` to `false` to allow it. |
| `4` | `INTERNAL_ERROR` | Always fails. |
| Other | `UNKNOWN` | Always fails. |

## Validation

- The full local suite passed 638/638 tests; each supported CI runner collects 638 tests, including 10 real stdio MCP tests for tool discovery, PASS/FAIL/UNSUPPORTED results, inline specs, report writing, input errors, concurrency, stdout purity, clean shutdown, and the missing-extra entry point. The Action self-test covers a conforming part under a path containing spaces and Chinese characters, a nonconforming part rejected by default, a missing STEP file, and a nonconforming part allowed with its report uploaded and downloaded for comparison.
- The 56 held-out cases were not rerun.

See the [README](README.md) for MCP and GitHub Action usage and the [changelog](CHANGELOG.md) for changes by version.
