"""CAD Witness v0.1 — Independent STEP geometric verification engine.

Main package MUST NOT import any OCCT bindings (OCP, build123d, nanocct,
cadparts, or brep_witness_bench.ocp_analyzer). All OCCT geometry execution
is strictly isolated in Worker A and Worker B subprocesses.
"""

from .constants import (
    DEFAULT_WORKER_TIMEOUT_S,
    DUAL_SOURCE_CONFLICT_THRESHOLD_MM,
    FLOAT_GUARD_MM,
    REPORT_SCHEMA_VERSION,
    SPEC_SCHEMA_VERSION,
    CheckStatus,
    ExitCode,
    Verdict,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "SPEC_SCHEMA_VERSION",
    "REPORT_SCHEMA_VERSION",
    "FLOAT_GUARD_MM",
    "DUAL_SOURCE_CONFLICT_THRESHOLD_MM",
    "DEFAULT_WORKER_TIMEOUT_S",
    "ExitCode",
    "CheckStatus",
    "Verdict",
]
