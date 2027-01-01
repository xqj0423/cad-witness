"""Real Part 21 partial root transfer, including the public CLI report."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from test_cli_skeleton import _write_valid_spec

from cad_witness.engine import load_spec_binding
from cad_witness.report_schema import VerificationReport, validate_report_strict

_GENERATE = """
import io
import json
import re
import sys
from pathlib import Path

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt
from OCP.IFSelect import IFSelect_ItemsByEntity
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer

good, partial = map(Path, sys.argv[1:])
writer = STEPControl_Writer()
for x in (0, 20):
    writer.Transfer(BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10, 10, 10).Shape(), STEPControl_AsIs)
writer.Write(str(good))
text = good.read_text(encoding="ascii")
roots = list(re.finditer(r"PRODUCT_DEFINITION_SHAPE\\('([^']*)','([^']*)',(#\\d+)\\)", text))
assert len(roots) == 2
last = roots[-1]
# Keep the second product and geometry but link its representation through a
# generic property instead of a product-definition shape.
replacement = f"PROPERTY_DEFINITION('design','',{last.group(3)})"
partial.write_text(text[:last.start()] + replacement + text[last.end():], encoding="ascii")

result = {}
for file in (good, partial):
    reader = STEPControl_Reader()
    status = reader.ReadFile(str(file))
    checks = io.BytesIO()
    reader.PrintCheckLoad(checks, True, IFSelect_ItemsByEntity)
    total = reader.NbRootsForTransfer()
    transferred = reader.TransferRoots()
    result[file.name] = [status.name, bool(checks.getvalue().strip()), total, transferred, reader.NbShapes()]
(partial.parent / "counts.json").write_text(json.dumps(result), encoding="utf-8")
"""


def test_real_partial_root_transfer_reports_one_of_two_roots_and_unsupported(tmp_path):
    good, partial = tmp_path / "control.step", tmp_path / "partial.step"
    subprocess.run([sys.executable, "-c", _GENERATE, str(good), str(partial)],
                   check=True, capture_output=True, text=True, encoding="utf-8", timeout=40)
    counts = json.loads((tmp_path / "counts.json").read_bytes())
    assert counts[good.name] == ["IFSelect_RetDone", False, 2, 2, 2]
    assert counts[partial.name] == ["IFSelect_RetDone", False, 2, 1, 1]

    spec = tmp_path / "probe.json"
    _write_valid_spec(spec)
    specification = json.loads(spec.read_bytes())
    specification["part_id"] = "PARTIAL-ROOT-PROBE"
    specification["dimensions"].update(length_x_mm=10, width_y_mm=10, thickness_mm=10)
    spec.write_text(json.dumps(specification), encoding="utf-8")
    entrypoint = Path(sys.executable).with_name("cad-witness.exe" if sys.platform == "win32" else "cad-witness")
    command = [str(entrypoint), "verify", str(partial),
               "--spec", str(spec), "--deterministic", "--json"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert result.returncode == 3, result.stderr
    data = json.loads(result.stdout)
    schema_path = Path(__file__).parents[1] / "schemas/report.v0.2.schema.json"
    Draft202012Validator(json.loads(schema_path.read_bytes())).validate(data)
    validate_report_strict(VerificationReport.model_validate(data), spec_binding=load_spec_binding(spec))
    assert data["verdict"] == "UNSUPPORTED"
    assert all(
        data["checks"][name]["status"] == "unsupported"
        for name in ("dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity")
    )
    assert data["checks"]["completeness"]["status"] == "not_verified"
    for key, path in (("step", partial), ("spec", spec)):
        assert data["inputs"][f"{key}_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    diagnostic = data["worker_diagnostics"]["worker_b"]
    assert diagnostic["status"] == "unsupported"
    assert diagnostic["error_summary"] == "STEP root transfer is incomplete: transferred 1 of 2 roots"
    assert any("transferred 1 of 2 roots" in warning for warning in data["unverified_warnings"])
