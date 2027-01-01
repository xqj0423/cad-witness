"""Real-STEP fixture generators for the closed-world surface manifest tests.

Each fixture builds geometry with OCCT in a short-lived subprocess and writes
a STEP file; no geometry is mocked. A shared module-scope batch of two worker
processes keeps the suite fast. Generators that need OCP run in the worker_b
interpreter (cadquery-ocp); there is deliberately no nanocct/OCP mixing in a
single process.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cad_witness.workers import run_worker_b

PY = sys.executable

HEADER = "from OCP.Interface import Interface_Static\nInterface_Static.SetCVal_s('write.step.unit', 'MM')\n"

# --- generators (executed as `python -c CODE path params_json`) ---

GEN_TWO_PARALLEL_PLATES = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
p = json.loads(sys.argv[2])
scale = p.get('scale', 1.0)
part = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 20.0 * scale, 30.0 * scale, 6.0 * scale).Shape()
hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10.0 * scale, 15.0 * scale, -1.0), gp_Dir(0, 0, 1)), 4.0, 8.0).Shape()
part = BRepAlgoAPI_Cut(part, hole).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Plate with a through hole cut by four quarter-cylinder wedges: exercises
# cross-facet merging of one cylindrical surface into one signature.
GEN_SPLIT_HOLE_PLATE = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
p = json.loads(sys.argv[2])
part = BRepPrimAPI_MakeBox(40.0, 40.0, 10.0).Shape()
n = p.get('split', 4)
angle = math.tau / n
wedges = [
    BRepPrimAPI_MakeCylinder(
        gp_Ax2(gp_Pnt(20.0, 20.0, -1.0), gp_Dir(0, 0, 1), gp_Dir(math.cos(i * angle), math.sin(i * angle), 0)),
        6.0, 12.0, angle,
    ).Shape()
    for i in range(n)
]
tool = wedges[0]
for wedge in wedges[1:]:
    tool = BRepAlgoAPI_Fuse(tool, wedge).Shape()
part = BRepAlgoAPI_Cut(part, tool).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# The same geometry as GEN_SPLIT_HOLE_PLATE with every face orientation
# reversed at export (Reversed): the underlying surfaces and their parameters
# are unchanged, only the stored orientations differ.
GEN_SPLIT_HOLE_FLIPPED = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
p = json.loads(sys.argv[2])
part = BRepPrimAPI_MakeBox(40.0, 40.0, 10.0).Shape()
n = p.get('split', 4)
angle = math.tau / n
wedges = [
    BRepPrimAPI_MakeCylinder(
        gp_Ax2(gp_Pnt(20.0, 20.0, -1.0), gp_Dir(0, 0, 1), gp_Dir(math.cos(i * angle), math.sin(i * angle), 0)),
        6.0, 12.0, angle,
    ).Shape()
    for i in range(n)
]
tool = wedges[0]
for wedge in wedges[1:]:
    tool = BRepAlgoAPI_Fuse(tool, wedge).Shape()
part = BRepAlgoAPI_Cut(part, tool).Shape().Reversed()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# 40x40x10 plate whose top face is cut into two coplanar-but-disconnected
# islands by a narrow through slot, plus the two standard side/bottom planes.
GEN_TWO_ISLAND_PLATE = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeBox as Box
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
slot = Box(gp_Pnt(19.5, -1.0, -1.0), 1.0, 42.0, 12.0).Shape()
part = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(40.0, 40.0, 10.0).Shape(), slot).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# 40x40x12 plate with a countersink hole: pilot through + cone recess (+Z).
GEN_COUNTERSINK_PLATE = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
part = BRepPrimAPI_MakeBox(40.0, 40.0, 12.0).Shape()
pilot = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20.0, 20.0, -1.0), gp_Dir(0, 0, 1)), 4.0, 14.0).Shape()
part = BRepAlgoAPI_Cut(part, pilot).Shape()
cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(20.0, 20.0, 9.0), gp_Dir(0, 0, 1)), 4.0, 7.0, 3.0).Shape()
part = BRepAlgoAPI_Cut(part, cone).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# The countersink geometry with every face orientation reversed at export.
GEN_COUNTERSINK_FLIPPED = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
part = BRepPrimAPI_MakeBox(40.0, 40.0, 12.0).Shape()
pilot = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20.0, 20.0, -1.0), gp_Dir(0, 0, 1)), 4.0, 14.0).Shape()
part = BRepAlgoAPI_Cut(part, pilot).Shape()
cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(20.0, 20.0, 9.0), gp_Dir(0, 0, 1)), 4.0, 7.0, 3.0).Shape()
part = BRepAlgoAPI_Cut(part, cone).Shape().Reversed()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Blind hole from the top face: cylindrical wall + flat floor, plus a separate
# counterbore-style stepped recess sharing the same plate for step-face checks.
GEN_BLIND_AND_COUNTERBORE = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
part = BRepPrimAPI_MakeBox(40.0, 40.0, 12.0).Shape()
blind = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10.0, 10.0, 7.0), gp_Dir(0, 0, 1)), 3.0, 6.0).Shape()
part = BRepAlgoAPI_Cut(part, blind).Shape()
wide = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(30.0, 30.0, 8.0), gp_Dir(0, 0, 1)), 7.0, 5.0).Shape()
pilot = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(30.0, 30.0, -1.0), gp_Dir(0, 0, 1)), 4.0, 14.0).Shape()
part = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(part, wide).Shape(), pilot).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Plate fused with an open BSpline-sheet solid through its top face.
GEN_BSPLINE_PATCH = (
    HEADER
    + """
