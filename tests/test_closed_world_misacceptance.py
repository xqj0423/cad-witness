"""Closed-world mis-acceptance reproduction suite (stage 2B acceptance matrix).

Baseline: 80x60x12 plate with 4 through holes and one shared spec. Six
adversarial variants keep the envelope, thickness and hole table untouched
while violating closed-world completeness in different ways, plus two small
adversarial features added in stage 2B. Every part is real OCCT geometry
written to STEP and verified through the real CLI (`cad-witness verify`),
no mocks. Synthetic-manifest tests live in test_closed_world_completeness.py.

Acceptance contract:
- `completeness: "closed"` puts the sixth check into the verdict. All closed
  violations must FAIL overall, even when their base checks are UNSUPPORTED
  (closed completeness FAIL dominates UNSUPPORTED).
- The default `completeness` is `"open"` (old specs omit the field). The open
  verdicts use only the original five checks and must match the post-rebase
  measured table:
    baseline              PASS 0
    pocket                UNSUPPORTED 3
    boss                  UNSUPPORTED 3
    chamfered_corners     UNSUPPORTED 3  (2A pre-rebase was PASS; the v0.4.1
                                         fillet fix makes dimensions UNSUPPORTED)
    internal_cavity       FAIL 1
    pocket_coplanar_boss  UNSUPPORTED 3
    wavy_bbox             UNSUPPORTED 3
    small_pit             UNSUPPORTED 3
    fine_chamfer          UNSUPPORTED 3
  The stage 2A mis-PASS xfail for chamfered_corners is replaced by a formal
  closed-mode FAIL assertion.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from cad_witness.report_schema import export_report_json_schema

PY = sys.executable

HOLES = ((16.0, 15.0), (64.0, 15.0), (16.0, 45.0), (64.0, 45.0))

PRELUDE = (
    "import sys, math\n"
    "from OCP.Interface import Interface_Static\n"
    "Interface_Static.SetCVal_s('write.step.unit', 'MM')\n"
    "from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism\n"
    "from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Common\n"
    "from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer\n"
    "from OCP.TopExp import TopExp_Explorer, TopExp, TopExp\n".replace("TopExp, TopExp", "TopExp")
    + "from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE, TopAbs_SOLID\n"
    "from OCP.TopoDS import TopoDS\n"
    "from OCP.BRep import BRep_Tool\n"
    "from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher, Array2_gp_Pnt\n"
    "from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec\n"
    "from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs\n"
    "from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace\n"
    "from OCP.Geom import Geom_BezierSurface\n"
    "from OCP.GeomConvert import GeomConvert\n"
    "HOLES = [(16.0, 15.0), (64.0, 15.0), (16.0, 45.0), (64.0, 45.0)]\n"
    "def cut_holes(shape):\n"
    "    for hx, hy in HOLES:\n"
    "        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(hx, hy, -1.0), gp_Dir(0, 0, 1)), 4.0, 14.0).Shape()\n"
    "        shape = BRepAlgoAPI_Cut(shape, tool).Shape()\n"
    "    return shape\n"
    "def write(shape, path):\n"
    "    w = STEPControl_Writer()\n"
    "    w.Transfer(shape, STEPControl_AsIs)\n"
    "    w.Write(path)\n"
)

BASE_PLATE = "plate = BRepPrimAPI_MakeBox(80.0, 60.0, 12.0).Shape()\n"

_GENERATORS: dict[str, str] = {
    "baseline": (
        PRELUDE + BASE_PLATE + "part = cut_holes(plate)\nwrite(part, sys.argv[1])\n"
    ),
    # 30x30x2 pocket sunk into the top face (floor z=10).
    "pocket": (
        PRELUDE + BASE_PLATE
        + "pocket = BRepPrimAPI_MakeBox(gp_Pnt(25.0, 15.0, 10.0), 30.0, 30.0, 2.1).Shape()\n"
        + "part = cut_holes(BRepAlgoAPI_Cut(plate, pocket).Shape())\nwrite(part, sys.argv[1])\n"
    ),
    # 20x20x3 boss standing on the top face, fully inside the envelope.
    "boss": (
        PRELUDE + BASE_PLATE
        + "boss = BRepPrimAPI_MakeBox(gp_Pnt(30.0, 20.0, 12.0), 20.0, 20.0, 3.0).Shape()\n"
        + "part = cut_holes(BRepAlgoAPI_Fuse(plate, boss).Shape())\nwrite(part, sys.argv[1])\n"
    ),
    # Four vertical corner edges chamfered with 2 mm legs.
    "chamfered_corners": (
        PRELUDE + BASE_PLATE
        + "part = cut_holes(plate)\n"
        + "mk = BRepFilletAPI_MakeChamfer(part)\n"
        + "edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()\n"
        + "TopExp.MapShapesAndAncestors_s(part, TopAbs_EDGE, TopAbs_FACE, edge_faces)\n"
        + "explored = TopExp_Explorer(part, TopAbs_EDGE)\n"
        + "while explored.More():\n"
        + "    edge = TopoDS.Edge(explored.Current())\n"
        + "    pa = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(edge))\n"
        + "    pb = BRep_Tool.Pnt_s(TopExp.LastVertex_s(edge))\n"
        + "    vertical = abs(pa.Z() - pb.Z()) > 11.9 and abs(pa.X() - pb.X()) < 1e-9 and abs(pa.Y() - pb.Y()) < 1e-9\n"
        + "    corner = (min(pa.X(), pb.X()) < 1e-9 or max(pa.X(), pb.X()) > 79.9) "
        "and (min(pa.Y(), pb.Y()) < 1e-9 or max(pa.Y(), pb.Y()) > 59.9)\n"
        + "    if vertical and corner:\n"
        + "        mk.Add(2.0, 2.0, edge, TopoDS.Face(edge_faces.FindFromKey(edge).First()))\n"
        + "    explored.Next()\n"
        + "part = mk.Shape()\n"
        + "part = cut_holes(part)\nwrite(part, sys.argv[1])\n"
    ),
    # Single solid with an internal void: cut the cavity, keep the outer
    # solid, and let the STEP writer emit BREP_WITH_VOIDS.
    "internal_cavity": (
        PRELUDE + BASE_PLATE
        + "cavity = BRepPrimAPI_MakeBox(gp_Pnt(20.0, 15.0, 3.0), 40.0, 30.0, 6.0).Shape()\n"
        + "cut = BRepAlgoAPI_Cut(plate, cavity).Shape()\n"
        + "keep = None\n"
        + "exp = TopExp_Explorer(cut, TopAbs_SOLID)\n"
        + "while exp.More():\n"
        + "    s = TopoDS.Solid(exp.Current())\n"
        + "    from OCP.Bnd import Bnd_Box\n"
        + "    from OCP.BRepBndLib import BRepBndLib\n"
        + "    b = Bnd_Box(); BRepBndLib.AddOptimal_s(s, b, False, False)\n"
        + "    if abs(b.CornerMin().Z()) < 1e-9:\n"
        + "        keep = s\n"
        + "    exp.Next()\n"
        + "part = cut_holes(keep)\nwrite(part, sys.argv[1])\n"
    ),
    # 30x30x2 pocket whose floor carries a 10x10x2 boss with its top
    # exactly coplanar with the plate top (z=12).
    "pocket_coplanar_boss": (
        PRELUDE + BASE_PLATE
        + "pocket = BRepPrimAPI_MakeBox(gp_Pnt(25.0, 15.0, 10.0), 30.0, 30.0, 2.1).Shape()\n"
        + "part = BRepAlgoAPI_Cut(plate, pocket).Shape()\n"
        + "boss = BRepPrimAPI_MakeBox(gp_Pnt(35.0, 25.0, 10.0), 10.0, 10.0, 2.0).Shape()\n"
        + "part = BRepAlgoAPI_Fuse(part, boss).Shape()\n"
        + "part = cut_holes(part)\nwrite(part, sys.argv[1])\n"
    ),
    # Wave-shaped top pocket bounded by a Bezier surface, same bbox.
    "wavy_bbox": (
        PRELUDE + BASE_PLATE
        + "poles = Array2_gp_Pnt(1, 2, 1, 2)\n"
        + "poles.SetValue(1, 1, gp_Pnt(25.0, 15.0, 11.4))\n"
        + "poles.SetValue(2, 1, gp_Pnt(55.0, 15.0, 10.6))\n"
        + "poles.SetValue(1, 2, gp_Pnt(25.0, 45.0, 10.6))\n"
        + "poles.SetValue(2, 2, gp_Pnt(55.0, 45.0, 11.4))\n"
        + "bspline = GeomConvert.SurfaceToBSplineSurface_s(Geom_BezierSurface(poles))\n"
        + "wave_face = BRepBuilderAPI_MakeFace(bspline, 1e-7).Face()\n"
        + "prism = BRepPrimAPI_MakePrism(wave_face, gp_Vec(0, 0, -3.0)).Shape()\n"
        + "wave = BRepPrimAPI_MakeBox(gp_Pnt(25.0, 15.0, 11.0), 30.0, 30.0, 1.0).Shape()\n"
        + "part = cut_holes(BRepAlgoAPI_Cut(plate, BRepAlgoAPI_Common(wave, prism).Shape()).Shape())\n"
        + "write(part, sys.argv[1])\n"
    ),
    # Small adversarial feature: 1 x 1 x 0.5 mm pit in the top face.
    "small_pit": (
        PRELUDE + BASE_PLATE
        + "pit = BRepPrimAPI_MakeBox(gp_Pnt(35.0, 25.0, 11.5), 1.0, 1.0, 1.0).Shape()\n"
        + "part = cut_holes(BRepAlgoAPI_Cut(plate, pit).Shape())\nwrite(part, sys.argv[1])\n"
    ),
    # Small adversarial feature: four vertical corner chamfers with 0.3 mm legs.
    "fine_chamfer": (
        PRELUDE + BASE_PLATE
        + "part = cut_holes(plate)\n"
        + "mk = BRepFilletAPI_MakeChamfer(part)\n"
        + "edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()\n"
        + "TopExp.MapShapesAndAncestors_s(part, TopAbs_EDGE, TopAbs_FACE, edge_faces)\n"
        + "explored = TopExp_Explorer(part, TopAbs_EDGE)\n"
        + "while explored.More():\n"
        + "    edge = TopoDS.Edge(explored.Current())\n"
        + "    pa = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(edge))\n"
        + "    pb = BRep_Tool.Pnt_s(TopExp.LastVertex_s(edge))\n"
        + "    vertical = abs(pa.Z() - pb.Z()) > 11.9 and abs(pa.X() - pb.X()) < 1e-9 and abs(pa.Y() - pb.Y()) < 1e-9\n"
        + "    corner = (min(pa.X(), pb.X()) < 1e-9 or max(pa.X(), pb.X()) > 79.9) "
        "and (min(pa.Y(), pb.Y()) < 1e-9 or max(pa.Y(), pb.Y()) > 59.9)\n"
        + "    if vertical and corner:\n"
        + "        mk.Add(0.3, 0.3, edge, TopoDS.Face(edge_faces.FindFromKey(edge).First()))\n"
        + "    explored.Next()\n"
        + "part = mk.Shape()\n"
        + "part = cut_holes(part)\nwrite(part, sys.argv[1])\n"
    ),
}

ORIGINAL_VARIANTS = (
    "baseline", "pocket", "boss", "chamfered_corners", "internal_cavity", "pocket_coplanar_boss", "wavy_bbox",
)
ADDED_VARIANTS = ("small_pit", "fine_chamfer")
VARIANTS = ORIGINAL_VARIANTS + ADDED_VARIANTS
ROOT = Path(__file__).resolve().parents[1]


def _build_step(name: str, path: Path) -> None:
    result = subprocess.run(
        [PY, "-c", _GENERATORS[name], str(path), name],
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-800:]


def _write_spec(path: Path, completeness: str | None = None) -> None:
    spec = {
        "schema_version": "0.1",
        "part_id": "CLOSED-WORLD-PROBE",
        "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed",
            "datum_name": "plate_min_corner_bottom_z",
            "origin_mm": [0.0, 0.0, 0.0],
            "x_axis": [1.0, 0.0, 0.0],
            "y_axis": [0.0, 1.0, 0.0],
            "z_axis": [0.0, 0.0, 1.0],
        },
        "part_type": "rectangular_plate",
        "dimensions": {
            "length_x_mm": 80.0,
            "width_y_mm": 60.0,
            "thickness_mm": 12.0,
            "bbox_min_mm": [0.0, 0.0, 0.0],
            "tolerances": {"envelope_mm": 0.05, "thickness_mm": 0.05},
        },
        "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05},
        "holes": [
            {"id": f"H{i + 1}", "x_mm": x, "y_mm": y, "axis": "+Z", "diameter_mm": 8.0, "kind": "through"}
            for i, (x, y) in enumerate(HOLES)
        ],
    }
    if completeness is not None:
        spec["completeness"] = completeness
    path.write_text(json.dumps(spec, indent=2), encoding="utf-8")


@pytest.fixture(scope="module")
def probe_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("closed_world_probe")
    _write_spec(directory / "shared.open.spec.json")
    _write_spec(directory / "shared.closed.spec.json", "closed")
    for name in VARIANTS:
        _build_step(name, directory / f"{name}.step")
    return directory


@pytest.fixture(scope="module")
def cli_matrix(probe_dir: Path) -> dict[tuple[str, str], dict]:
    results: dict[tuple[str, str], dict] = {}
    for mode, variants in (("open", VARIANTS), ("closed", VARIANTS)):
        spec = probe_dir / f"shared.{mode}.spec.json"
        for variant in variants:
            step = probe_dir / f"{variant}.step"
            proc = subprocess.run(
                [PY, "-m", "cad_witness.cli", "verify", str(step), "--spec", str(spec),
                 "--json", "--deterministic"],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=180,
            )
            assert proc.stdout, f"{mode}/{variant} produced no report; stderr={proc.stderr[-800:]}"
            payload = json.loads(proc.stdout)
            assert proc.returncode == payload["exit_code"], (
                f"{mode}/{variant}: CLI exit {proc.returncode} != report exit {payload['exit_code']}; "
                f"stderr={proc.stderr[-800:]}"
            )
            results[(mode, variant)] = payload
    return results


def _statuses(payload: dict) -> dict[str, str]:
    return {name: check["status"] for name, check in payload["checks"].items()}


def test_closed_baseline_passes_and_reports_manifest_evidence(cli_matrix) -> None:
    payload = cli_matrix[("closed", "baseline")]
    assert (payload["verdict"], payload["exit_code"]) == ("PASS", 0)
    assert set(_statuses(payload).values()) == {"pass"}
    completeness = payload["checks"]["completeness"]
    assert completeness["mode"] == "closed"
    assert completeness["status"] == "pass"
    assert completeness["observation_source"] == "worker_b_brep_ocp"
    assert "single-source" in completeness["source_limitation"]
    assert completeness["unaccounted_area_mm2"] <= completeness["gate_mm2"]
    assert len(completeness["intervals"]) == 4
    assert all(item["status"] == "pass" for item in completeness["intervals"])
    assert completeness["threshold_abs_mm2"] == 0.5
    assert completeness["threshold_rel"] == 1e-4
    jsonschema.validate(payload, export_report_json_schema())
    supplement = payload["worker_diagnostics"]["worker_b"]["observation"]["supplement"]
    manifest = supplement["surface_manifest"]
    assert manifest["group_count"] == len(manifest["groups"]) > 0
    assert manifest["total_area_mm2"] > 0


@pytest.mark.parametrize(
    "variant",
    ["pocket", "boss", "chamfered_corners", "internal_cavity",
     "pocket_coplanar_boss", "wavy_bbox", "small_pit", "fine_chamfer"],
)
def test_closed_violations_fail(cli_matrix, variant: str) -> None:
    payload = cli_matrix[("closed", variant)]
    checks = _statuses(payload)
    assert payload["verdict"] == "FAIL", f"{variant} closed unexpectedly {payload['verdict']}: {checks}"
    assert payload["exit_code"] == 1
    assert checks["completeness"] == "fail", f"{variant} closed completeness did not fail: {checks}"
    assert payload["checks"]["completeness"]["unaccounted_area_mm2"] > (
        payload["checks"]["completeness"]["gate_mm2"]
    )
    if variant in {"pocket", "boss", "pocket_coplanar_boss", "chamfered_corners"}:
        # Closed-mode completeness FAIL must dominate base-check UNSUPPORTED.
        assert "unsupported" in checks.values()


def test_chamfered_corners_closed_fails_overriding_unsupported_dimensions(cli_matrix) -> None:
    """Stage 2A xfail flipped: real STEP chamfer is now rejected in closed mode.

    After the rebase onto v0.4.1 the base dimensions check already returns
    UNSUPPORTED for the chamfered outline; closed completeness supplies the
    confirmed FAIL that makes the overall verdict FAIL.
    """
    payload = cli_matrix[("closed", "chamfered_corners")]
    checks = _statuses(payload)
    assert checks["dimensions"] == "unsupported"
    assert checks["completeness"] == "fail"
    assert payload["verdict"] == "FAIL"


@pytest.mark.parametrize(("variant", "expected_verdict", "expected_exit"), [
    ("baseline", "PASS", 0),
    ("pocket", "UNSUPPORTED", 3),
    ("boss", "UNSUPPORTED", 3),
    # Measured post-rebase table: the v0.4.1 fillet/exterior outline fix makes
    # dimensions UNSUPPORTED. The 2A pre-rebase PASS no longer holds; the
    # default open mode still does not add a completeness FAIL for chamfers.
    ("chamfered_corners", "UNSUPPORTED", 3),
    ("internal_cavity", "FAIL", 1),
    ("pocket_coplanar_boss", "UNSUPPORTED", 3),
    ("wavy_bbox", "UNSUPPORTED", 3),
    ("small_pit", "UNSUPPORTED", 3),
    ("fine_chamfer", "UNSUPPORTED", 3),
])
def test_open_default_preserves_original_five_check_verdicts(
    cli_matrix, variant: str, expected_verdict: str, expected_exit: int,
) -> None:
    payload = cli_matrix[("open", variant)]
    checks = _statuses(payload)
    assert (payload["verdict"], payload["exit_code"]) == (expected_verdict, expected_exit)
    completeness = payload["checks"]["completeness"]
    assert completion_status(completeness) == ("open", "not_verified")
    if variant == "baseline":
        assert {name: status for name, status in checks.items() if name != "completeness"} == {
            name: "pass" for name in ("dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity")
        }


def completion_status(completeness: dict) -> tuple[str, str]:
    return completeness["mode"], completeness["status"]
