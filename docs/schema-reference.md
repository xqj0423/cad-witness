# Specification & Report Schema Reference (v0.1)

Machine-readable JSON Schemas (Draft 2020-12) are exported at:
- `schemas/spec.v0.1.schema.json`
- `schemas/report.v0.2.schema.json` (current report schema; `report.v0.1.schema.json` remains frozen for old reports)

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
  - `holes`: **explicit array** (`[]` means zero holes; omitting `holes` exits with code `2`). Each entry requires unique `id`, `x_mm`, `y_mm`, `axis` (strict enum `"+Z"` or `"-Z"`), `diameter_mm`, and `kind` (`"through"` | `"blind"` | `"counterbore"` | `"countersink"`). Blind holes additionally require `depth_mm` (`< thickness_mm`) and `opening` (`"+Z"` | `"-Z"`). Every hole must have explicit position, diameter, and applicable depth or angle tolerances via per-hole fields or `hole_tolerances`.
- **Optional fields with explicit defaults**:
  - `topology.solid_count`: defaults to `1` when omitted (explicitly documented and echoed in report).
  - `topology.require_closed_shell`: is fixed to `true`.
  - `topology.face_count` / `topology.edge_count`: omitted (`null`) by default -> marked `not_verified` (measured counts appear when available). Do **not** set on split-face equivalence specimens.
  - `comparison_policy.float_guard_mm`: exactly `1e-9` mm (`closed_interval`).
  - `completeness`: `"open"` (default, preserves the five-check contract and records completeness as `not_verified`) or `"closed"` (adds closed-world surface accounting as the sixth check, sourced only from Worker B).


### Recessed through holes

CAD Witness v0.2 accepts `counterbore` and `countersink` with the existing `schema_version` of `"0.1"`. Keep the same `id`, `x_mm`, `y_mm`, and `axis` as a through hole. The smaller through diameter is always `diameter_mm`. Set `opening` to the end with the larger diameter, `"+Z"` for the upper face or `"-Z"` for the lower face.

- A `counterbore` requires `counterbore_diameter_mm > diameter_mm` and `0 < counterbore_depth_mm < thickness_mm`. Depth runs from the opening to the flat annular shoulder.
- A `countersink` requires `countersink_diameter_mm > diameter_mm` and an **included** `countersink_angle_deg` strictly between 0° and 180°. The derived depth `(countersink_diameter_mm - diameter_mm) / (2 × tan(countersink_angle_deg / 2))`, with the angle in degrees, must be less than `thickness_mm`. Omit `depth_mm` and `counterbore_depth_mm` for a countersink (`depth_tolerance_mm` only applies to `blind` and `counterbore` holes and is ignored if supplied on `through` or `countersink` holes).
- Use `hole_tolerances.position_mm` for radial XY deviation and `diameter_mm` for both diameters. Use `depth_mm` for counterbore depth and `angle_deg` for the full countersink angle. Per-hole `position_tolerance_mm`, `diameter_tolerance_mm`, `depth_tolerance_mm` and `angle_tolerance_deg` override the applicable defaults (setting a per-hole tolerance override to `null` falls back to the corresponding default in `hole_tolerances`, when present). All applicable tolerances must be explicit and nonnegative.

For example, replace `hole_tolerances` and `holes` in the 12 mm plate in Example 2 with these fields. The lower countersink has a derived depth of 3 mm.

```json
{
  "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05, "depth_mm": 0.05, "angle_deg": 0.5},
  "holes": [
    {
      "id": "H1", "kind": "counterbore", "x_mm": 20, "y_mm": 30, "axis": "+Z",
      "diameter_mm": 8, "counterbore_diameter_mm": 14, "counterbore_depth_mm": 4, "opening": "+Z"
    },
    {
      "id": "H2", "kind": "countersink", "x_mm": 60, "y_mm": 30, "axis": "+Z",
      "diameter_mm": 8, "countersink_diameter_mm": 14, "countersink_angle_deg": 90, "opening": "-Z",
      "angle_tolerance_deg": 0.25
    }
  ]
}
```

Python validates the diameter and thickness comparisons at input time (exit 2). Both workers must identify a through pilot and a coaxial recess. Worker B checks the shared circular rims of the annular shoulder (including single-face shoulders and coplanar, same-normal-sign split shoulders connected across linear seams) or conical face and the span between external caps. An unrecognized structure or a minimum-cost XY assignment that pairs different hole kinds involving a recess is unsupported (exit 3). When both workers confirm the observed holes and the assignment identifies a missing or extra hole, the hole count fails (exit 1), including for recessed holes. A recognized hole with an out-of-tolerance measurement or reversed opening also fails (exit 1).

### Cross-field validation

Use only the fields and tolerance names for the selected part branch. Omit fields belonging to the other branch, even when their value would be null. Through holes omit `depth_mm`. Blind holes declare `depth_mm` and `opening` and resolve a finite, nonnegative depth tolerance from their own override or `hole_tolerances.depth_mm`. Recessed through holes (`counterbore` and `countersink`, detailed in *Recessed through holes* above) declare `opening`, require outer diameter strictly greater than `diameter_mm` and counterbore depth or derived countersink depth strictly less than `thickness_mm`, forbid fields belonging to other hole kinds, and resolve explicit nonnegative `depth_tolerance_mm` (for `counterbore`) or `angle_tolerance_deg` (for `countersink`) from either the per-hole override or `hole_tolerances`. `envelope_mm` covers both rectangular length and width. The origin is the rectangular minimum bounding-box corner or the circular flange's axis center on the bottom plane. Validity and topology closure switches are fixed to `true`. The float guard is exactly `1e-9 mm`.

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

## 2. Report v0.2 (`report.v0.2.schema.json`)

