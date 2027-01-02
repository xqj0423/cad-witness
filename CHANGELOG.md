# Changelog

## Unreleased

- Added a `faceted_geometry` warning with re-export guidance for `UNSUPPORTED` faceted B-Rep STEP files in JSON reports and `verify --explain` output.

## 0.5.1

- Added the MCP Registry ownership marker and `server.json` metadata for CAD Witness. Verification semantics are unchanged.

## 0.4.1

- Closed a false PASS for notched plates with the same bounding box as a declared rectangle: both end caps must be true four-corner axis-aligned rectangles for dimensions to PASS.
- Preserve independently corroborated hole position and diameter evidence when a rounded outer outline is unsupported, so a misplaced through-hole can still FAIL and identify its signed delta; a correct rounded plate remains UNSUPPORTED overall because corner-radius specifications are not supported.
- Rounded outlines admit only complete through-holes clear of the corners. Blind and recessed holes on rounded plates and unresolved or conflicting hole evidence remain UNSUPPORTED.
- All 638 local tests passed, including 10 real stdio MCP tests. The 56 held-out cases were not rerun.

## 0.4.0

- Added the optional stdio MCP server `cad-witness-mcp` with `verify_step`, `get_capabilities`, and the `cad-witness://spec-schema` resource; install with `pip install "cad-witness[mcp]"`.
- MCP results reuse the existing verification reports without changing the five checks, tolerances, or verdict semantics: `PASS` still covers only the five declared checks, and `UNSUPPORTED` never equals `PASS`.
- MCP tool calls are serialized in one server process, while each verification still runs the isolated worker subprocesses; the core install remains unchanged.
- The platform CI matrix collects 623 tests per runner, including 10 real stdio MCP tests. The 56 held-out cases were not rerun.

## 0.3.1

- Added Linux support for the CLI and GitHub Action, with full package checks and four Action self-tests on Windows and Linux.
- Deeply nested JSON specifications now receive the same `SPEC_PARSE_ERROR` diagnostic across platforms.
- Prepared the first PyPI release with project metadata and a release-triggered Trusted Publishing workflow.
- The platform CI matrix collects 609 tests per runner. The 56 held-out cases were not rerun.

## 0.3.0

- Added a GitHub Action for single-part and batch STEP verification on `windows-latest`, with configurable verdict gates, JSON report artifacts, and findings counts in the job summary.
- Added a pull-request and manual Action self-test for passing, failing, missing-input, and allowed-failure runs.

## 0.2.1

- Report file write failures now return `INPUT_ERROR` (exit 2) with `OUTPUT_WRITE_ERROR`.
- Fixed a numerical probe failure that could mark a counterbore plate far from the STEP origin as unsupported. Verification still compares measurements in STEP coordinates.

## 0.2.0

- Added verification for counterbores and countersinks along ±Z with a coaxial through pilot.
- Fixed recognition of recessed holes in SolidWorks STEP exports whose cylindrical walls are split into 180° faces, including supported split shoulders and conical walls.
- Fixed missing and extra recessed hole counts so corroborated count differences return `FAIL` (exit 1).
- Fixed JSON stdout encoding on Windows and other non-UTF-8 locales. Redirected JSON uses the same UTF-8 bytes as `--output`.

## 0.1.0

- Initial STEP verification for rectangular plates and circular flanges, with dimensions, hole positions and diameters, topology, and solid validity checks.
