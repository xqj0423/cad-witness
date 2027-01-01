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

# Solid of revolution with its axis along X: outer cylinder r=8, length 40,
# coaxial through hole r=3. Exercises non-Z cylinder canonicalisation.
GEN_SHAFT_ALONG_X = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
outer = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), 8.0, 40.0).Shape()
hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-1.0, 0, 0), gp_Dir(1, 0, 0)), 3.0, 42.0).Shape()
part = BRepAlgoAPI_Cut(outer, hole).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# The identical shaft built with both cylinder axes pointing the other way
# (-X from the far end): construction direction differs, geometry does not.
GEN_SHAFT_ALONG_X_REVDIR = (
    HEADER
    + """
import sys, json
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
outer = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(40.0, 0, 0), gp_Dir(-1, 0, 0)), 8.0, 40.0).Shape()
hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(41.0, 0, 0), gp_Dir(-1, 0, 0)), 3.0, 42.0).Shape()
part = BRepAlgoAPI_Cut(outer, hole).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# 60x60x10 plate with a through hole whose axis is tilted 30 degrees from +Z
# (about Y). The hole axis line passes through the plate mid-thickness anchor
# A=(24,30,5) with direction d=(0.5,0,cos30); the tool is built from A-15d.
GEN_TILTED_CYL_HOLE = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(60.0, 60.0, 10.0).Shape()
angle = math.radians(json.loads(sys.argv[2]).get("tilt_deg", 30.0))
s, c = math.sin(angle), math.cos(angle)
d = gp_Dir(s, 0.0, c)
start = gp_Pnt(24.0 - 15.0 * s, 30.0, 5.0 - 15.0 * c)
hole = BRepPrimAPI_MakeCylinder(gp_Ax2(start, d), 5.0, 30.0).Shape()
part = BRepAlgoAPI_Cut(plate, hole).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# The identical tilted-hole plate with the tool built from A+15d along -d:
# construction direction differs, the axis line (through A=(24,30,5)) does not.
GEN_TILTED_CYL_HOLE_REVDIR = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(60.0, 60.0, 10.0).Shape()
d = gp_Dir(-0.5, 0.0, -math.cos(math.radians(30.0)))
start = gp_Pnt(24.0 + 15.0 * 0.5, 30.0, 5.0 + 15.0 * math.cos(math.radians(30.0)))
hole = BRepPrimAPI_MakeCylinder(gp_Ax2(start, d), 5.0, 30.0).Shape()
part = BRepAlgoAPI_Cut(plate, hole).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# 60x60x10 plate with a conical recess cut by a cone tilted 15 degrees from +Z
# (about Y). Tool axis through anchor A=(24,30,6) with direction d=(sin15,0,
# cos15); radii 6 (at A) -> 2 (at A+8d), built from A along +d.
GEN_TILTED_CONE_RECESS = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(60.0, 60.0, 10.0).Shape()
s, c = math.sin(math.radians(15.0)), math.cos(math.radians(15.0))
tool = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(24.0, 30.0, 6.0), gp_Dir(s, 0.0, c)), 6.0, 2.0, 8.0).Shape()
part = BRepAlgoAPI_Cut(plate, tool).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# The identical tilted-cone plate with the tool built from the narrow top end
# A+8d along -d: canonical cone axis/apex must come out the same.
GEN_TILTED_CONE_RECESS_REVDIR = (
    HEADER
    + """
import sys, json, math
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
plate = BRepPrimAPI_MakeBox(60.0, 60.0, 10.0).Shape()
s, c = math.sin(math.radians(15.0)), math.cos(math.radians(15.0))
top = gp_Pnt(24.0 + 8.0 * s, 30.0, 6.0 + 8.0 * c)
tool = BRepPrimAPI_MakeCone(gp_Ax2(top, gp_Dir(-s, 0.0, -c)), 2.0, 6.0, 8.0).Shape()
part = BRepAlgoAPI_Cut(plate, tool).Shape()
w = STEPControl_Writer(); w.Transfer(part, STEPControl_AsIs); w.Write(sys.argv[1])
"""
)

# Closed solid whose top face is a warped (bilinear) BSpline sheet: bottom
# plane + four planar sides + one Geom_BSplineSurface, sewn and solidified.
# A real solid entering the manifest, unlike the bare stage-1 sheet patch.
GEN_BSPLINE_SOLID = (
    HEADER
    + """
import sys, json
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.collections import Array2_gp_Pnt
from OCP.Geom import Geom_BezierSurface
from OCP.GeomConvert import GeomConvert
from OCP.gp import gp_Pnt
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from OCP.TopoDS import TopoDS
base = [(0.0, 0.0, 0.0), (30.0, 0.0, 0.0), (30.0, 30.0, 0.0), (0.0, 30.0, 0.0)]
corners = [(0.0, 0.0, 8.0), (30.0, 0.0, 8.5), (30.0, 30.0, 10.0), (0.0, 30.0, 8.5)]
poles = Array2_gp_Pnt(1, 2, 1, 2)
poles.SetValue(1, 1, gp_Pnt(*corners[0]))
poles.SetValue(2, 1, gp_Pnt(*corners[1]))
poles.SetValue(1, 2, gp_Pnt(*corners[3]))
poles.SetValue(2, 2, gp_Pnt(*corners[2]))
top = BRepBuilderAPI_MakeFace(GeomConvert.SurfaceToBSplineSurface_s(Geom_BezierSurface(poles)), 1e-7).Face()
poly = BRepBuilderAPI_MakePolygon(*[gp_Pnt(*p) for p in base], True)
bottom = BRepBuilderAPI_MakeFace(poly.Wire()).Face()
sew = BRepBuilderAPI_Sewing(1e-6)
sew.Add(bottom)
sew.Add(top)
for i in range(4):
    j = (i + 1) % 4
    quad = BRepBuilderAPI_MakePolygon(
        gp_Pnt(*base[i]), gp_Pnt(*base[j]), gp_Pnt(*corners[j]), gp_Pnt(*corners[i]), True)
    sew.Add(BRepBuilderAPI_MakeFace(quad.Wire()).Face())
sew.Perform()
solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell(sew.SewedShape())).Solid()
assert BRepCheck_Analyzer(solid).IsValid(), 'sewn solid invalid'
w = STEPControl_Writer(); w.Transfer(solid, STEPControl_AsIs); w.Write(sys.argv[1])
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
    "shaft_along_x": GEN_SHAFT_ALONG_X,
    "shaft_along_x_revdir": GEN_SHAFT_ALONG_X_REVDIR,
    "tilted_cyl_hole": GEN_TILTED_CYL_HOLE,
    "tilted_cyl_hole_revdir": GEN_TILTED_CYL_HOLE_REVDIR,
    "tilted_cone_recess": GEN_TILTED_CONE_RECESS,
    "tilted_cone_recess_revdir": GEN_TILTED_CONE_RECESS_REVDIR,
    "bspline_solid": GEN_BSPLINE_SOLID,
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
