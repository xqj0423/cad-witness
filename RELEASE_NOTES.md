# CAD Witness v0.1.0 release notes

CAD Witness verifies dimensions, hole positions, hole diameters, topology, and solid validity for the STEP inputs described in the [README](README.md). A `PASS` applies to the declared checks under the supplied specification. Overall design correctness is outside this verdict. Both observation pipelines use OCCT-family components in isolated subprocesses. The release makes no SolidWorks compatibility or independent-kernel claim.

## Stage 5 performance on Windows

| Measurement | Before | After | Trials |
| --- | ---: | ---: | --- |
| Cold single-part CLI wall time, median | 9.773 s | 6.622 s | 5 per revision, same public specimen |
| Public 224-case batch wall time | 48.359 s | 40.032 s | 1 per revision, same public inputs and CLI options |

Each cold trial started a new CLI process and two workers. The operating system cache was left in place. The five measurements ranged from 9.318 to 11.144 seconds before and from 6.123 to 7.509 seconds after. All ten cold trials exited 0.

The 224-case comparison used `verify --batch` with `--deterministic --json --output` on both revisions. The batch and per-case wall-clock timing fields were null in these deterministic outputs. The two complete raw JSON report files matched byte for byte, including all 224 case reports. Both batches exited 2 because the set includes expected input errors. The Stage 5 runtime test suite recorded 495 passes.

The roughly 0.2-second per-part median comes from the historical public R2 batch (0.2013 s). The Stage 5 batch figures above are whole-invocation wall times. Use `--batch` for multiple inputs so the workers can be reused. A persistent worker for separate invocations is planned for v0.2.

## Frozen v0.1-r3 acceptance

The frozen benchmark covered 280 cases. The aggregate includes 224 public cases and 56 held-out cases. The sealed portion of the acceptance result is based on the technical team's custody receipt.

| Check | Frozen result |
| --- | --- |
| Nonempty PASS, FAIL, and reject groups | 84 PASS, 172 FAIL, 24 reject cases |
| Expected passes | 84/84 passed, with zero false positives |
| Defect detection with aligned structured reasons | 172/172 (100%), against a threshold of at least 95% |
| Four core defect categories | 25/25 each for missing holes, hole diameters, hole positions, and thickness |
| Rejected inputs with the exact expected exit and reason | 24/24, with 12 exit 2 and 12 exit 3 |
| Report completeness and SHA-256 binding to both inputs | 280/280 |
| Public deterministic output and exit codes | 10/10 report pairs matched byte for byte and had matching exit codes |

Frozen held-out manifest SHA-256

~~~text
c51b23c0cb8cef184c4129595af1c96e07d5d96189ed894ddb3e29dc18af9bf0
~~~

The held-out batch ran once on the original v0.1-r3 verifier and completed. The original scorer mistook an empty `dependency_versions` object on pre-worker specification or unit errors for dependency drift. The scorer then exited 1 without producing its original summary. The original batch report and custody receipt were preserved. After approval, the preserved report was scored offline in read-only mode using the frozen criteria. The verifier was never rerun on the held-out subset.

The later scorer fix stayed on a separate local branch. Its verification replayed only the archived public R2 reports and matched the approved offline result across 224 cases, 19 categories, and seven gates. That fix was verified without rescoring the held-out subset. Stage 5 measured performance and report equivalence on the public cases.
