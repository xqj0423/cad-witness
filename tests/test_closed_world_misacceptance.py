"""Closed-world mis-acceptance reproduction suite (stage 2A).

Baseline: 80x60x12 plate with 4 through holes and one shared spec. Six
variants keep the envelope, thickness and hole table untouched while
violating closed-world completeness in a different way. Every part is
real OCCT geometry written to STEP and verified through the real CLI
(`verify_step`), no mocks.

Current verdicts (recorded 2027-01-01, single-source decision: only
Worker B will carry the future completeness check):

  baseline            PASS  0   worker_a ok
  pocket              UNSUPPORTED 3  worker_a unsupported
  boss                UNSUPPORTED 3  worker_a unsupported
  chamfered_corners   PASS  0   worker_a ok         <- MIS-ACCEPTANCE
  internal_cavity     FAIL  1   worker_a unsupported
  pocket_coplanar_boss UNSUPPORTED 3 worker_a unsupported
  wavy_bbox           UNSUPPORTED 3  worker_a unsupported

The chamfered-corners variant is the only current mis-PASS: four angled
chamfer planes exist in the observed manifest but no check accounts for
them. It is marked xfail(strict=True) so wiring the completeness check
later flips it to xpass and forces the assertion update.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from cad_witness.engine import load_spec_binding, verify_step
from cad_witness.report_schema import serialize_report_json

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
}

VARIANTS = tuple(_GENERATORS)


def _build_step(name: str, path: Path) -> None:
    result = subprocess.run(
        [PY, "-c", _GENERATORS[name], str(path), name],
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-800:]


def _write_spec(path: Path) -> None:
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
    path.write_text(json.dumps(spec, indent=2), encoding="utf-8")


@pytest.fixture(scope="module")
def probe_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("closed_world_probe")
    spec = directory / "shared.spec.json"
    _write_spec(spec)
    for name in VARIANTS:
        _build_step(name, directory / f"{name}.step")
    return directory


def _run_cli(probe_dir: Path, variant: str) -> tuple[str, int, dict[str, str], str]:
    step = probe_dir / f"{variant}.step"
    spec = probe_dir / "shared.spec.json"
    binding = load_spec_binding(spec)
    report = verify_step(step, spec, deterministic=True, spec_binding=binding)
    payload = json.loads(serialize_report_json(report, spec_binding=binding))
    worker_a = report.worker_diagnostics["worker_a"].status
    return payload["verdict"], payload["exit_code"], {k: v["status"] for k, v in payload["checks"].items()}, worker_a


def test_baseline_passes_all_checks(probe_dir: Path) -> None:
    verdict, exit_code, checks, worker_a = _run_cli(probe_dir, "baseline")
    assert (verdict, exit_code) == ("PASS", 0)
    assert set(checks.values()) == {"pass"}
    assert worker_a == "ok"


@pytest.mark.parametrize(
    "variant", ["pocket", "boss", "internal_cavity", "pocket_coplanar_boss", "wavy_bbox"],
)
def test_currently_rejected_variants_stay_rejected(probe_dir: Path, variant: str) -> None:
    """Variants the current pipeline already rejects: freeze the current verdict.

    A future completeness check must keep rejecting these parts; the exact
    status (FAIL vs UNSUPPORTED) may change when the check lands, so the
    assertion pins only the rejection, not the exit code.
    """
    verdict, _, _, _ = _run_cli(probe_dir, variant)
    assert verdict in {"FAIL", "UNSUPPORTED"}, f"{variant} unexpectedly accepted: {verdict}"


@pytest.mark.xfail(
    strict=True, reason="chamfered corners are a mis-accepted closed-world violation; "
    "expected FAIL once the completeness check is wired",
)
def test_chamfered_corners_is_rejected(probe_dir: Path) -> None:
    """MIS-ACCEPTANCE today (PASS/exit 0). The observed manifest carries four
    angled chamfer plane groups that no check accounts for. strict xfail: when
    the completeness check lands this xpasses and the pin must flip to FAIL."""
    verdict, exit_code, checks, worker_a = _run_cli(probe_dir, "chamfered_corners")
    assert verdict == "FAIL", (
        f"mis-acceptance fixed unexpectedly: {verdict}/{exit_code}, "
        f"checks={checks}, worker_a={worker_a}"
    )