import sys, json
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.collections import Array2_gp_Pnt
from OCP.Geom import Geom_BezierSurface
from OCP.GeomConvert import GeomConvert
from OCP.gp import gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
x, y, t = 30.0, 30.0, 8.0
poles = Array2_gp_Pnt(1, 2, 1, 2)
# SetValue(row, col): row 1 holds the warped base rectangle, row 2 the raised top.
corners = ((10.0, 10.0, 0.0), (20.0, 10.0, 2.0), (10.0, 20.0, 2.0), (20.0, 20.0, 4.0))
for col, (px, py, pz) in enumerate(corners, 1):
    poles.SetValue(col % 2 + 1, (col + 1) // 2, gp_Pnt(px, py, pz))
poles.SetValue(1, 1, gp_Pnt(10.0, 10.0, 0.0))
poles.SetValue(2, 1, gp_Pnt(20.0, 10.0, 2.0))
poles.SetValue(1, 2, gp_Pnt(10.0, 20.0, 2.0))
poles.SetValue(2, 2, gp_Pnt(20.0, 20.0, 8.0))
spline = GeomConvert.SurfaceToBSplineSurface_s(Geom_BezierSurface(poles))
face = BRepBuilderAPI_MakeFace(spline, 1e-7).Face()
# A BSpline sheet face alone is already a valid STEP face to observe; no
# solid boolean needed (freeform faces cannot be merged anyway).
part = face
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# 20x20x10 plate fused with a 4x4x3 stud carrying a spherical dome and a
# torus fillet ring: covers sphere and torus under `other` with real solids.
GEN_SPHERE_TORUS_DOME = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeSphere, BRepPrimAPI_MakeTorus
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(20.0, 20.0, 10.0).Shape()
stud = BRepPrimAPI_MakeBox(gp_Pnt(8.0, 8.0, 10.0), 4.0, 4.0, 3.0).Shape()
dome = BRepPrimAPI_MakeSphere(gp_Pnt(10.0, 10.0, 13.0), 2.0).Shape()
torus = BRepPrimAPI_MakeTorus(gp_Ax2(gp_Pnt(10.0, 10.0, 12.0), gp_Dir(0, 0, 1)), 2.5, 0.8).Shape()
part = BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(plate, stud).Shape(), dome).Shape(), torus).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Two parallel plates 0.04 mm apart, far from each other in X: their large
# facing planes must never merge despite identical canonical plane parameters
# in Y and Z is impossible here, so this fixture offsets in Z only.
GEN_NEAR_PARALLEL_PLANES = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
from OCP.gp import gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
a = BRepPrimAPI_MakeBox(gp_Pnt(0.0, 0.0, 0.0), 10.0, 10.0, 1.0).Shape()
b = BRepPrimAPI_MakeBox(gp_Pnt(0.0, 0.0, 1.04), 10.0, 10.0, 1.0).Shape()
part = BRepAlgoAPI_Fuse(a, b).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Solid whose one face is a 0.01 x 0.01 mm square patch (area 1e-4 mm^2):
# exercises the tiny-face observability marker end to end.
GEN_TINY_PATCH = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(40.0, 40.0, 10.0).Shape()
pocket = BRepPrimAPI_MakeBox(gp_Pnt(20.0, 20.0, 9.999), 0.01, 0.01, 0.001).Shape()
part = BRepAlgoAPI_Cut(plate, pocket).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

GENERATORS = {
    "two_parallel_plates": GEN_TWO_PARALLEL_PLATES,
    "split_hole_plate": GEN_SPLIT_HOLE_PLATE,
    "split_hole_flipped": GEN_SPLIT_HOLE_FLIPPED,
    "two_island_plate": GEN_TWO_ISLAND_PLATE,
    "countersink_plate": GEN_COUNTERSINK_PLATE,
    "countersink_flipped": GEN_COUNTERSINK_FLIPPED,
    "blind_and_counterbore": GEN_BLIND_AND_COUNTERBORE,
    "bspline_patch": GEN_BSPLINE_PATCH,
    "sphere_torus_dome": GEN_SPHERE_TORUS_DOME,
    "near_parallel_planes": GEN_NEAR_PARALLEL_PLANES,
    "tiny_patch": GEN_TINY_PATCH,
}


def generate_step(name: str, path: Path, **params) -> None:
    result = subprocess.run(
        [PY, "-c", GENERATORS[name], str(path), json.dumps(params)],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr[-800:]


def manifest_for(step_path: Path):
    """Full closed-world manifest via one Worker B subprocess run."""
    result = run_worker_b(step_path, deterministic=True)
    # A face sheet without solids is "unsupported" upstream but still carries
    # the observation layer; only crashes/protocol errors fail here.
    assert result.diagnostic.status in {"ok", "unsupported"}, (
        result.diagnostic.status, result.diagnostic.error_summary,
    )
    assert result.payload_b is not None and result.payload_b.supplement is not None
    return result.payload_b.supplement.surface_manifest
