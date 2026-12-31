"""Worker A subprocess entrypoint: cadparts-witness 0.3.0 (build123d / nanocct).

MUST ONLY be executed as an isolated subprocess (`python -m cad_witness.workers.worker_a`).
Never import this module from the main cad-witness process.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
import time
from pathlib import Path
from typing import Any

from ..constants import SUBPROCESS_PROTOCOL_VERSION
from .protocol import WorkerAOutput, WorkerRequest, serve_worker, snapshot_step


def _pkg_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in ("cadparts-witness", "build123d", "nanocct"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "unknown"
    return versions


def _execute(req: WorkerRequest) -> WorkerAOutput:
    # Optional test-only fault injection for protocol crash/timeout tests.
    fault = os.environ.get("CAD_WITNESS_TEST_FAULT_A", "")
    if fault == "crash":
        sys.stderr.write("injected worker_a crash\n")
        sys.stderr.flush()
        raise SystemExit(17)
    if fault == "timeout":
        time.sleep(10.0)

    versions = _pkg_versions()
    try:
        with snapshot_step(Path(req.step_path)) as (snapshot, digest):
            return _inspect(snapshot, digest, versions)
    except OSError:
        return WorkerAOutput(
            protocol_version=SUBPROCESS_PROTOCOL_VERSION, status="input_error", error_code="STEP_READ_ERROR",
            reason="Worker A could not read the STEP input",
            runtime_versions=versions,
        )


def _restore_step_coordinates(data: dict[str, Any], offset: tuple[float, float, float]) -> None:
    dx, dy, dz = offset
    for hole in data["holes"]:
        hole["x"] += dx
        hole["y"] += dy
        hole["z"] += dz
        hole["evidence"]["end_z"] += dz
        for stage in hole["stages"]:
            stage["x"] += dx
            stage["y"] += dy
            stage["z_min"] += dz
            stage["z_max"] += dz

    outline = data["outline"]
    if "planes_z" in outline:
        outline["planes_z"] = [z + dz for z in outline["planes_z"]]
        for profile in outline["profiles"]:
            if "vertices" in profile:
                profile["vertices"] = [[x + dx, y + dy] for x, y in profile["vertices"]]
            elif "center" in profile:
                x, y = profile["center"]
                profile["center"] = [x + dx, y + dy]


def _extract_in_stable_coordinates(model) -> dict[str, Any]:
    from cadparts.holes import Unsupported, extract

    try:
        return extract(model)
    except Unsupported as original:
        # cadparts-witness 0.3.0 can lose a near-surface material probe at large
        # coordinates. Retry the same probes on a rigid translation of the same shape.
        if ": uncertain material at " not in str(original):
            raise
        dx, dy, dz = model.bounding_box().min
        if (dx, dy, dz) == (0, 0, 0):
            raise
        try:
            data = extract(model.translate((-dx, -dy, -dz)))
        except Unsupported:
            raise original from None
        _restore_step_coordinates(data, (dx, dy, dz))
        return data


def _inspect(step_path: Path, digest: str, versions: dict[str, str]) -> WorkerAOutput:
    from cadparts.holes import Unsupported
    from cadparts.verify import load_step

    provenance = {
        "protocol_version": SUBPROCESS_PROTOCOL_VERSION, "observed_step_sha256": digest, "runtime_versions": versions,
    }
    try:
        model = load_step(step_path)
    except Unsupported as exc:
        return WorkerAOutput(
            status="unsupported",
            load_ok=False,
            extract_ok=False,
            error_code="STEP_INCOMPLETE_ROOT_TRANSFER",
            reason=str(exc),
            **provenance,
        )
    except ValueError as exc:
        msg = str(exc)
        low = msg.lower()
        if any(reason in low for reason in ("no step roots", "empty step transfer", "transfer reported errors")):
            return WorkerAOutput(
                status="unsupported",
                load_ok=False,
                extract_ok=False,
                error_code="STEP_EMPTY_TRANSFER",
                reason=msg,
                **provenance,
            )
        return WorkerAOutput(
            status="input_error",
            load_ok=False,
            extract_ok=False,
            error_code="STEP_LOAD_ERROR",
            reason=msg,
            **provenance,
        )
    except Exception as exc:
        return WorkerAOutput(
            status="error",
            load_ok=False,
            extract_ok=False,
            error_code="WORKER_A_LOAD_EXCEPTION",
            reason=f"{type(exc).__name__} in Worker A",
            **provenance,
        )

    # Strict STEP load succeeded. Now attempt cadparts Z-axis hole/cap extraction.
    # If extract() raises Unsupported (e.g. multi-solid, open shell, non-Z face),
    # report load_ok=True, extract_ok=False cleanly so main orchestrator can still
    # evaluate Worker B's topological/validity checks (FAIL vs UNSUPPORTED).
    try:
        extracted = _extract_in_stable_coordinates(model)
        return WorkerAOutput(
            status="ok",
            load_ok=True,
            extract_ok=True,
            data=extracted,
            **provenance,
        )
    except Unsupported as exc:
        return WorkerAOutput(
            status="unsupported",
            load_ok=True,
            extract_ok=False,
            error_code="CADPARTS_EXTRACT_UNSUPPORTED",
            reason=str(exc),
            **provenance,
        )
    except Exception as exc:
        return WorkerAOutput(
            status="error",
            load_ok=True,
            extract_ok=False,
            error_code="WORKER_A_EXTRACT_EXCEPTION",
            reason=f"{type(exc).__name__} in Worker A",
            **provenance,
        )


def main() -> int:
    return serve_worker(_execute, batch=sys.argv[1:] == ["--batch-worker"])


if __name__ == "__main__":
    raise SystemExit(main())
