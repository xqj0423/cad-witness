"""Main-process result model; not needed by isolated worker entrypoints."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from ..report_schema import WorkerDiagnostic
from .protocol import WorkerAOutput, WorkerBOutput


class WorkerRunResult(BaseModel):
    """Combined subprocess diagnostic and parsed worker output (if any)."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    diagnostic: WorkerDiagnostic
    payload_a: WorkerAOutput | None = None
    payload_b: WorkerBOutput | None = None
