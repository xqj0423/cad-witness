"""Isolated subprocess workers package.

IMPORTANT: Importing this package MUST NOT import any OCCT bindings.
Only protocol models and the subprocess runner are exposed here.
"""

from typing import TYPE_CHECKING

from .protocol import (
    CapPlaneInfo,
    WorkerAOutput,
    WorkerBOutput,
    WorkerBSupplement,
    WorkerRequest,
)

if TYPE_CHECKING:
    from .result import WorkerRunResult
    from .runner import run_worker_a, run_worker_b


def __getattr__(name: str):
    if name == "WorkerRunResult":
        from .result import WorkerRunResult
        return WorkerRunResult
    if name in {"run_worker_a", "run_worker_b"}:
        from . import runner
        return getattr(runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "CapPlaneInfo",
    "WorkerRequest",
    "WorkerAOutput",
    "WorkerBOutput",
    "WorkerBSupplement",
    "WorkerRunResult",
    "run_worker_a",
    "run_worker_b",
]
