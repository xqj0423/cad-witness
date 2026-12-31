# CAD Witness v0.3.0 release notes

In a `windows-latest` job, check out your repository and add `uses: xqj0423/cad-witness@v0.3.0` with `spec-path` and `step-path` for one part or `manifest-path` for a batch.

The Action supports `windows-latest` only. Non-Windows runners return exit code `2`. The first installation can take several minutes. The Action uses pip's download cache on subsequent runs.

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

- The first [Windows Action self-test](https://github.com/xqj0423/cad-witness/actions/runs/52957909234) passed in 2 minutes 27 seconds. It covered a conforming part under a path containing spaces and Chinese characters, a nonconforming part rejected by default, a missing STEP file, and a nonconforming part allowed with its report uploaded and downloaded for comparison.
- The full Windows suite passed 607 tests.
- The 56 held-out cases were not rerun.

See the [README](README.md#github-action) for a complete workflow example and the [changelog](CHANGELOG.md) for changes by version.
