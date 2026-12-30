"""JSON stdin/stdout protocol models for Worker A and Worker B subprocesses."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..constants import SHA256_PATTERN, SUBPROCESS_PROTOCOL_VERSION, WORKER_VERSIONS
from ..observations import CapPlaneInfo as CapPlaneInfo
from ..observations import OuterCylinderInfo as OuterCylinderInfo
from ..observations import RawHoleObservation as RawHoleObservation
from ..observations import (
    WorkerAObservation,
    WorkerBInspection,
    WorkerBObservation,
)
from ..observations import WorkerBSupplement as WorkerBSupplement

if TYPE_CHECKING:
    from .result import WorkerRunResult as WorkerRunResult


class WorkerRequest(BaseModel):
    """JSON payload passed to a worker subprocess via stdin."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    protocol_version: Literal["0.1"] = SUBPROCESS_PROTOCOL_VERSION
    step_path: str


def open_protocol_stdout() -> TextIO:
    """In a worker entrypoint, reserve the original pipe for JSON and send native logs to stderr."""
    protocol_fd = os.dup(1)
    try:
        os.dup2(2, 1)
        return os.fdopen(protocol_fd, "w", encoding="utf-8", newline="\n")
    except BaseException:
        os.close(protocol_fd)
        raise


def serve_worker(execute: Callable[[WorkerRequest], BaseModel], *, batch: bool) -> int:
    """Run the one-shot protocol, or answer one newline-delimited request at a time."""
    requests = sys.stdin.buffer if batch else (sys.stdin.buffer.read(),)
    with open_protocol_stdout() as protocol:
        for raw in requests:
            result = execute(WorkerRequest.model_validate_json(raw))
            sys.stdout.flush()
            sys.stderr.flush()
            protocol.write(result.model_dump_json() + "\n")
            protocol.flush()
    return 0


@contextmanager
def snapshot_step(step_path: Path) -> Iterator[tuple[Path, str]]:
    """Hash one read and give native importers a private copy of those exact bytes."""
    raw = step_path.read_bytes()
    with tempfile.TemporaryDirectory(prefix="cad-witness-step-") as directory:
        snapshot = Path(directory) / "input.step"
        snapshot.write_bytes(raw)
        yield snapshot, hashlib.sha256(raw).hexdigest()


def _validate_observation(digest: str | None, versions: dict[str, str], worker: str) -> None:
    if not digest or not re.fullmatch(SHA256_PATTERN, digest):
        raise ValueError("Successful observations require a lowercase STEP SHA-256")
    if set(versions) != set(WORKER_VERSIONS[worker]) or any(
        version.strip().lower() in {"", "unknown", "not_installed"} for version in versions.values()
    ):
        raise ValueError("Successful observations require real versions for exactly the worker's dependencies")


class WorkerAOutput(BaseModel):
    """JSON payload returned by Worker A (cadparts-witness / nanocct) via stdout."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    protocol_version: Literal["0.1"]
    status: Literal["ok", "input_error", "unsupported", "error"]
    load_ok: bool = False
    extract_ok: bool = False
    error_code: str | None = None
    reason: str | None = None
    data: dict[str, Any] | None = None
    observed_step_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    runtime_versions: dict[str, str] = Field(default_factory=dict)


    @model_validator(mode="after")
    def _validate_success(self) -> WorkerAOutput:
        if self.status == "ok" and (self.load_ok is not True or self.extract_ok is not True or self.data is None):
            raise ValueError("Successful Worker A output requires loaded and extracted data")
        if self.data is not None:
            _validate_observation(self.observed_step_sha256, self.runtime_versions, "worker_a")
            WorkerAObservation.model_validate(self.data)
        return self


class WorkerBOutput(BaseModel):
    """JSON payload returned by Worker B (brep-witness-bench / cadquery-ocp) via stdout."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    protocol_version: Literal["0.1"]
    status: Literal["ok", "input_error", "unsupported", "error"]
    step_schema: str | None = None
    step_length_unit: str | None = None
    error_code: str | None = None
    reason: str | None = None
    inspection: dict[str, Any] | None = None
    supplement: WorkerBSupplement | None = None
    observed_step_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    runtime_versions: dict[str, str] = Field(default_factory=dict)


    @model_validator(mode="after")
    def _validate_success(self) -> WorkerBOutput:
        if self.status == "ok" and (self.inspection is None or self.supplement is None):
            raise ValueError("Successful Worker B output requires inspection and supplement")
        if self.inspection is not None or self.supplement is not None:
            _validate_observation(self.observed_step_sha256, self.runtime_versions, "worker_b")
            if self.inspection is None or self.supplement is None:
                raise ValueError("Worker B evidence requires both inspection and supplement")
            inspection = WorkerBInspection.model_validate(self.inspection)
            WorkerBObservation(inspection=inspection, supplement=self.supplement)
        return self


def __getattr__(name: str):
    # Compatibility for callers importing this main-process model from the
    # protocol module. The child processes only need request/output models.
    if name == "WorkerRunResult":
        from .result import WorkerRunResult
        return WorkerRunResult
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
