# Specification & Report Schema Reference (v0.1)

Machine-readable JSON Schemas (Draft 2020-12) are exported at:
- `schemas/spec.v0.1.schema.json`
- `schemas/report.v0.1.schema.json`

## 1. Specification v0.1 (`spec.v0.1.schema.json`)

- **Formats**: JSON (required) or YAML (`.yaml`/`.yml`, optional). Duplicate keys are rejected (exit code `2`).
- **Unknown fields**: Forbidden (`extra="forbid"`).
- **Mandatory fields**:
  - `schema_version`: `"0.1"`
  - `part_id`: non-empty string
  - `units`: `"mm"` ONLY (any other unit such as `"inch"`, `"m"`, `"cm"` exits with code `2`)
  - `coordinate_system`: `handedness: "right_handed"`, non-blank `datum_name`, `origin_mm: [x,y,z]`, canonical unit axes `x_axis: [1,0,0]`, `y_axis: [0,1,0]`, `z_axis: [0,0,1]`
  - `part_type`: `"rectangular_plate"` or `"circular_flange"`
  - `dimensions`:
    - For `rectangular_plate`: `length_x_mm`, `width_y_mm`, `thickness_mm`, `bbox_min_mm`, and `tolerances: {envelope_mm, thickness_mm}`
    - For `circular_flange`: `outer_diameter_mm`, `thickness_mm`, `center_xy_mm`, `z_min_mm`, and `tolerances: {outer_diameter_mm, thickness_mm, center_xy_mm}`
  - `holes`: **explicit array** (`[]` means zero holes; omitting `holes` exits with code `2`). Each entry requires unique `id`, `x_mm`, `y_mm`, `axis` (strict enum `"+Z"` or `"-Z"`), `diameter_mm`, `kind` (`"through"` | `"blind"`). Blind holes additionally require `depth_mm` (`< thickness_mm`) and `opening` (`"+Z"` | `"-Z"`). Every hole must have explicit position, diameter, and (for blind) depth tolerances via per-hole fields or `hole_tolerances`.
- **Optional fields with explicit defaults**:
  - `topology.solid_count`: defaults to `1` when omitted (explicitly documented and echoed in report).
  - `topology.require_closed_shell`: is fixed to `true`.
  - `topology.face_count` / `topology.edge_count`: omitted (`null`) by default -> marked `not_verified` (measured counts appear when available). Do **not** set on split-face equivalence specimens.
  - `comparison_policy.float_guard_mm`: exactly `1e-9` mm (`closed_interval`).


### Cross-field validation

Use only the fields and tolerance names for the selected part branch. Omit fields belonging to the other branch, even when their value would be null. Through holes omit `depth_mm`. Blind holes declare `depth_mm` and `opening` and resolve a finite, nonnegative depth tolerance from their own override or `hole_tolerances.depth_mm`. `envelope_mm` covers both rectangular length and width. The origin is the rectangular minimum bounding-box corner or the circular flange's axis center on the bottom plane. Validity and topology closure switches are fixed to `true`. The float guard is exactly `1e-9 mm`.

Draft 2020-12 enforces field presence, branch exclusions, value ranges, canonical axes and fixed policy values. Python additionally checks comparisons between instance values, including datum equality, blind depth less than thickness, unique hole IDs, and resolved report evidence. The report model rechecks its invariants immediately before writing both single and batch reports. Treat pre-rounded upstream values as telemetry.

### Example 1: Circular Flange (`Ø100 × 15 mm`, 6 equally spaced Ø9 mm mounting holes on PCD 75 mm)

