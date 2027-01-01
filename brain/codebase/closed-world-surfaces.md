# Closed-world surface observation (stage 1, stage 2A)

- Stage 1 adds observation only: `src/cad_witness/surface_signature.py`
  (pure Python/pydantic, OCCT-free, main-process safe) and
  `src/cad_witness/workers/face_scan.py` (OCP, worker-B subprocess only).
  Worker B's supplement carries the resulting `surface_manifest`; it is
  stripped from the report payload and JSON schema in
  `report_schema.py`, so the frozen `schemas/report.v0.1.schema.json`
  is unchanged. No checks or verdicts read it yet.
- Canonical signatures: plane = unit normal (first significant component
  positive) + offset; cylinder = axis sign fixed + point on axis closest
  to the origin; cone = axis + apex + absolute half-angle; sphere/torus
  keep parameters under `other`; bspline/bezier are `other`, never merged.
- Merge tolerance is 1e-6 mm/deg (10x OCCT `Precision::Confusion`,
  same order as worker_b's 1e-7 grouping constants); ambiguous band up
  to 1e-5 (never merged, flagged on both sides); tiny faces are flagged
  at area <= 1e-3 mm2, threshold policy deferred to a later stage.
- Face-manifest capability (measured 2027-01-01): Worker B (OCP) gives
  the full face list. Worker A (cadparts/nanocct) cannot: its protocol
  exposes only holes/outline, `extract()` discards non-hole faces and
  raises `Unsupported` for sphere/torus/bspline parts ("expected one
  solid without extra faces" / "unsupported surface"); build123d would
  expose per-face data but no such API is reachable through the worker
  protocol today.
- nanocct (Worker A binding) and OCP (Worker B binding) CAN be imported
  in one CPython process (measured), but the project's isolation rule is
  one binding per subprocess; the surface scan respects that and runs in
  worker B only.
- STEP round-trips analytic surface parameters at full double precision
  (measured: 5e-6 offsets survive); STEP text keeps the writer's cutter
  construction direction, so axis/normal canonicalisation is mandatory
  for orientation-independent signatures.

## Stage 2A decisions and design conclusions

- Single-source decision (settled): the closed-world completeness check
  has exactly one channel — Worker B (OCP). cadparts (Worker A) face
  exposure is a future hardening item and stays out of this stage. All
  matching consumes the Worker B `surface_manifest` only.
- Misacceptance reproduction suite (`tests/test_closed_world_misacceptance.py`):
  one baseline plate (80x60x12, 4 through holes) that must PASS under a
  shared spec, plus six violation variants sharing the same spec. Current
  verdicts measured 2027-01-01: pocket UNSUPPORTED ("unclassified
  opening"), boss UNSUPPORTED, chamfered_corners PASS = the one real
  misacceptance (marked `xfail(strict=True)`; 4 groups of 45-degree
  planes, 33.94 mm2 each, unaccounted 309 mm2 in the matcher),
  internal_cavity FAIL (STEP BREP_WITH_VOIDS: OCP reader returns 2
  solids -> topology check rejects), pocket_coplanar_boss UNSUPPORTED,
  wavy_bbox UNSUPPORTED ("enclosed cavity or multiple shells"). The
  suite asserts today's behaviour so CI stays green while the checks
  wiring is pending.
- Expected-surface derivation (`src/cad_witness/surface_expectations.py`):
  pure spec -> expected-groups projection, conservative interval
  arithmetic (tolerance corner points always widen the interval), spec
  tolerance strictly separate from the 1e-6 merge band. Covers
  rectangular plate with through/blind/counterbore/countersink holes and
  the Ø100x15 6-hole flange; hole position tolerance uses a sqrt(2)
  square approximation (conservative vs the circular tolerance).
  Shapes it cannot derive safely (hole outside the flange OD including
  hole radius at the tolerance corner) raise a typed
  `DerivationUnsupported` instead of guessing.
- Matching prototype (`src/cad_witness/surface_match.py`): observed
  groups hit expected parameter windows first, then area-interval
  adjudication; excess/deficit area is unaccounted, unmatched observed
  groups are fully unaccounted, one-observed-vs-two-expected and
  two-vs-one races return `ambiguous` without assignment. Gate =
  max(1.0 mm2 absolute, 2e-3 x total observed area) — the relative term
  aligns with brep-witness-bench `ToleranceSpec.surface_area_rel`.
  Tiny-face aggregation limit: 8 faces / 0.1 mm2 total (both must hold).
  Discrimination measured on all seven probe parts: baseline
  unaccounted 0.0; violations 309-3240 mm2, all far above gate 27-34.
- Non-Z rotation empirical cases (`tests/test_closed_world_stage2_gaps.py`):
  shaft along X, hole tilted 30 deg, conical recess tilted 15 deg, each
  built twice with opposite construction directions — canonical
  signatures agree across directions (axis sign, closest-point axis
  anchor, apex, half-angle all stable at ~1e-12 construction noise).
  A real sewn closed solid carrying a warped BSpline top face enters
  the manifest as `other/bspline`, never merged, true area reported.
- face_scan incremental cost (flange example, 9 faces, median of 5):
  ~1.0 ms inside a ~3.4 s full verify — noise; no optimisation needed
  or attempted.
- Wiring (sixth check, report schema bump, MCP capabilities sync) is
  deliberately deferred until dot's round-corner fix lands; this stage
  must not touch checks.py / report_schema.py / spec schema / README.
