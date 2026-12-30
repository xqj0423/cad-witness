# CAD Witness v0.1 Design Specification

## 1. Product Positioning & Declaration Boundary

CAD Witness v0.1 is an **independent, offline STEP geometric verification engine** for AI CAD workflows.
It takes a pre-approved engineering specification (JSON required, YAML optional) and a delivered STEP file, and produces traceable, deterministic verification evidence across **five declared checks**:

1. **Dimensions** (outer envelope / flange outer diameter and thickness)
2. **Hole Positions** (hole count, per-hole ±Z axis position, missing/extra/out-of-tolerance localization, flat-bottom blind hole depth)
3. **Hole Diameters** (per-hole diameter after merging split cylindrical faces)
4. **Topology** (solid count, closed shells with zero free shells/orphan faces, optional spec-declared face/edge counts)
5. **Solid Validity** (OCCT `BRepCheck_Analyzer` validity, strictly positive volume, closed shells)

**Declaration boundaries (strict):**
- `PASS` certifies **only** that the delivered STEP file satisfies the five declared checks under the explicit coordinate system and tolerances in the spec.
- `PASS` does **NOT** guarantee overall mechanical design reliability, structural strength, manufacturability, GD&T compliance, or SolidWorks native editability.
- Any optional check omitted from the spec (e.g., `topology.face_count`, `topology.edge_count`) is marked `not_verified` and listed in `unverified_items` / `unverified_warnings` (actual measured counts are still always recorded as evidence).
- `unsupported` **MUST NEVER** become `pass`.
- Tolerances **MUST NEVER** be implicitly widened.

---

## 2. Verdict Priority & Exit Codes

| Exit Code | Verdict | Priority | Meaning |
|---:|---|---:|---|
| `2` | `INPUT_ERROR` | 1 (highest, pre-geometry) | Spec missing/malformed/duplicate keys, missing CSYS/datum/holes/tolerances, non-`mm` unit in spec or STEP, missing/empty/truncated/corrupt STEP file. **No geometric verdict is issued.** |
| `4` | `INTERNAL_ERROR` | 2 | Unhandled internal engine exception. |
| `1` | `FAIL` | 3 | At least one check has a confirmed geometric/topological/validity violation. Any other `unsupported` checks are preserved verbatim in the report. |
| `3` | `UNSUPPORTED` | 4 | No confirmed `FAIL`, and at least one of the five checks is `unsupported` (e.g. incomplete STEP root transfer, zero-solid/wireframe STEP, non-±Z or non-cylindrical out-of-scope geometry, outcome-sensitive hole matching ambiguity, dual-source conflict exceeding threshold, worker crash/timeout). |
| `0` | `PASS` | 5 (strictest) | **All five checks** are `pass` and `errors` is empty. |


Batch priority is `4 > 2 > 1 > 3 > 0` across independently verified inputs. A single `INPUT_ERROR` has five `not_run` checks, a populated error list, and no geometric evidence.

---

## 3. Tolerance Boundary Rule & Explicit Float Guard

All scalar and radial tolerance checks use the **closed interval**:

```
|delta| <= tolerance + FLOAT_GUARD_MM
```

- `FLOAT_GUARD_MM = 1e-9` mm (`0.000000001` mm), locked as a constant and explicitly recorded in `report.policy`.
- Purpose: eliminates IEEE 754 binary floating-point representation noise (e.g., `10.05 - 10.0 = 0.05000000000000071`) **only**. It is six orders of magnitude smaller than the `0.001` mm boundary resolution step (`0.050` pass vs `0.051` fail) and is **NOT** an engineering tolerance relaxation.
- The specification and report lock `float_guard_mm` at exactly `1e-9 mm`. Observations retain their original precision. Pre-rounded worker telemetry is diagnostic only and must never relax or decide a tolerance comparison.
- Every `delta` recorded in the report is the **raw unadjusted measurement** (`actual - expected` or `hypot(dx, dy)`). `FLOAT_GUARD_MM` is never subtracted from reported deltas.


The coordinate-system axes are exactly `[1,0,0]`, `[0,1,0]` and `[0,0,1]`. The nominal datum origin equals `bbox_min_mm` for a rectangular plate and `[center_xy_mm[0], center_xy_mm[1], z_min_mm]` for a circular flange. Tolerance values are finite and nonnegative. Rectangular length and width both use `envelope_mm`. Every blind hole requires an opening side, depth strictly less than the part thickness, and a per-hole or default depth tolerance. All three validity requirements and topology closure are locked to `true`.

---


Canonical scalar deltas convert the exact difference of the raw values' decimal representations to a float once. Canonical radial deltas convert the square root of the exact squared XY norm to a float once. Zero is represented as `0.0`. The reported deltas must equal those canonical floats exactly, and tolerance decisions use the decimal differences or squared norm directly.

