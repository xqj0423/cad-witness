"""Frozen constants, exit codes, and status enums for CAD Witness v0.1."""

from __future__ import annotations

import math
from enum import IntEnum, StrEnum

SPEC_SCHEMA_VERSION = "0.1"
REPORT_SCHEMA_VERSION = "0.2"
SUBPROCESS_PROTOCOL_VERSION = "0.1"

# Shared protocol metadata. Kept in this lightweight module so isolated workers
# do not need to import the main-process report model just to validate digests.
SHA256_PATTERN = r"^[0-9a-f]{64}$"
WORKER_VERSIONS = {
    "worker_a": ("cadparts-witness", "build123d", "nanocct"),
    "worker_b": ("brep-witness-bench", "cadquery-ocp"),
}

# Explicit numerical guard for closed-interval tolerance comparison:
# |delta| <= tolerance + FLOAT_GUARD_MM.
# Eliminates IEEE 754 binary floating-point rounding only; NOT an engineering
# tolerance relaxation. Six orders of magnitude below the 0.001 mm resolution
# step (0.050 pass vs 0.051 fail). Reported deltas are always raw unadjusted values.
FLOAT_GUARD_MM: float = 1e-9

# Empirically calibrated dual-source cross-check conflict threshold (mm).
# Measured on 40 public STEP files (33 dual-success, 84 matched Z-axis holes,
# 30 dual-channel thickness pairs, 5 circular OD parts):
#   max radial_xy_diff = 2.92e-6 mm, max diameter_diff = 1.24e-14 mm,
#   max depth_diff = 3.55e-15 mm, max thickness_diff = 7.11e-15 mm,
#   max circular_od_diff = 0.0 mm.
# 0.001 mm provides >340x margin over empirical noise while catching any
# genuine geometric disagreement > 0.001 mm (1/50th of a 0.05 mm tolerance).
DUAL_SOURCE_CONFLICT_THRESHOLD_MM: float = 0.001

DEFAULT_WORKER_TIMEOUT_S: float = 60.0

# Maximum sine of the measured angle from either Z direction (~0.000573 degrees).
GEOM_Z_AXIS_SIN_TOL: float = 1e-5


def is_measured_z_axis(axis: tuple[float, float, float]) -> bool:
    """Accept finite nonzero directions within the STEP B-Rep noise limit."""
    if not all(math.isfinite(value) for value in axis):
        return False
    max_component = max(map(abs, axis))
    if max_component == 0:
        return False
    x, y, z = (component / max_component for component in axis)
    return math.hypot(x, y) <= GEOM_Z_AXIS_SIN_TOL * math.hypot(x, y, z)


# Maximum total angular gap allowed for closed cylindrical wall coverage (degrees).
FULL_CYLINDER_MAX_GAP_DEG: float = 1e-4
SAME_SOURCE_CAP_ALIGNMENT_TOL_MM: float = 1e-5

TIE_EPS_MM: float = 1e-4

V01_LIMITATIONS: tuple[str, ...] = (
    "v0.1 verifies only five declared items (dimensions, hole positions, hole diameters, "
    "topology, solid validity) on STEP models in mm under an explicit coordinate system.",
    "PASS does not certify overall mechanical design correctness, structural strength, "
    "manufacturability, assembly fit, GD&T compliance, or native CAD editability.",
    "OCCT BRepCheck_Analyzer does not provide an exhaustive proof against all possible "
    "geometric self-intersections.",
    "Dual-source observation (cadparts-witness/nanocct and brep-witness-bench/cadquery-ocp) "
    "both belong to the Open CASCADE (OCCT) family; this provides cross-pipeline corroboration, "
    "not two independent CAD kernels.",
)


class ExitCode(IntEnum):
    """CLI exit codes locked for CAD Witness v0.1."""

    PASS = 0
    FAIL = 1
    INPUT_ERROR = 2
    UNSUPPORTED = 3
    INTERNAL_ERROR = 4


class CheckStatus(StrEnum):
    """Per-check verdict status.

    `unsupported` MUST NEVER be converted to `pass`.
    `not_verified` applies only to optional items not declared in the spec
    (e.g., undeclared face_count/edge_count).
    `not_run` applies when evaluation stopped earlier due to priority exit code 2.
    """

    PASS = "pass"
    FAIL = "fail"
    UNSUPPORTED = "unsupported"
    NOT_VERIFIED = "not_verified"
    NOT_RUN = "not_run"


class Verdict(StrEnum):
    """Overall verification verdict mapped 1:1 to ExitCode."""

    PASS = "PASS"
    FAIL = "FAIL"
    UNSUPPORTED = "UNSUPPORTED"
    INPUT_ERROR = "INPUT_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


VERDICT_TO_EXIT_CODE: dict[Verdict, ExitCode] = {
    Verdict.PASS: ExitCode.PASS,
    Verdict.FAIL: ExitCode.FAIL,
    Verdict.INPUT_ERROR: ExitCode.INPUT_ERROR,
    Verdict.UNSUPPORTED: ExitCode.UNSUPPORTED,
    Verdict.INTERNAL_ERROR: ExitCode.INTERNAL_ERROR,
}
