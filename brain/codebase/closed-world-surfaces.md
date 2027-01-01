# Closed-world surface observation (stages 1, 2A, 2B)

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
- Wiring was deferred in 2A until the round-corner fix landed; stage 2B
  (below) now performs it.

## Stage 2B wiring (2027-01-01)

- Rebase: `feat/closed-world-surfaces` rebased cleanly (no conflicts) onto
  `origin/main` `943863d` (contains v0.4.1 round-corner fix `c8a1914` and
  PR #9 `4cc1651`). Stage-1 commit `34e0fb2`, stage-2A commit `fc10883`.
- Post-rebase baseline difference: `chamfered_corners` in open mode is now
  `UNSUPPORTED`, not 2A's `PASS`, because the base `dimensions` check
  returns `UNSUPPORTED` ("Rectangular plate requires matching four-sided,
  axis-aligned exterior caps"); Worker A stays ok. The acceptance table
  records the measured post-rebase verdicts instead of rewriting the old
  checks. The formal probe is `pocket_coplanar_boss` (the old scratch
  `coplanar_boss` was a different construction).
- Threshold policy (final): `max(0.5 mm2, 1e-4 x total observed area)`.
  Deficit area is evidence only, never a decision input; only excess area
  and unmatched observed groups are unaccounted. Measured evidence: the
  baseline plate is unaccounted 0.0 with gate 1.3764 mm2 (relative term
  dominates), every violation is 3.0-3240 mm2 (small pit 3.0, fine chamfer
  20.36, chamfered corners 135.76, others 640-3240), all far above gate.
  No systematic derivation-interval error was observed that would justify
  keeping the old 1.0 / 2e-3 policy.
- `completeness.py` wires the sixth check: open => `not_verified` and
  verdict unchanged (determined by the five base checks); closed =>
  unaccounted over gate or interval outside beyond guard => FAIL;
  ambiguous assignment, derivation unsupported, missing manifest, Worker B
  failure, missing whole-part measurement, or rounded comparisons
  straddling an interval guard => UNSUPPORTED; otherwise PASS.
  Aggregate priority still FAIL > UNSUPPORTED > PASS, and in closed mode
  completeness FAIL dominates base UNSUPPORTED (pocket/boss/chamfered/
  coplanar now overall FAIL).
  `INTERNAL_ERROR` has exit code `4`.
- Real-STEP closed acceptance (2027-01-01): baseline PASS; pocket, boss,
  chamfered_corners, pocket_coplanar_boss, wavy_bbox, internal_cavity,
  small_pit (1x1x0.5 top pit), fine_chamfer (0.3 mm four corners) all FAIL.
  Open mode keeps the base verdicts (baseline PASS; pocket/boss/chamfered/
  coplanar/wavy UNSUPPORTED; internal_cavity FAIL), completeness
  `open/not_verified`.
- Derivation coverage fail-closed change: circular flange non-through
  holes (blind/counterbore/countersink) now raise `DerivationUnsupported`.
  Reason: a real flange blind-hole STEP produced a false closed FAIL with
  168 mm2 unaccounted cylinder; the dispatch requires that case to be
  UNSUPPORTED. Real CLI flange blind closed => base five pass, completeness
  unsupported, overall UNSUPPORTED (exit 3). Rectangular plate still
  supports through/blind/counterbore/countersink.
- Report schema bumped to v0.2 (`schemas/report.v0.2.schema.json` frozen;
  v0.1 schema kept). `surface_manifest` is no longer stripped: it is part
  of report evidence and schema. Completeness evidence includes mode,
  unaccounted group details, total, gate/thresholds, tiny aggregation,
  deficit evidence, intervals, and the single-source Worker B declaration.
  Strict bound validation recomputes completeness from the bound spec and
  raw Worker B observation; a forged closed PASS fails strict validation
  (adversarial test).
- Spec schema `0.1` adds optional `completeness` (default `open`); legacy
  specs without it stay open. Exported frozen spec schema updated.
- MCP `get_capabilities` / structured output expose six check slots and
  completeness limitations; README has a completeness section with a
  closed flange example; `docs/schema-reference.md` documents v0.2.
- Known limitations: single-source Worker B (no dual-source cross-check);
  derivation covers only rectangular plate and circular flange (flange
  non-through unsupported); default open still does not verify small
  unmodelled features; not a general quality inspection or auto-fix.
- Verification (2027-01-01): full `pytest -q` 706 passed, 0 xfail
  (1448.91 s); `ruff check .` clean; frozen report/spec schemas match
  exporters byte-for-byte.