## 4. Observation Sources for Flange OD & Dual-Channel Thickness

### 4.1 Circular Flange Outer Diameter (`part_type = "circular_flange"`)

Bounding-box X/Y extents alone prove only the outer envelope, **NOT circularity** (a `100 × 100` mm square block has the same X/Y bbox as a `Ø100` mm flange). Therefore flange OD verification requires explicit cylindrical outer surface observation:

1. **Primary cylindrical surface source (Worker B's read-only OCP supplement)**.
   - `outer_cylinders` records convex cylindrical faces grouped by radius, axis, and center within `1e-7`. It retains the raw diameter, axis, center, angular coverage, Z range, and face count.
   - A qualifying outer cylinder has a convex outer material side and continuous angular coverage from external bottom cap to top cap. Partition the span at every candidate face Z endpoint. For each sub-interval longer than 1e-7 mm, union the angular ranges of the faces present at that height. Every slice must cover at least 359.9999° (maximum total angular gap 1e-4°) and the wall endpoints must align to the external caps within 1e-5 mm. The observation records `is_full_360` and `continuous_cap_to_cap`. A 359.95° arc has a 0.05° gap. Axially staggered complementary half-cylinders cover only 180° at a given height. A square block can share the nominal flange bounding box.
   - Inspect the trimmed boundaries as well as parameter extents. Any convex face with more than one boundary wire records `has_inner_cutout` and rules out full closure. Record the actual lateral area and the intact wall's `2π × radius × height` area. An absolute area difference above `max(0.001 mm², 0.0001 × intact area)` also clears both full-closure flags. This observation detects missing outer wall coverage even when the angular and axial parameter extents span the intact cylinder.
2. **Corroborating circular profile source (Worker A)** uses `cadparts.holes.extract(model)["outline"]["profiles"]` and measures diameter as twice the circle radius.
3. **Cross-check** compares Worker A and Worker B cylindrical OD and center XY. Bounding box extents are additional envelope telemetry.

For any pair of comparable observations, let `diff = |obs_A - obs_B|` (radial distance for an XY pair). A dual-source conflict occurs when `diff > DUAL_SOURCE_CONFLICT_THRESHOLD_MM` (`0.001 mm`). At or below the threshold, compare each raw observation to the nominal value independently. If one meets `|delta| <= tolerance + 1e-9` and the other exceeds it, return `UNSUPPORTED` (exit `3`). Both sources participate in the boundary decision.

### 4.2 Dual-Channel Plate / Flange Thickness & Cap-Plane Identification Rule

Plate/flange thickness is verified independently of hole depth (so holeless plates and plates with blind holes are verified identically). **Blind-hole floor planes MUST NEVER masquerade as external part cap planes.**

1. **Channel A (Worker A — `cadparts-witness 0.3.0`)**:
   - `cadparts.holes.extract(model)["outline"]["planes_z"]` -> `[z_bottom_a, z_top_a]`.
   - Upstream `cadparts.outline.measure` explicitly retains **only external planar cap regions** with outward normals `-Z` (bottom) and `+Z` (top), excluding bore floors and shoulders.
   - `thickness_a = z_top_a - z_bottom_a`.
2. **Channel B (Worker B — `brep-witness-bench 0.3.0` + read-only `OCP` supplement)**:
   - The supplement computes an unrounded bounding box and groups coplanar same-facing faces within `1e-7 mm`, retaining the raw Z of a group member.
   - An external bottom or top cap has the corresponding outward normal (`-Z` or `+Z`) and lies within `1e-6 mm` of its exact bounding-box extreme.
   - A Z-normal face whose outer-wire edges have only concave cylindrical wall neighbours is a blind-hole floor. Use `TopExp.MapShapesAndAncestors_s` and `BRepTools.OuterWire_s` to inspect that ownership. Such floors and other non-extreme planes are recorded in `interior_z_planes`.
   - `thickness_caps_b = external_top_cap_z_mm - external_bottom_cap_z_mm`. Cap Z, area, and thickness are preserved at full floating-point precision.
3. **Cross-check**:
   - Apply the conflict and cross-boundary rules in §4.1 to the cap-plane, exact bbox, and Worker A thickness measurements.

---

## 5. Hole Axis Scope & Outcome-Sensitive Ambiguity Rule

- **Axis scope**. Specifications declare the axis with `"+Z"` or `"-Z"`. STEP-extracted axes use `is_measured_z_axis` and require sine of the angle from either Z direction at most `1e-5` (about 0.000573°, about 0.001 mm lateral drift over 100 mm). An observed direction `[0.001, 0, 1]` is out of scope and yields `UNSUPPORTED`. v0.1 applies to through and flat-bottom blind holes.
- **Unrounded hole measurements**. Use Worker A's unrounded observations and Worker B's `supplement.raw_holes` for Phase 2 tolerance comparisons. Worker B records full-precision geometry and probe-based opening and kind from OCP. Upstream five-decimal `inspection.holes` fields are diagnostic telemetry, as rounding `8.050004` to `8.05` can change a boundary outcome.
- **Dual-source hole cross-check**: When both Worker A and Worker B extract Z-axis holes on a single valid closed solid, extracted holes are cross-matched between Worker A and Worker B; if hole count disagrees or any matched hole's XY center, diameter, or blind depth disagrees by `> DUAL_SOURCE_CONFLICT_THRESHOLD_MM` (`0.001 mm`), return `unsupported` (never pick the passing source).
- **Optimal assignment & outcome-sensitive ambiguity detection**:
  1. Match expected hole `i` to observed hole `j` with `cost(i,j) = hypot(x_j - x_i, y_j - y_i)` in mm. Minimize the sum over maximum-cardinality one-to-one assignments. Consider all tied assignments with total cost `<= min_total_cost + TIE_EPS_MM`, where `TIE_EPS_MM = 1e-4 mm`. Include every candidate edge when determining ties. Position, diameter, kind, and depth tolerances are applied to the resulting assignments. If the 64-assignment limit is reached, report `unsupported` unless every spec hole has the same outcome across all its candidate observations and the counts match.
  2. All tied optimal assignments pass → **PASS**. Tied optimal assignments disagree → **UNSUPPORTED** (exit `3`, `REJ-AMBIG`). All tied optimal assignments fail → **FAIL**, provided the failures are observable.
  3. Example with two nominal holes at `(-1,0)` and `(1,0)` and two observed holes at `(0,-1)` and `(0,1)`. Both bijections cost `2*sqrt(2) mm`. With diameter pairs `(5,6) mm` on each side, all assignments pass when the diameter tolerance is `1 mm`. At zero diameter tolerance, the direct assignment passes and the swapped assignment fails, so the verdict is `UNSUPPORTED`.
  4. Record unmatched expected and observed holes. If matching cardinalities differ, the nearest unmatched observed hole can supply a repair hint and signed deltas for diagnostic use.

---

## 6. Multi-Solid & Topology Verdict Rule

- Multiple solids in a STEP file are **NOT** automatically a failure; **mismatching `spec.topology.solid_count`** is `FAIL`.
- When `topology.solid_count` is omitted in a v0.1 spec, it defaults explicitly to **`1`** (recorded in `report.checks.topology.items` with detail noting the v0.1 default).
- When `spec.topology.solid_count > 1` is explicitly declared:
  - `topology` checks observed `solid_count == expected` (and shell closure + optional `face_count` / `edge_count`).
  - Single-solid-only checks (`hole_positions`, `hole_diameters`, and single-plate `dimensions`) return `unsupported` with reason `"v0.1 single-solid geometric checks do not support solid_count > 1"`.
  - Overall verdict strictly follows the priority table (`INPUT_ERROR(2) > FAIL(1) > UNSUPPORTED(3) > PASS(0)`).
- **Free shells & orphan faces (upstream bypass)**: Because `brep-witness-bench 0.3.0`'s `is_closed` iterates only shells inside solids, Worker B's read-only `OCP` supplement independently counts non-solid shells (`free_shell_count`) and orphan faces (`free_face_count`). `all_shells_closed` requires `solid_count > 0`, every solid shell closed, `free_shell_count == 0`, and `free_face_count == 0`.
- **Face/edge counts**. `topology.edge_count` means unique topological edges, measured by `TopExp.MapShapes_s` in a `TopTools_IndexedMapOfShape` (exported by the pinned OCP as `IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher`). The report records this value in `edge_count` and `unique_edge_count`. Upstream `brep-witness-bench` counts face-edge explorer occurrences, recorded separately as `edge_occurrence_count`. Verify the optional face/edge expectations when declared and list omitted checks as `not_verified`.

---

## 7. Solid Validity Rule

Check 5 (`solid_validity`) is the strict conjunction of three conditions:
1. `occt_valid is True` (`BRepCheck_Analyzer(shape).IsValid()`)
2. `volume_mm3 > 0.0`
3. `all_shells_closed is True` (including zero free shells / orphan faces)

If any condition is demonstrably `False` on a loaded STEP shape → **`FAIL`**.
If any condition cannot be observed (e.g. zero solids / empty transfer, worker crash/timeout) → **`UNSUPPORTED`** (never `pass`).
