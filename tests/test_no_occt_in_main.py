"""Verify Condition 1 invariant: main cad-witness process MUST NOT import OCCT."""

from __future__ import annotations

import subprocess
import sys

FORBIDDEN_PREFIXES = (
    "OCP",
    "cadquery",
    "build123d",
    "nanocct",
    "cadparts",
    "brep_witness_bench",
)


def test_main_process_imports_zero_occt_modules() -> None:
    code = (
        "import sys, json\n"
        "import cad_witness\n"
        "import cad_witness.constants\n"
        "import cad_witness.spec_schema\n"
        "import cad_witness.report_schema\n"
        "import cad_witness.workers\n"
        "import cad_witness.workers.protocol\n"
        "import cad_witness.workers.runner\n"
        "import cad_witness.engine\n"
        "import cad_witness.cli\n"
        "print(json.dumps(sorted(sys.modules.keys())))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    loaded = __import__("json").loads(proc.stdout)
    violations = [
        m
        for m in loaded
        if any(m == p or m.startswith(p + ".") for p in FORBIDDEN_PREFIXES)
    ]
    assert violations == [], f"Main process imported forbidden OCCT/upstream modules: {violations}"


def test_cli_import_defers_geometry_matching_dependencies() -> None:
    code = (
        "import sys\n"
        "import cad_witness.cli\n"
        "assert not {'numpy', 'scipy', 'cad_witness.checks'} & sys.modules.keys()\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)


def test_worker_protocol_import_defers_main_process_models() -> None:
    code = (
        "import sys\n"
        "import cad_witness.workers.worker_a, cad_witness.workers.worker_b\n"
        "assert not {'cad_witness.report_schema', 'cad_witness.spec_schema', "
        "'cad_witness.workers.runner'} & sys.modules.keys()\n"
        "from cad_witness.workers.protocol import WorkerRunResult as legacy\n"
        "from cad_witness.workers import WorkerRunResult\n"
        "assert WorkerRunResult is legacy\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
