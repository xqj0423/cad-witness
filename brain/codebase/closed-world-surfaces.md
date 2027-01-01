# Closed-world surface observation (stage 1)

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
