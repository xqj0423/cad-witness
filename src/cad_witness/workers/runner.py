"""Subprocess runner for Worker A and Worker B.

Main process imports ONLY this module (zero OCCT imports). Workers are launched
as isolated child Python processes communicating via JSON stdin/stdout with an
explicit timeout. Crashes or timeouts are never silently retried to pass; they
produce explicit `crash`/`timeout` diagnostics with exit_code and stderr_sha256.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from ..constants import DEFAULT_WORKER_TIMEOUT_S
from ..privacy import redact_local_text as redact_local_text
from ..report_schema import WorkerDiagnostic, raw_worker_counts
from .protocol import WorkerAOutput, WorkerBOutput, WorkerRequest
from .result import WorkerRunResult
from .reuse import BatchWorkers


def _sha256_or_none(raw: bytes | str | None) -> str | None:
    if raw is None:
        return None
    data = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else raw
    if not data:
        return None
    return hashlib.sha256(data).hexdigest()


def _redact_observation(value: object) -> object:
    if isinstance(value, str):
        return redact_local_text(value)
    if isinstance(value, dict):
        return {key: _redact_observation(item) for key, item in value.items() if key not in {"file_path", "elapsed_ms"}}
    if isinstance(value, list):
        return [_redact_observation(item) for item in value]
    return value


def _run_worker(
    *,
    worker_label: Literal["worker_a_cadparts", "worker_b_brep_ocp"],
    module_name: str,
    step_path: Path | str,
    timeout_s: float,
    deterministic: bool,
    extra_env: dict[str, str] | None = None,
    batch_workers: BatchWorkers | None = None,
) -> WorkerRunResult:
    req = WorkerRequest(step_path=str(Path(step_path).resolve()))
    req_bytes = req.model_dump_json().encode("utf-8")

    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    if extra_env:
        env.update(extra_env)

    t0 = time.perf_counter()
    try:
        if batch_workers is not None:
            proc = batch_workers.request(module_name, req_bytes, timeout_s, env)
        else:
            proc = subprocess.run(
                [sys.executable, "-m", module_name],
                input=req_bytes,
                capture_output=True,
                timeout=timeout_s,
                check=False,
                env=env,
            )
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2)
        stderr_hash = _sha256_or_none(exc.stderr)
        diag = WorkerDiagnostic(
            worker=worker_label,
            ran=True,
            status="timeout",
            exit_code=None,
            timed_out=True,
            stderr_sha256=stderr_hash,
            error_summary=f"Worker timed out after {timeout_s}s",
            elapsed_ms=elapsed_ms,
        )
        return WorkerRunResult(diagnostic=diag)
    except OSError as exc:
        elapsed_ms = None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2)
        diag = WorkerDiagnostic(
            worker=worker_label,
            ran=True,
            status="crash",
            exit_code=None,
            timed_out=False,
            stderr_sha256=None,
            error_summary=f"Failed to spawn worker subprocess: {type(exc).__name__}",
            elapsed_ms=elapsed_ms,
        )
        return WorkerRunResult(diagnostic=diag)

    elapsed_ms = None if deterministic else round((time.perf_counter() - t0) * 1000.0, 2)
    stderr_hash = _sha256_or_none(proc.stderr)

    if proc.returncode != 0:
        diag = WorkerDiagnostic(
            worker=worker_label,
            ran=True,
            status="crash",
            exit_code=proc.returncode,
            timed_out=False,
            stderr_sha256=stderr_hash,
            error_summary=f"Worker exited with non-zero code {proc.returncode}",
            elapsed_ms=elapsed_ms,
        )
        return WorkerRunResult(diagnostic=diag)

    payload_a = payload_b = None
    versions: dict[str, str] = {}
    hole_count = solid_count = None
    try:
        stdout_text = proc.stdout.decode("utf-8").strip()
        if worker_label == "worker_a_cadparts":
            payload_a = WorkerAOutput.model_validate_json(stdout_text)
            payload = payload_a
            observation = payload_a.data
        else:
            payload_b = WorkerBOutput.model_validate_json(stdout_text)
            payload = payload_b
            observation = (
                {"inspection": payload_b.inspection, "supplement": payload_b.supplement.model_dump(mode="json")}
                if payload_b.inspection is not None and payload_b.supplement is not None else None
            )
        payload.reason = redact_local_text(payload.reason)
        status = payload.status
        summary = payload.reason
        digest = payload.observed_step_sha256
        versions = payload.runtime_versions
        if observation is not None:
            hole_count, solid_count = raw_worker_counts(worker_label, observation)
    except UnicodeDecodeError:
        status, summary = "crash", "Worker stdout is not valid UTF-8"
        observation = digest = None
    except ValidationError:
        status, summary = "crash", "Worker returned invalid JSON protocol payload"
        payload_a = payload_b = None
        observation = digest = None
    if batch_workers is not None and status in {"crash", "error"}:
        batch_workers.discard(module_name)

    diag = WorkerDiagnostic(
        worker=worker_label,
        ran=True,
        status=status,
        exit_code=proc.returncode,
        timed_out=False,
        stderr_sha256=stderr_hash,
        error_summary=summary,
        elapsed_ms=elapsed_ms,
        observed_step_sha256=digest,
        observed_hole_count=hole_count,
        observed_solid_count=solid_count,
        runtime_versions=versions,
        observation=_redact_observation(observation),
    )
    return WorkerRunResult(diagnostic=diag, payload_a=payload_a, payload_b=payload_b)


def run_worker_a(
    step_path: Path | str,
    *,
    timeout_s: float = DEFAULT_WORKER_TIMEOUT_S,
    deterministic: bool = False,
    extra_env: dict[str, str] | None = None,
    batch_workers: BatchWorkers | None = None,
) -> WorkerRunResult:
    """Run Worker A (cadparts-witness / nanocct) in an isolated subprocess."""
    return _run_worker(
        worker_label="worker_a_cadparts",
        module_name="cad_witness.workers.worker_a",
        step_path=step_path,
        timeout_s=timeout_s,
        deterministic=deterministic,
        extra_env=extra_env,
        batch_workers=batch_workers,
    )


def run_worker_b(
    step_path: Path | str,
    *,
    timeout_s: float = DEFAULT_WORKER_TIMEOUT_S,
    deterministic: bool = False,
    extra_env: dict[str, str] | None = None,
    batch_workers: BatchWorkers | None = None,
) -> WorkerRunResult:
    """Run Worker B (brep-witness-bench + read-only OCP supplement) in an isolated subprocess."""
    return _run_worker(
        worker_label="worker_b_brep_ocp",
        module_name="cad_witness.workers.worker_b",
        step_path=step_path,
        timeout_s=timeout_s,
        deterministic=deterministic,
        extra_env=extra_env,
        batch_workers=batch_workers,
    )