```json
{
  "schema_version": "0.1",
  "part_id": "FLANGE-100x15-6H",
  "description": "Circular flange OD 100mm, thickness 15mm, 6 equally spaced mounting holes",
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
    "tolerances": {
      "outer_diameter_mm": 0.05,
      "thickness_mm": 0.05,
      "center_xy_mm": 0.05
    }
  },
  "hole_tolerances": {
    "position_mm": 0.05,
    "diameter_mm": 0.05
  },
  "holes": [
    {"id": "H1", "x_mm": 37.5, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H2", "x_mm": 18.75, "y_mm": 32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H3", "x_mm": -18.75, "y_mm": 32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H4", "x_mm": -37.5, "y_mm": 0.0, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H5", "x_mm": -18.75, "y_mm": -32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"},
    {"id": "H6", "x_mm": 18.75, "y_mm": -32.475953, "axis": "+Z", "diameter_mm": 9.0, "kind": "through"}
  ],
  "topology": {
    "solid_count": 1,
    "require_closed_shell": true
  }
}
```

### Example 2: Rectangular Plate with Through + Flat-Bottom Blind Hole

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
    {"id": "H1", "x_mm": 20.0, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 10.0, "kind": "through"},
    {"id": "H2", "x_mm": 60.0, "y_mm": 30.0, "axis": "+Z", "diameter_mm": 8.0, "kind": "blind", "depth_mm": 6.0, "opening": "+Z"}
  ]
}
```

---

## 2. Report v0.1 (`report.v0.1.schema.json`)

Every single-part report contains:
- `schema_version`: `"0.1"`
- `deterministic`: `bool` (`--deterministic` sets `timing_ms=null` and `worker_diagnostics.*.elapsed_ms=null`, ensuring byte-for-byte identical UTF-8 JSON across repeated runs)
- `tool_version` & `dependency_versions` (`python`, `cadparts-witness`, `brep-witness-bench`, `cadquery-ocp`, `build123d`, `nanocct`, `pydantic`, `jsonschema`, `PyYAML`, `scipy`)
- `policy`: `boundary_rule`, `float_guard_mm` (`1e-9`), `float_guard_note`, `dual_source_conflict_threshold_mm` (`0.001`)
- `inputs`: privacy-safe filename labels (no absolute paths), `step_sha256`, `spec_sha256`, `part_id`, `step_schema`, `step_length_unit`
- `verdict` (`PASS` | `FAIL` | `UNSUPPORTED` | `INPUT_ERROR` | `INTERNAL_ERROR`) & matching `exit_code` (`0` | `1` | `2` | `3` | `4`)
- `checks`: all five structured checks (`dimensions`, `hole_positions`, `hole_diameters`, `topology`, `solid_validity`); `topology.measured` records observed face count and unique edge count when available, with `edge_occurrence_count` for the upstream explorer count
- `unverified_items`, `unverified_warnings`, `limitations`
- `worker_diagnostics`: `worker_a` and `worker_b` (`ran`, `status`, `exit_code`, `timed_out`, `stderr_sha256`, `error_summary`, `elapsed_ms`, `observed_step_sha256`, `observation`)
- `errors` & `summary_text`

A formal non-input-error report is bound to the parsed spec and its exact input-byte digest. `derive_spec_expectations` yields canonical dimension, hole and topology expectations for a verifier. `serialize_report_json` verifies the independent binding and requires an index-aligned binding list for a batch. Exact Decimal raw-delta checks and comparisons to the bound spec run in Python. JSON Schema validates the report structure and constraints expressible within the document.

Worker B's report observation has separate `inspection` and `supplement` objects. Measurements refer to this observation of the same STEP bytes. A measured hole finding supplies independent Worker A and Worker B indices when a source has multiple candidates. Index zero may be implicit for a single candidate. Position and diameter entries for the same nominal hole must refer to the same pair. A recorded failure requires a measurement outside its acceptance rule or a documented missing or extra feature. A check that did not run carries no geometry findings.

Each check earns its own `PASS`. A passing check must fully cover its specification even when another check makes the report `FAIL` or `UNSUPPORTED`. A matched source index belongs to one nominal hole across both tables. Extra holes may reference only unused Worker B indices.

For measured dimensions, the report checks the available cap spans, bounding-box extents and applicable cylindrical measurements independently against the tolerance boundary. A disagreement above the dual-source threshold or on opposite sides of the boundary makes that dimension unsupported. Raw cylinder and shell flags must also follow the recorded coverage, area, cap and shell evidence.
