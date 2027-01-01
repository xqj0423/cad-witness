"""OCP per-face scanner for the closed-world observation layer.

MUST ONLY be executed inside an isolated OCCT worker subprocess (worker_b),
never imported by the main cad-witness process. Reads a STEP file with the
same strict reader discipline as ``worker_b`` and converts every face into a
:class:`~cad_witness.surface_signature.FaceObservation` with a canonical
surface signature. Nothing is dropped: every face enters the manifest.
"""

from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path

from ..surface_signature import (
    TINY_FACE_AREA_MM2,
    FaceObservation,
    SurfaceSignature,
    canonical_cone,
    canonical_cylinder,
    canonical_plane,
    canonical_sphere,
    canonical_torus,
)


class _UnsupportedTransfer(Exception):
    """The container loaded successfully but its shape transfer was incomplete."""


def _strict_shape(step_path: Path):
    from OCP.IFSelect import IFSelect_ItemsByEntity, IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    if reader.ReadFile(str(step_path)) != IFSelect_RetDone:
        raise ValueError("OCCT could not read STEP Part 21 data")
    messages = io.BytesIO()
    reader.PrintCheckLoad(messages, True, IFSelect_ItemsByEntity)
    if messages.getvalue().strip():
        raise ValueError("OCCT reported STEP syntax or entity errors")
    roots = reader.NbRootsForTransfer()
    count = reader.TransferRoots() if roots else 0
    if not count or not reader.NbShapes():
        raise _UnsupportedTransfer("STEP has no transferable shape roots")
    if count != roots:
        raise _UnsupportedTransfer(f"STEP root transfer is incomplete: transferred {count} of {roots} roots")
    messages = io.BytesIO()
    reader.PrintCheckTransfer(messages, True, IFSelect_ItemsByEntity)
    if messages.getvalue().strip():
        raise _UnsupportedTransfer("STEP root transfer reported errors")
    return reader.OneShape()


def _surface_signature(face, surface) -> SurfaceSignature:
    from OCP.GeomAbs import (
        GeomAbs_Cone,
        GeomAbs_Cylinder,
        GeomAbs_Plane,
        GeomAbs_Sphere,
        GeomAbs_Torus,
    )

    stype = surface.GetType()
    if stype == GeomAbs_Plane:
        plane = surface.Plane()
        axis = plane.Axis()
        normal = axis.Direction()
        location = axis.Location()
        return canonical_plane(
            (normal.X(), normal.Y(), normal.Z()), (location.X(), location.Y(), location.Z()),
        )
    if stype == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        axis = cylinder.Axis()
        direction = axis.Direction()
        location = axis.Location()
        return canonical_cylinder(
            (direction.X(), direction.Y(), direction.Z()),
            (location.X(), location.Y(), location.Z()), cylinder.Radius(),
        )
    if stype == GeomAbs_Cone:
        cone = surface.Cone()
        apex = cone.Apex()
        axis = cone.Axis()
        direction = axis.Direction()
        return canonical_cone(
            (direction.X(), direction.Y(), direction.Z()),
            (apex.X(), apex.Y(), apex.Z()), math.degrees(abs(cone.SemiAngle())),
        )
    if stype == GeomAbs_Sphere:
        sphere = surface.Sphere()
        center = sphere.Location()
        return canonical_sphere((center.X(), center.Y(), center.Z()), sphere.Radius())
    if stype == GeomAbs_Torus:
        torus = surface.Torus()
        axis = torus.Axis()
        direction = axis.Direction()
        center = axis.Location()
        return canonical_torus(
            (direction.X(), direction.Y(), direction.Z()),
            (center.X(), center.Y(), center.Z()), torus.MajorRadius(), torus.MinorRadius(),
        )
    return SurfaceSignature(kind="other", subtype=_subtype_name(stype))


_SUBTYPE_NAMES = None


def _subtype_name(stype) -> str:
    """Stable subtype name for non-parametric `other` surfaces, e.g. bspline."""
    global _SUBTYPE_NAMES
    if _SUBTYPE_NAMES is None:
        from OCP.GeomAbs import GeomAbs_BezierSurface, GeomAbs_BSplineSurface

        _SUBTYPE_NAMES = {
            GeomAbs_BSplineSurface: "bspline",
            GeomAbs_BezierSurface: "bezier",
        }
    return _SUBTYPE_NAMES.get(stype, f"occt_surface_type_{int(stype)}")


def _exact_bbox(face) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(face, bbox, False, False)
    low, high = bbox.CornerMin(), bbox.CornerMax()
    return (low.X(), low.Y(), low.Z()), (high.X(), high.Y(), high.Z())


def scan_faces(shape) -> list[FaceObservation]:
    """Enumerate every face with area, centroid, exact bbox and canonical signature."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    faces: list[FaceObservation] = []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face(explorer.Current())
        explorer.Next()
        surface = BRepAdaptor_Surface(face, True)
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        centroid = props.CentreOfMass()
        bbox_min, bbox_max = _exact_bbox(face)
        area = abs(props.Mass())
        faces.append(FaceObservation(
            index=len(faces),
            signature=_surface_signature(face, surface),
            area_mm2=area,
            centroid_mm=(centroid.X(), centroid.Y(), centroid.Z()),
            bbox_min_mm=bbox_min,
            bbox_max_mm=bbox_max,
            tiny=area <= TINY_FACE_AREA_MM2,
        ))
    return faces


def scan_step_file(step_path: Path) -> tuple[str, list[FaceObservation]]:
    """Strict STEP load + SHA-256 digest of the exact bytes on disk."""
    digest = hashlib.sha256(step_path.read_bytes()).hexdigest()
    return digest, scan_faces(_strict_shape(step_path))