Every single-part report contains:
- `schema_version`: `"0.2"`
- `deterministic`: `bool` (`--deterministic` sets `timing_ms=null` and `worker_diagnostics.*.elapsed_ms=null`, ensuring byte-for-byte identical UTF-8 JSON across repeated runs)
- `tool_version` & `dependency_versions` (`python`, `cadparts-witness`, `brep-witness-bench`, `cadquery-ocp`, `build123d`, `nanocct`, `pydantic`, `jsonschema`, `PyYAML`, `scipy`)
- `policy`: `boundary_rule`, `float_guard_mm` (`1e-9`), `float_guard_note`, `dual_source_conflict_threshold_mm` (`0.001`)
- `inputs`: privacy-safe filename labels (no absolute paths), `step_sha256`, `spec_sha256`, `part_id`, `step_schema`, `step_length_unit`
- `verdict` (`PASS` | `FAIL` | `UNSUPPORTED` | `INPUT_ERROR` | `INTERNAL_ERROR`) & matching `exit_code` (`0` | `1` | `2` | `3` | `4`)
- `checks`: the five base structured checks (`dimensions`, `hole_positions`, `hole_diameters`, `topology`, `solid_validity`) plus `completeness`. `topology.measured` records observed face count and unique edge count when available, with `edge_occurrence_count` for the upstream explorer count. `completeness` records `mode` (`open`/`closed`), `status`, the single-source Worker B declaration (`observation_source`, `source_limitation`), `unaccounted_groups` (surface type, area, centroid, bounding box), `unaccounted_area_mm2`, the applied thresholds (`gate_mm2`, `threshold_abs_mm2`, `threshold_rel`), tiny-face aggregate statistics, deficit evidence, ambiguity reasons, and the four whole-part interval comparisons. In `open` mode it is `not_verified` with empty evidence; in `closed` mode it participates in the overall verdict.
- `unverified_items`, `unverified_warnings`, `limitations`
- `worker_diagnostics`: `worker_a` and `worker_b` (`ran`, `status`, `exit_code`, `timed_out`, `stderr_sha256`, `error_summary`, `elapsed_ms`, `observed_step_sha256`, `observation`). Worker B's `supplement.surface_manifest` is included in the report as completeness evidence; it is the sole observation source for the completeness check.
- `errors` & `summary_text`

A formal non-input-error report is bound to the parsed spec and its exact input-byte digest. `derive_spec_expectations` yields canonical dimension, hole and topology expectations for a verifier. `serialize_report_json` verifies the independent binding and requires an index-aligned binding list for a batch. Exact Decimal raw-delta checks and comparisons to the bound spec run in Python. JSON Schema validates the report structure and constraints expressible within the document.

Worker B's report observation has separate `inspection` and `supplement` objects. Measurements refer to this observation of the same STEP bytes. A measured hole finding supplies independent Worker A and Worker B indices when a source has multiple candidates. Index zero may be implicit for a single candidate. Position and diameter entries for the same nominal hole must refer to the same pair. A recorded failure requires a measurement outside its acceptance rule or a documented missing or extra feature. A check that did not run carries no geometry findings.

For recessed holes, `hole_diameters` retains `expected_mm`, `actual_mm`, `delta_mm` and `tolerance_mm` for the pilot. The larger diameter uses `expected_outer_diameter_mm`, `actual_outer_diameter_mm`, `delta_outer_diameter_mm` and `outer_diameter_tolerance_mm`. The `hole_positions` entry records XY and opening, plus the existing depth fields for a counterbore or `expected_angle_deg`, `actual_angle_deg`, `delta_angle_deg` and `angle_tolerance_deg` for a countersink. The cone half-angle is compared with half the specified full angle and half its tolerance. Reports use full angles and signed scalar deltas (actual minus expected). For non-recessed (`through` / `blind`) holes, serialization omits the default (`null`/`0`) recessed-only fields (`expected_angle_deg`, `actual_angle_deg`, `delta_angle_deg`, `angle_tolerance_deg` on `HolePositionEvidence`; `expected_outer_diameter_mm`, `actual_outer_diameter_mm`, `delta_outer_diameter_mm`, `outer_diameter_tolerance_mm` on `HoleDiameterEvidence`; and `outer_diameter_mm`, `recess_depth_mm`, `recess_face_count`, `semi_angle_deg` on non-recessed `RawHoleObservation`). Report schema v0.2 is the current contract; strict validation recomputes completeness from the bound specification and raw Worker B observation so fabricated completeness evidence cannot pass.

In Worker B’s `supplement.raw_holes`, recessed holes additionally record `outer_diameter_mm`, `recess_depth_mm`, `recess_face_count`, and (for `countersink`) `semi_angle_deg`. `face_count` counts the pilot cylinder faces and `recess_face_count` counts the wider cylinder or cone faces (omitted on serialized ordinary holes, defaulting to zero in the model). Split recess walls must share an axis and axial limits, match the same radii at both ends, and cover one complete turn without gaps or overlaps. Counterbore shoulders may be a single annular planar face or coplanar, same-normal-sign planar patches connected across linear seams that together form two complete concentric circular rims. Each shoulder rim must adjoin the corresponding wall. Cone patches must also be connected and share a half-angle.

Each check earns its own `PASS`. A passing check must fully cover its specification even when another check makes the report `FAIL` or `UNSUPPORTED`. A matched source index belongs to one nominal hole across both tables. Extra holes may reference only unused Worker B indices.

For measured dimensions, the report checks the available cap spans, bounding-box extents and applicable cylindrical measurements independently against the tolerance boundary. A disagreement above the dual-source threshold or on opposite sides of the boundary makes that dimension unsupported. Raw cylinder and shell flags must also follow the recorded coverage, area, cap and shell evidence.
