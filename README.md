<!-- mcp-name: io.github.xqj0423/cad-witness -->
# CAD Witness

CAD Witness verifies only the local geometry that the engineering specification declares for a delivered STEP model, covering dimensions, hole positions, hole diameters, topology, and solid validity. Hole checks are limited to ±Z. It runs offline after installation and produces a JSON report with measured evidence, a verdict, and SHA-256 bindings to the two inputs.

## Why this exists

Of the 27 controlled error cases in [brep-witness-bench](https://github.com/xqj0423/brep-witness-bench), checking volume alone missed 14 (51.9%). Checking volume and bounding box still missed 12 (44.4%). These are aggregate miss rates from a self-built, controlled sample set, not a public benchmark.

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
6. **Completeness (optional, closed mode).** When the specification sets `"completeness": "closed"`, every face surface observed by Worker B must be accounted for by the surfaces derivable from the specification, and whole-part volume, total surface area, and centroid must stay within conservative derived intervals. The default is `"completeness": "open"`, which records `completeness: not_verified` and leaves the verdict to the five checks above.

The verifier covers rectangular plates and circular flanges in millimeters with an explicit coordinate system. It checks through holes, flat-bottom blind holes, counterbores, and countersinks along ±Z. Counterbores and countersinks require a coaxial through pilot and can open from either side. Side and angled holes outside the supported axis tolerance are unsupported.

A `PASS` applies only to the specified local geometry checks and tolerances. Overall design correctness, structural strength, manufacturability, assembly fit, and GD&T compliance remain outside its scope. Optional items omitted from the spec are marked `not_verified`.

For rounded outer outlines, hole positions and diameters can be judged independently, but a plate with otherwise conforming holes remains UNSUPPORTED overall because corner-radius specifications are not yet supported.
This is limited to complete through-holes clear of the corners; blind holes, counterbores, and countersinks on rounded plates remain UNSUPPORTED.

Both observation pipelines use the Open CASCADE (OCCT) kernel family in separate subprocesses. CAD Witness makes no claim of independent geometry kernels, SolidWorks compatibility, or native SolidWorks editability.

Faceted or tessellated hole walls are polygonal approximations. The current checks need analytic cylindrical or conical surfaces to verify hole positions and diameters. Re-export as analytic B-Rep STEP or rebuild the holes with analytic cylindrical faces before verifying again. In a mixed model, analytic holes can be checked within the usual scope, and the remaining faceted geometry is still subject to the same limits. An `UNSUPPORTED` report with an explicit `FACETED_BREP_SHAPE_REPRESENTATION` entity includes a `faceted_geometry` warning in JSON and in the text summary (`verify --explain`).

If you get an `UNSUPPORTED` verdict, open an issue using the [unsupported geometry template](https://github.com/xqj0423/cad-witness/issues/new?template=unsupported-geometry.yml).

## Completeness (closed-world surface accounting)

The sixth check slot is `completeness`. The specification field `completeness` accepts `"open"` (default) or `"closed"`.

- **`open` (default).** The report records `completeness` as `not_verified`, and the overall verdict is computed from the five base checks only. This is backward compatible with existing specifications, and a `PASS` proves only those five checks. Features outside those checks, such as an otherwise unaccounted corner chamfer, can still pass in open mode; this is a known limitation of the default mode.
- **`closed`.** Worker B's surface manifest is matched against surface groups derived from the specification under the declared tolerances. Unaccounted observed surface area above `max(0.5 mm^2, 1e-4 × total observed surface area)` makes `completeness` `FAIL`. Ambiguous assignment, unsupported expectation derivation, a missing surface manifest, or a Worker B failure makes it `UNSUPPORTED`. Volume, total area, and centroid checks against the conservative derived intervals are completeness sub-evidence using the same guard/straddle rules: outside the interval beyond the measurement guard is `FAIL`, straddling into the guard band is `UNSUPPORTED`. A closed-mode `PASS` therefore proves both the five base checks and that the observed surfaces are accounted for within the declared property tolerances and intervals. Closed-mode completeness `FAIL` takes the same priority as the other checks, so it overrides an `UNSUPPORTED` base check.

The completeness check has one observation source: **Worker B** (`brep-witness-bench` / `cadquery-ocp`) only. Worker A does not expose the full face list, so completeness is not a dual-source cross-check. It is a surface-accounting check for the derivable specification scope (rectangular plates and circular flanges), not a general quality inspection and not an auto-fix or repair step.

A closed specification is the same specification with the explicit field added; the open flange example remains unchanged. A closed copy is included at `examples/flange_100x15_6h/flange_100x15_6h.closed.spec.json`:

```json
{
  "schema_version": "0.1",
  "part_id": "FLANGE-100x15-6H",
  "units": "mm",
  "coordinate_system": {
    "handedness": "right_handed",
    "datum_name": "flange_center_bottom_z",
    "origin_mm": [0.0, 0.0, 0.0],
    "x_axis": [1.0, 0.0, 0.0],
    "y_axis": [0.0, 1.0, 0.0],
    "z_axis": [0.0, 0.0, 1.0]
  },
  "part_type": "circular_flange",
  "dimensions": {
    "outer_diameter_mm": 100.0,
    "thickness_mm": 15.0,
    "center_xy_mm": [0.0, 0.0],
    "z_min_mm": 0.0,
    "tolerances": {"outer_diameter_mm": 0.05, "thickness_mm": 0.05, "center_xy_mm": 0.05}
  },
  "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05},
  "holes": [
    {"id": "H1", "x_mm": 37.5, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H2", "x_mm": 18.75, "y_mm": 32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H3", "x_mm": -18.75, "y_mm": 32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H4", "x_mm": -37.5, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H5", "x_mm": -18.75, "y_mm": -32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H6", "x_mm": 18.75, "y_mm": -32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"}
  ],
  "completeness": "closed",
  "topology": {"solid_count": 1, "require_closed_shell": true}
}
```

Run it with:

~~~sh
cad-witness verify examples/flange_100x15_6h/flange_100x15_6h.step --spec examples/flange_100x15_6h/flange_100x15_6h.closed.spec.json --json --deterministic
~~~

## Install

CAD Witness requires **Python 3.12+**. Check your active Python version first—if your system default is Python 3.11 or earlier, `pip` will fail to resolve the package.

```sh
python --version
```

On Windows, list installed Python versions with:

```powershell
py -0p
```

If your default Python is below 3.12, create and activate a Python 3.12 virtual environment before installing:

- **Windows (with Python 3.12 installed via the `py` launcher):**

  ```powershell
  py -3.12 -m venv .venv
  .\.venv\Scripts\Activate.ps1
  ```

- **Linux or Windows with [`uv`](https://docs.astral.sh/uv/) (downloads Python 3.12 if needed):**

  ```sh
  uv venv --python 3.12 .venv
  # Linux: source .venv/bin/activate
  # Windows PowerShell: .\.venv\Scripts\Activate.ps1
  ```

Then install from PyPI inside the activated Python 3.12+ environment:

```sh
pip install cad-witness==0.5.1
```

Pinning `==0.5.1` matches the `v0.5.1` repository tag and examples below. To install the latest release instead, omit `==0.5.1`, check `cad-witness --version`, and pass the matching `v<version>` tag when cloning examples.

**Install size, duration, and temporary disk space:** The OCCT geometry dependencies are large. An uncached install of `cad-witness[mcp]==0.5.1` takes roughly **10 minutes** (depending on network speed) and produces a virtual environment of roughly **1.9 GB**. If your default temporary directory is small (for example, a small `tmpfs` in a container or CI runner), `pip` unpacking can fail with `No space left on device`. Point `TMPDIR` on Linux (or `TEMP` and `TMP` on Windows) to a disk with ample free space before installing:

```sh
# Linux
TMPDIR=/path/to/large/tmp pip install cad-witness==0.5.1
```

```powershell
# Windows PowerShell
$env:TEMP = $env:TMP = "D:\tmp"
pip install cad-witness==0.5.1
```

### Reproduce a FAIL

Clone the matching `v0.5.1` tag to verify the committed motor flange with hole H2 shifted 2 mm radially outward. Keep the cloned tag aligned with your installed `cad-witness` version so the sample STEP files and specs match the verifier (if you installed another release, replace `v0.5.1` with that release tag).

```sh
git clone --branch v0.5.1 --depth 1 https://github.com/xqj0423/cad-witness.git
cd cad-witness
cad-witness verify examples/motor-flange-closed-loop/artifacts/01_flange_defective.step --spec examples/motor-flange-closed-loop/specs/motor_flange_100x15_6x8_pcd80.spec.json
```

The command returns `FAIL` with exit code `1`. The output includes these lines.

```text
  - hole_positions: fail
    * hole H2 [fail]: position | H2: signed XY deviation X +1 mm, Y +1.73205080757 mm. move X -1 mm and Y -1.73205080757 mm to nominal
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

## Writing a spec from an engineering drawing

To verify your own STEP model, translate the drawing's nominal dimensions, datum, hole callouts, and tolerances into a spec JSON file. This walkthrough uses the smallest committed example in the repository, [`examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step`](examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step), because a rectangular plate with two holes requires the fewest fields.

### 1. Engineering drawing callouts

Suppose the engineering drawing specifies the following part in millimeters (`mm`):

| Feature | Drawing callout | Tolerance |
| --- | --- | --- |
| Part ID | `PLATE-80x60x12-MIXED` | — |
| Outer envelope (L × W) | `80.0 mm × 60.0 mm` | `±0.05 mm` |
| Thickness | `12.0 mm` | `±0.05 mm` |
| Datum / origin | Bottom-left corner on the lower face: `+X` along length, `+Y` along width, `+Z` up through thickness | — |
| Hole `H1` | `Ø10.0 mm` through hole, axis along `Z`, `20.0 mm` from left edge (`X = 0`), `30.0 mm` from front edge (`Y = 0`) | Position `±0.05 mm`, diameter `±0.05 mm` |
| Hole `H2` | `Ø8.0 mm` flat-bottom blind hole, depth `6.0 mm` from top face (`+Z`), `40.0 mm` right of `H1` (`60.0 mm` from left edge), `30.0 mm` from front edge | Position `±0.05 mm`, diameter `±0.05 mm`, depth `±0.05 mm` |

### 2. Origin, axis directions, and hole coordinates

CAD Witness checks the STEP model's world coordinates directly; it does not auto-center, auto-rotate, or mirror a part to make it pass.

- **Axes:** `coordinate_system` must be right-handed with canonical unit axes (`x_axis: [1.0, 0.0, 0.0]`, `y_axis: [0.0, 1.0, 0.0]`, `z_axis: [0.0, 0.0, 1.0]`).
- **Origin:** For a `rectangular_plate`, `coordinate_system.origin_mm` must equal `dimensions.bbox_min_mm`—the minimum corner `[x_min, y_min, z_min]` of the plate in the exported STEP file. Here the plate spans `X ∈ [0, 80]`, `Y ∈ [0, 60]`, `Z ∈ [0, 12]`, so both `origin_mm` and `bbox_min_mm` are `[0.0, 0.0, 0.0]`. (If your CAD model is centered at the XY origin instead, set both to `[-40.0, -30.0, 0.0]` and shift hole coordinates by the same offset.)
- **Hole XY coordinates:** Measure each hole center in that same coordinate frame:
  - `H1`: `20.0 mm` from `X = 0` and centered on the `60.0 mm` width (`60.0 / 2 = 30.0`) → `x_mm: 20.0`, `y_mm: 30.0`.
  - `H2`: `40.0 mm` to the right of `H1` (`20.0 + 40.0 = 60.0`) at the same `Y` → `x_mm: 60.0`, `y_mm: 30.0`.
  - For a `circular_flange` with pitch-circle diameter `PCD`, place `origin_mm` at `[center_x, center_y, z_min]` and expand each hole as `x_mm = center_x + (PCD / 2) * cos(θ)`, `y_mm = center_y + (PCD / 2) * sin(θ)` (see [`examples/flange_100x15_6h/flange_100x15_6h.spec.json`](examples/flange_100x15_6h/flange_100x15_6h.spec.json) and the [schema reference](docs/schema-reference.md)).

### 3. Field-by-field mapping

| Spec field | Value in example | Source on drawing |
| --- | --- | --- |
| `schema_version` | `"0.1"` | Fixed spec schema version (`"0.1"`). |
| `part_id` | `"PLATE-80x60x12-MIXED"` | Drawing title block part number / identifier. |
| `units` | `"mm"` | Drawing unit (`"mm"` only; other units exit `2`). |
| `coordinate_system.handedness` | `"right_handed"` | Fixed right-handed Cartesian frame. |
| `coordinate_system.datum_name` | `"plate_min_corner_bottom_z"` | Label naming the drawing datum (any non-blank string). |
| `coordinate_system.origin_mm` | `[0.0, 0.0, 0.0]` | Minimum bounding-box corner `[x_min, y_min, z_min]` of the plate in the STEP file; must equal `dimensions.bbox_min_mm`. |
| `coordinate_system.x_axis`, `y_axis`, `z_axis` | `[1,0,0]`, `[0,1,0]`, `[0,0,1]` | Canonical right-handed unit axes (`+X` length, `+Y` width, `+Z` thickness). |
| `part_type` | `"rectangular_plate"` | Outer shape family (`"rectangular_plate"` or `"circular_flange"`). |
| `dimensions.length_x_mm` / `width_y_mm` / `thickness_mm` | `80.0` / `60.0` / `12.0` | Nominal outer length (X), width (Y), and thickness (Z). |
| `dimensions.bbox_min_mm` | `[0.0, 0.0, 0.0]` | Lower-left-bottom corner of the plate in STEP world coordinates. |
| `dimensions.tolerances.envelope_mm` / `thickness_mm` | `0.05` / `0.05` | Symmetric `±` drawing tolerances on X/Y outer envelope and Z thickness. |
| `hole_tolerances.position_mm` / `diameter_mm` / `depth_mm` | `0.05` / `0.05` / `0.05` | Default radial XY position, diameter, and blind-hole depth tolerances applied to all holes unless overridden per hole. |
| `holes[].id` | `"H1"`, `"H2"` | Unique hole labels from the drawing or hole table. |
| `holes[].x_mm`, `y_mm` | `(20.0, 30.0)`, `(60.0, 30.0)` | Nominal hole center coordinates in the declared coordinate frame. |
| `holes[].axis` | `"+Z"` | Bore axis direction (`"+Z"` or `"-Z"` only). |
| `holes[].diameter_mm` | `10.0`, `8.0` | Nominal hole diameters (`Ø10.0`, `Ø8.0`). |
| `holes[].kind` | `"through"`, `"blind"` | Hole type (`"through"`, `"blind"`, `"counterbore"`, or `"countersink"`). |
| `holes[].depth_mm`, `opening` | `6.0`, `"+Z"` (on `H2` only) | Required for blind holes: nominal depth from the opening face (`< thickness_mm`) and which face it opens from (`"+Z"` top or `"-Z"` bottom). Omit on through holes. |

### 4. Complete spec JSON and verification run

Save the following JSON as `my_plate.spec.json` (it defines the same specification as [`examples/plate_80x60x12_mixed/plate_80x60x12_mixed.spec.json`](examples/plate_80x60x12_mixed/plate_80x60x12_mixed.spec.json)):

```json
{
  "schema_version": "0.1",
  "part_id": "PLATE-80x60x12-MIXED",
  "units": "mm",
  "coordinate_system": {
    "handedness": "right_handed",
    "datum_name": "plate_min_corner_bottom_z",
    "origin_mm": [0.0, 0.0, 0.0],
    "x_axis": [1.0, 0.0, 0.0],
    "y_axis": [0.0, 1.0, 0.0],
    "z_axis": [0.0, 0.0, 1.0]
  },
  "part_type": "rectangular_plate",
  "dimensions": {
    "length_x_mm": 80.0,
    "width_y_mm": 60.0,
    "thickness_mm": 12.0,
    "bbox_min_mm": [0.0, 0.0, 0.0],
    "tolerances": {
      "envelope_mm": 0.05,
      "thickness_mm": 0.05
    }
  },
  "hole_tolerances": {
    "position_mm": 0.05,
    "diameter_mm": 0.05,
    "depth_mm": 0.05
  },
  "holes": [
    {
      "id": "H1",
      "x_mm": 20.0,
      "y_mm": 30.0,
      "axis": "+Z",
      "diameter_mm": 10.0,
      "kind": "through"
    },
    {
      "id": "H2",
      "x_mm": 60.0,
      "y_mm": 30.0,
      "axis": "+Z",
      "diameter_mm": 8.0,
      "kind": "blind",
      "depth_mm": 6.0,
      "opening": "+Z"
    }
  ]
}
```

Run verification against the committed STEP file:

```sh
cad-witness verify examples/plate_80x60x12_mixed/plate_80x60x12_mixed.step --spec my_plate.spec.json
```

Observed output (`exit 0`):

```text
CAD Witness v0.5.1 | Verdict: PASS (exit 0)
STEP: plate_80x60x12_mixed.step (sha256=c767901ab704)
Spec: my_plate.spec.json (part_id=PLATE-80x60x12-MIXED, sha256=8854a0147d5a)
Checks:
  - dimensions: pass
  - hole_positions: pass
  - hole_diameters: pass
  - topology: pass
  - solid_validity: pass
  - completeness: not_verified (Open mode: completeness is not verified; the overall verdict uses the original five checks.)
Unverified warnings:
  - topology.face_count not declared in spec (not_verified).
  - topology.edge_count not declared in spec (not_verified).
```

### 5. Tolerances, completeness mode, and scope boundaries

- **Choosing tolerances:** Copy tolerances directly from the engineering drawing (general title-block tolerance or per-feature callout). Never widen tolerances just to turn a `FAIL` into a `PASS`—fix the STEP model instead. If one hole has a tighter callout than the rest, use per-hole overrides (`position_tolerance_mm`, `diameter_tolerance_mm`, `depth_tolerance_mm`, or `angle_tolerance_deg`) rather than loosening `hole_tolerances`.
- **`completeness` (`open` vs `closed`):** Omitting `completeness` uses the default `"open"`, which records `completeness: not_verified` and bases the verdict on the five base checks alone; extra undeclared geometry (such as an unexpected chamfer or cutout) can still pass in open mode. Add `"completeness": "closed"` when the entire part falls within the supported rectangular-plate or circular-flange scope and you want every surface observed by Worker B to be accounted for by the spec (along with derived whole-part volume, surface area, and centroid intervals). Note that `closed` mode is single-source (Worker B only) and fails or reports `UNSUPPORTED` if the STEP contains intentional features outside that scope.
- **Scope boundaries:** A `PASS` proves only that the declared local geometry satisfies the specified checks and tolerances; it does not establish overall design correctness, structural strength, manufacturability, assembly fit, or GD&T compliance. Hole checks support `±Z` axes only—side holes and angled holes return `UNSUPPORTED` (exit code `3`). For recessed holes (`counterbore`, `countersink`), `circular_flange` fields, and optional topology counts, see the [schema reference](docs/schema-reference.md).

## MCP server (stdio)

The optional MCP wrapper exposes verification to MCP clients over stdio. It is a thin adapter over `verify_step`: it exposes the same six check slots (five base checks plus optional completeness), returns the same verdicts and exit codes, and never edits STEP files.

Run directly with `uvx` (pass `--python 3.12` so machines whose default Python is 3.11 or earlier still build a Python 3.12 run environment):

```sh
uvx --python 3.12 --from "cad-witness[mcp]==0.5.1" cad-witness-mcp
```

Or install the optional dependency into an activated Python 3.12+ virtual environment:

```sh
pip install "cad-witness[mcp]==0.5.1"
```

Omit `==0.5.1` to use the latest release. Installing `cad-witness[mcp]` provides the `cad-witness-mcp` entry point; if the optional `mcp` dependency is missing, the entry point prints an install hint to stderr and exits nonzero.

Generic MCP client configuration using `uvx`:

```json
{
  "mcpServers": {
    "cad-witness": {
      "command": "uvx",
      "args": ["--python", "3.12", "--from", "cad-witness[mcp]==0.5.1", "cad-witness-mcp"]
    }
  }
}
```

Or, when `cad-witness[mcp]` is already installed in a Python 3.12+ virtual environment:

```json
{
  "mcpServers": {
    "cad-witness": {
      "command": "cad-witness-mcp",
      "args": []
    }
  }
}
```

Use the absolute path to the executable when it is not on `PATH`. The server uses stdio only: JSON-RPC on stdout, diagnostics on stderr. Tool paths may be Windows or POSIX paths. Relative paths resolve against the server process's current working directory, so absolute paths are recommended.

Tools and resources:

- `verify_step(step_path, spec_path=None, spec_json=None, deterministic=False, worker_timeout_s=None, include_full_report=False, report_output_path=None)` verifies one delivered STEP model against exactly one of `spec_path` or inline `spec_json`. It returns structured fields including `verdict`, `exit_code`, `summary_text`, per-check summaries, failures, unsupported items, unverified items, errors, input filenames and SHA-256 hashes, and `repair_hints`. Set `include_full_report=True` to attach the full report object. When `report_output_path` is supplied, the canonical JSON report is written atomically and must not alias an input file; otherwise no report file is written.
- `get_capabilities()` reports the wrapper version, the six check slots (including `completeness`), verdict-to-exit-code mapping, limitations, and spec schema version.
- Resource `cad-witness://spec-schema` returns the current specification JSON Schema.

Example agent loop:

1. Export the current model to STEP.
2. Call `verify_step` before delivery.
3. On `FAIL`, apply the reported `repair_hints` (for example, the signed `delta_x_mm` / `delta_y_mm` for a hole position) to the model, export STEP again, and call `verify_step` to re-verify.
4. Repeat until `PASS`, or stop for human review on `UNSUPPORTED` or `INPUT_ERROR`.

Each verification call takes seconds because it starts isolated OCCT worker subprocesses; the first call in a server process is slower than later calls. Calls within one server process are serialized, one verification at a time.

A `PASS` proves the five base checks and, when the specification sets `"completeness": "closed"`, also the completeness check under the supplied specification and tolerances; with the default `"open"` mode completeness is `not_verified`. Geometry omitted from the specification is not verified, and `UNSUPPORTED` never equals `PASS`. The wrapper only reads the STEP file and optionally writes a report; it does not edit STEP files.

## GitHub Action

Use the v0.5.1 Action on Windows and Linux runners. Other runner operating systems return exit code `2`. The first run can take several minutes to install the geometry dependencies. Later runs can reuse pip's download cache.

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
      - uses: xqj0423/cad-witness@v0.5.1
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

## v0.5.0 validation

CI runs the full suite and four GitHub Action self-tests on both Windows and Linux. The closed-mode STEP tests cover a passing rectangular baseline and flange, six shape variants that fail completeness, and two smaller failures (a small pit and a fine chamfer). The open-mode tests check the original five-check verdicts. The 56 held-out cases were not rerun.

See the [release notes](RELEASE_NOTES.md) for the validation breakdown and the [changelog](CHANGELOG.md) for changes by version. See the [third-party notices](THIRD-PARTY-NOTICES) for dependencies and calibration credits, and the [license](LICENSE) for the CAD Witness software.

## Community

CAD Witness acknowledges the [LINUX DO](https://linux.do) community, where the project is shared for discussion and feedback.
