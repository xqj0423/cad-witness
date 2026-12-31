# CAD Witness v0.2.0 release notes

CAD Witness v0.2 adds counterbore and countersink verification for holes along ±Z with a coaxial through pilot. It checks the pilot and outer diameters, opening side, counterbore depth, and countersink included angle. Split cylindrical and conical walls are supported when their faces form the expected complete bore or recess.

The verifier reports corroborated missing and extra recessed holes as failures. Unrecognized recess structures remain unsupported. JSON written to stdout uses UTF-8, matching the bytes written by `--output`.

## Validation

- **224/224 public frozen cases** matched the original expectations. All 68 expected passes passed, all 138 defects had the expected structured findings, and all 18 rejects matched the expected exit and reason. All 224 reports were bound to both inputs and all 10 determinism pairs matched byte for byte.
- **21/21 adversarial cases** matched expectations, with one passing control, 17 detected defects, and three unsupported axis cases.
- **6/6 SolidWorks-exported STEP fixtures** matched expectations, including split bore and recess walls.
- **562 tests passed** in the full Windows test suite.

The 56 held-out cases were not rerun for v0.2.

See the [README](README.md) for the scope of a verdict and the [changelog](CHANGELOG.md) for the changes in this version.
