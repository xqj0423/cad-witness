"""Diagnostic coverage using a self-generated 80 x 40 x 5 mm polyhedral plate.

The STEP fixture uses planar FACE / POLY_LOOP entities and a regular 16-sided
through bore. It was authored directly as a FACETED_BREP, with no analytic bore.
"""

import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
from test_mcp_server import _payload, _run_with_client
from test_phase2_engine import _hole, _spec

from cad_witness.engine import _has_faceted_brep_representation

ROOT = Path(__file__).resolve().parents[1]
STEP = Path(__file__).parent / "fixtures" / "faceted_polygon_bore.step"
MARKER = b"FACETED_BREP_SHAPE_REPRESENTATION"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (b"#10=" + MARKER + b"('',(#11),#12);", True),
        (b"#10=" + MARKER.lower() + b" /* comment */\n ('',(#11),#12);", True),
        (b"/* #10=" + MARKER + b"('',(#11),#12); */", False),
        (b"#10=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#11),#12);", False),
        (b"#10=X_" + MARKER + b"('',(#11),#12);", False),
        (b"#10=" + MARKER + b"_X('',(#11),#12);", False),
        (b"#10=PRODUCT('label'' #11=" + MARKER + b"(...)', '', '', ());", False),
        (b"/* ' */ #10=" + MARKER + b"('',(#11),#12);", True),
        (b"#10=PRODUCT('/*', '', '', ()); #11=" + MARKER + b"('',(#12),#13);", True),
    ],
)
def test_faceted_representation_entity(text, expected):
    assert _has_faceted_brep_representation(text) is expected


@pytest.fixture
def faceted_spec(tmp_path):
    spec = tmp_path / "spec.json"
    _spec(spec, [_hole("H1", 40, 20)])
    data = json.loads(spec.read_bytes())
    data["dimensions"].update(length_x_mm=80, thickness_mm=5)
    spec.write_text(json.dumps(data), encoding="utf-8")
    return spec


def test_faceted_unsupported_cli(faceted_spec):
    command = [
        sys.executable, "-m", "cad_witness.cli", "verify", str(STEP),
        "--spec", str(faceted_spec), "--deterministic",
    ]
    first, repeated, explain = [
        subprocess.run([*command, mode], capture_output=True, timeout=120)
        for mode in ("--json", "--json", "--explain")
    ]
    assert first.returncode == repeated.returncode == explain.returncode == 3
    assert first.stdout == repeated.stdout
    report = json.loads(first.stdout)
    assert (report["verdict"], report["exit_code"], report["errors"]) == ("UNSUPPORTED", 3, [])
    schema = json.loads((ROOT / "schemas" / "report.v0.2.schema.json").read_bytes())
    jsonschema.Draft202012Validator(schema).validate(report)

    warning, = [item for item in report["unverified_warnings"] if item.startswith("faceted_geometry: ")]
    assert "polygonal approximation" in warning
    assert "cannot verify their positions or diameters" in warning
    assert "Re-export as analytic B-Rep STEP or rebuild the holes with analytic cylindrical faces" in warning
    assert "In a mixed model, rebuilt analytic holes can be checked" in warning
    assert warning in explain.stdout.decode()
    for path in (STEP, faceted_spec):
        assert json.dumps(str(path))[1:-1] not in first.stdout.decode()
        assert path.as_posix() not in first.stdout.decode()
        assert str(path) not in explain.stdout.decode()


def test_faceted_unsupported_mcp_full_report(faceted_spec, tmp_path):
    output = tmp_path / "report.json"

    async def verify(client):
        return await client.call_tool("verify_step", {
            "step_path": str(STEP),
            "spec_path": str(faceted_spec),
            "deterministic": True,
            "include_full_report": True,
            "report_output_path": str(output),
        })

    payload = _payload(_run_with_client(verify))
    assert (payload["verdict"], payload["exit_code"]) == ("UNSUPPORTED", 3)
    assert payload["full_report"] == json.loads(output.read_bytes())
    warning, = [
        item for item in payload["full_report"]["unverified_warnings"]
        if item.startswith("faceted_geometry: ")
    ]
    assert warning in payload["summary_text"]
    assert json.dumps(str(tmp_path))[1:-1] not in json.dumps(payload)
    assert tmp_path.as_posix() not in json.dumps(payload)
