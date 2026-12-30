# Subprocess Worker Protocol (v0.1)

## 1. Architectural Invariant: Zero OCCT in Main Process

`cadparts-witness 0.3.0` depends on `build123d 0.15.0` / `nanocct 8.0.2.2`, while `brep-witness-bench 0.3.0` depends on `cadquery-ocp 8.0.1.2.0`. Both ship native Open CASCADE C++ DLLs.

To eliminate Windows DLL/ABI conflicts and isolate OCCT crashes on malformed STEP files:
- **Main process (`cad_witness.cli`, `engine`, `spec_schema`, `report_schema`, `workers.runner`) MUST NEVER import any OCCT library** (`OCP`, `build123d`, `nanocct`, `cadparts`, `brep_witness_bench.ocp_analyzer`). Enforced continuously by `tests/test_no_occt_in_main.py`.
- **Worker A** (`python -m cad_witness.workers.worker_a`): isolated child process running `cadparts-witness 0.3.0` (`nanocct`).
- **Worker B** (`python -m cad_witness.workers.worker_b`): isolated child process running `brep-witness-bench 0.3.0` + read-only `OCP` supplementary checks (`cadquery-ocp`). Free-shell, orphan-face, and outer Z cap-plane checks run **exclusively inside Worker B**.

---

## 2. Transport & Timeout

- **Invocation**: `subprocess.run([sys.executable, "-m", module_name], input=request_json, capture_output=True, timeout=timeout_s, check=False)`
- **Default timeout**: `60.0` seconds per worker (configurable via `--worker-timeout`).
- **Encoding**: UTF-8 JSON over `stdin` (request) and `stdout` (single JSON document).

### Request Schema (`WorkerRequest`)

```json
{
  "protocol_version": "0.1",
  "step_path": "<absolute resolved path for local worker read>"
}
```

> Note: The resolved `step_path` is passed strictly over local stdin to the child worker and is **never** written back into the user-facing `VerificationReport` (which stores only privacy-safe filename labels and SHA-256 hashes).

### Worker A Response (`WorkerAOutput`)

```json
{
  "protocol_version": "0.1",
  "status": "ok",
  "load_ok": true,
  "extract_ok": true,
  "error_code": null,
  "reason": null,
  "data": {"holes": [], "outline": {"planes_z": [0.0, 12.0]}},
  "observed_step_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "runtime_versions": {
    "cadparts-witness": "0.3.0",
    "build123d": "0.15.0",
    "nanocct": "8.0.2.2"
  }
}
```

- Strict `cadparts.verify.load_step` errors map cleanly:
  - Missing Part 21 header/trailer, syntax/reference/entity load errors → `status: "input_error"` (triggers main exit code `2`).
  - Incomplete STEP root transfer (`TransferRoots != NbRootsForTransfer`), no roots, or empty transfer → `status: "unsupported"` (triggers exit code `3`).
  - `extract()` raising `Unsupported` (e.g. multi-solid, open shell, non-Z face) → `load_ok: true, extract_ok: false, status: "unsupported"`, while Worker B can still record independent topology and validity observations.

### Worker B Response (`WorkerBOutput`)

```json
{
  "protocol_version": "0.1",
  "status": "ok",
  "step_schema": "AUTOMOTIVE_DESIGN",
  "step_length_unit": "mm",
  "error_code": null,
  "reason": null,
  "inspection": {"solid_count": 1, "face_count": 6, "edge_count": 24},
  "supplement": {
    "solid_shell_count": 1,
    "free_shell_count": 0,
    "free_face_count": 0,
    "solid_shells_closed": true,
    "free_shells_closed": true,
    "all_shells_closed": true,
    "unique_edge_count": 12,
    "outer_cylinders": [],
    "external_bottom_cap_z_mm": 0.0,
    "external_top_cap_z_mm": 12.0,
    "external_cap_thickness_mm": 12.0,
    "external_cap_planes": [
      {"z_mm": 0.0, "normal_z_sign": -1, "area_mm2": 2000.0, "face_count": 1, "is_external_cap": true},
      {"z_mm": 12.0, "normal_z_sign": 1, "area_mm2": 2000.0, "face_count": 1, "is_external_cap": true}
    ],
    "interior_z_planes": []
  },
  "observed_step_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "runtime_versions": {
    "brep-witness-bench": "0.3.0",
    "cadquery-ocp": "8.0.1.2.0"
  }
}
```

---

## 3. Crash & Timeout Handling (No Silent Retry)

- If a worker exceeds `timeout_s` (`subprocess.TimeoutExpired`):
  - `WorkerDiagnostic.status = "timeout"`, `timed_out = True`, `exit_code = None`, `stderr_sha256 = sha256(stderr)` (or `None` if empty).
- If a worker exits with non-zero code or emits invalid/empty JSON stdout:
  - `WorkerDiagnostic.status = "crash"`, `timed_out = False`, `exit_code = proc.returncode`, `stderr_sha256 = sha256(stderr)`.
- **No silent retries**: The runner NEVER silently retries a crashed/timed-out worker to obtain `PASS`.
- Affected geometric checks return `unsupported` (exit code `3` unless a confirmed `INPUT_ERROR` exit code `2` already took precedence).
- In `--deterministic` mode, `WorkerDiagnostic.elapsed_ms` is forced to `null` so repeated runs produce byte-for-byte identical JSON reports.


## Phase 1 revision

Each worker reads the input once, computes `observed_step_sha256` from those bytes and runs its native loaders against a private snapshot. Native STEP parser messages go to stderr. The runner decodes stdout as strict UTF-8 and validates protocol `0.1` and required success payloads. Worker status is `ok`, `input_error`, `unsupported`, or `error`. The coordinator compares every available worker digest to its own digest. A mismatch reports `UNSUPPORTED` with the observed digests and an explicit TOCTOU diagnostic. The report preserves healthy observations when the other worker fails. Reports with `INPUT_ERROR` contain diagnostic status and provenance, with geometric observations omitted.

Worker B resolves length units from the shape representation's Part 21 context. Absent, mixed or non-millimetre length units are input errors on loaded STEP shapes. Failed or incomplete root transfer and zero-solid geometry are unsupported. Supplement failures are worker errors and produce `UNSUPPORTED`. Diagnostics redact local absolute paths, and subprocess stderr is represented by a digest when present.
