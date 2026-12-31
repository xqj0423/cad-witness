# CAD Witness v0.2.1 release notes

## Fixes

- An unwritable report destination, including a directory passed to `--output`, now returns `INPUT_ERROR` (exit 2) with `OUTPUT_WRITE_ERROR` in both single-file and batch mode.
- Counterbore plates far from the STEP origin no longer return `UNSUPPORTED` (exit 3) because of an unstable material probe. The retry restores measurements to the original STEP coordinates before comparison, so an incorrect datum still fails.

## Validation

- 52/52 input robustness cases matched their expected results.
- All 567 tests passed in the full Windows suite.
- 224/224 public frozen cases matched their expected verdicts and structured findings. All 224 reports were bound to their inputs. All 10 determinism pairs matched byte for byte.
- build123d and OCP each exported a nominal counterbore plate and a plate with counterbores 1 mm oversized. Both nominal plates passed and both oversized plates failed.

The 56 held-out cases were not rerun for v0.2.1.

See the [README](README.md) for the scope of a verdict and the [changelog](CHANGELOG.md) for the changes in this version.
