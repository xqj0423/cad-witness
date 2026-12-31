# Scope and verdicts

- Supported parts: rectangular plates and circular flanges in
  millimeters, explicit coordinate system. Through holes, flat-bottom
  blind holes, counterbores, and countersinks along ±Z only;
  counterbores/countersinks need a coaxial through pilot and may open
  from either side.
- Side or angled holes outside the supported axis tolerance are
  `UNSUPPORTED`, never a best-effort verdict.
- Checks: envelope/flange dimensions and thickness, hole count and XY
  positions, opening side, blind/counterbore depth, countersink angle,
  individual hole diameters (including recessed pilot/outer), topology
  (solid count, shell closure, free/orphan faces, specified counts),
  and OCCT B-Rep solid validity.
- A `PASS` applies only to the specified local geometry checks and
  tolerances. Design correctness, strength, manufacturability, assembly
  fit, and GD&T compliance are out of scope. Spec items omitted by the
  caller are reported `not_verified`, not silently passed.
- Both observation pipelines use the OCCT kernel family in separate
  subprocesses. Do not claim independent geometry kernels, SolidWorks
  compatibility, or native SolidWorks editability.
- Exit codes: `0` PASS, `1` FAIL, `2` INPUT_ERROR, `3` UNSUPPORTED,
  `4` INTERNAL_ERROR. Reports carry measured evidence and SHA-256
  bindings to both inputs; keep verdicts deterministic and reproducible
  from the exact inputs.
