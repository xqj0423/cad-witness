"""Worker B subprocess entrypoint: brep-witness-bench 0.3.0 + read-only OCP supplement.

MUST ONLY be executed as an isolated subprocess (`python -m cad_witness.workers.worker_b`).
Never import this module from the main cad-witness process.

Read-only OCP supplementary checks performed strictly inside Worker B:
1. Free/non-solid shells and orphan faces (bypasses brep-witness-bench 0.3.0
   is_closed omission of non-solid open shells and floating faces).
2. External Z-normal cap planes at bbox z_min (-Z outward) and z_max (+Z outward),
   explicitly separating interior Z-normal planes (such as blind-hole floors).
"""

from __future__ import annotations

import importlib.metadata
import io
import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..constants import SAME_SOURCE_CAP_ALIGNMENT_TOL_MM, SUBPROCESS_PROTOCOL_VERSION, is_measured_z_axis
from ..observations import (
    all_shells_are_closed,
    external_cap_span,
    outer_cylinder_continuous_cap_to_cap,
    outer_cylinder_is_full_360,
    outer_cylinder_matches_external_caps,
    raw_hole_continuous_axial_wall,
    raw_hole_is_full_360,
)
from .protocol import (
    CapPlaneInfo,
    OuterCylinderInfo,
    RawHoleObservation,
    WorkerBOutput,
    WorkerBSupplement,
    WorkerRequest,
    serve_worker,
    snapshot_step,
)

PLANE_GROUP_MM = 1e-7
EXTREME_CAP_MM = 1e-6
CYLINDER_GROUP_MM = 1e-7


def _exact_bbox(shape: Any) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox, False, False)
    low, high = bbox.CornerMin(), bbox.CornerMax()
    return (low.X(), low.Y(), low.Z()), (high.X(), high.Y(), high.Z())


def _cylinder_is_convex(face: Any, surface: Any) -> bool:
    from OCP.TopAbs import TopAbs_REVERSED

    # OCCT's cylinder parameterization is radially outward for a direct Ax3.
    return surface.Cylinder().Position().Direct() != (face.Orientation() == TopAbs_REVERSED)


def _is_blind_floor(face: Any, edge_faces: Any) -> bool:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    edges = TopExp_Explorer(BRepTools.OuterWire_s(face), TopAbs_EDGE)
    if not edges.More():
        return False
    while edges.More():
        neighbours = [TopoDS.Face(other) for other in edge_faces.FindFromKey(edges.Current())
                      if not other.IsSame(face)]
        if not neighbours:
            return False
        for other in neighbours:
            surface = BRepAdaptor_Surface(other, True)
            if surface.GetType() != GeomAbs_Cylinder or _cylinder_is_convex(other, surface):
                return False
        edges.Next()
    return True


def _add_cylinder(groups: list[dict[str, Any]], face: Any, surface: Any, *, convex: bool) -> bool:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer

    cylinder = surface.Cylinder()
    direction = cylinder.Axis().Direction()
    if not is_measured_z_axis((direction.X(), direction.Y(), direction.Z())):
        return False
    sign = 1 if direction.Z() > 0 else -1
    axis = tuple(sign * component for component in (direction.X(), direction.Y(), direction.Z()))
    location = cylinder.Location()
    center = (
        location.X() - location.Z() * direction.X() / direction.Z(),
        location.Y() - location.Z() * direction.Y() / direction.Z(),
    )
    radius = cylinder.Radius()
    bounds_min, bounds_max = _exact_bbox(face)
    u_min, u_max = surface.FirstUParameter(), surface.LastUParameter()
    width = min(math.tau, u_max - u_min)
    v = (surface.FirstVParameter() + surface.LastVParameter()) / 2
    # The endpoint at the counterclockwise start depends on the handedness and axis direction.
    ccw = cylinder.Position().Direct() == (sign > 0)
    u = u_min if ccw else u_max
    point = surface.Value(u, v)
    axis_x = center[0] + point.Z() * direction.X() / direction.Z()
    axis_y = center[1] + point.Z() * direction.Y() / direction.Z()
    start = math.atan2(point.Y() - axis_y, point.X() - axis_x) % math.tau
    end = start + width
    intervals = [(start, min(end, math.tau))]
    if end > math.tau:
        intervals.append((0.0, end - math.tau))
    axial_interval = (bounds_min[2], bounds_max[2], intervals)
    area, inner_cutout = 0.0, False
    if convex:
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        if wires.More():
            wires.Next()
            inner_cutout = wires.More()
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        area = abs(props.Mass())
    for group in groups:
        if (
            abs(group["radius"] - radius) <= CYLINDER_GROUP_MM
            and math.dist(group["center"], center) <= CYLINDER_GROUP_MM
            and math.dist(group["axis"], axis) <= CYLINDER_GROUP_MM
        ):
            group["z_min"] = min(group["z_min"], bounds_min[2])
            group["z_max"] = max(group["z_max"], bounds_max[2])
            group["sections"].append(axial_interval)
            group["faces"].append(face)
            group["lateral_area"] += area
            group["inner_cutout"] |= inner_cutout
            group["face_count"] += 1
            return True
    groups.append(dict(radius=radius, center=center, axis=axis, z_min=bounds_min[2], z_max=bounds_max[2],
                       faces=[face], sections=[axial_interval], lateral_area=area,
                       inner_cutout=inner_cutout, face_count=1))
    return True


def _coverage_degrees(intervals: list[tuple[float, float]]) -> float:
    covered = 0.0
    high = 0.0
    for low, end in sorted(intervals):
        covered += max(0.0, end - max(low, high))
        high = max(high, end)
    return math.degrees(covered)



def _minimum_axial_coverage(cylinder: dict[str, Any], low: float, high: float) -> float:
    """The least angular union of the active faces over the axial span."""
    sections = cylinder["sections"]
    breaks = sorted({low, high, *(bound for lower, upper, _ in sections
                                  for bound in (lower, upper) if low < bound < high)})
    coverages = []
    for start, end in zip(breaks, breaks[1:]):
        if end - start <= CYLINDER_GROUP_MM:
            continue
        middle = (start + end) / 2
        intervals = [arc for lower, upper, arcs in sections if lower < middle < upper for arc in arcs]
        coverages.append(_coverage_degrees(intervals))
    return min(coverages, default=0.0)


def _hole_observation(
    cylinder: dict[str, Any], solids: list[Any], bottom: float | None, top: float | None,
) -> RawHoleObservation:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    low, high = cylinder["z_min"], cylinder["z_max"]
    x, y = cylinder["center"]
    ax, ay, az = cylinder["axis"]
    coverage = _minimum_axial_coverage(cylinder, low, high)
    closed = raw_hole_is_full_360(coverage)
    probe = min(1e-5, (high - low) / 8)
    classifiers = [BRepClass3d_SolidClassifier(solid) for solid in solids]

    def classify(z: float) -> str:
        states = []
        for classifier in classifiers:
            classifier.Perform(gp_Pnt(x + z * ax / az, y + z * ay / az, z), 1e-8)
            states.append(classifier.State())
        if TopAbs_IN in states:
            return "material"
        if states and all(state == TopAbs_OUT for state in states):
            return "void"
        return "unknown"

    kind, opening = "unclassified", None
    if closed and probe > 1e-8 and classify(low + probe) == classify(high - probe) == "void":
        below, above = classify(low - probe), classify(high + probe)
        opens_bottom = (
            bottom is not None and abs(low - bottom) <= SAME_SOURCE_CAP_ALIGNMENT_TOL_MM and below == "void"
        )
        opens_top = top is not None and abs(high - top) <= SAME_SOURCE_CAP_ALIGNMENT_TOL_MM and above == "void"
        if opens_bottom and opens_top:
            kind = "through"
        elif opens_top and below == "material":
            kind, opening = "blind", "+Z"
        elif opens_bottom and above == "material":
            kind, opening = "blind", "-Z"
    return RawHoleObservation(
        center_xy_mm=(x, y), axis=cylinder["axis"], radius_mm=cylinder["radius"],
        diameter_mm=2 * cylinder["radius"], z_min_mm=low, z_max_mm=high, depth_mm=high - low,
        angular_coverage_deg=coverage, is_full_360=closed,
        continuous_axial_wall=raw_hole_continuous_axial_wall(closed, coverage),
        face_count=cylinder["face_count"], kind=kind, opening=opening,
    )


def _complete_turn(intervals: list[tuple[float, float]]) -> bool:
    """Require a full union and a single turn of material, excluding overlapping patches."""
    total = math.fsum(end - start for start, end in intervals)
    covered = math.radians(_coverage_degrees(intervals))
    return abs(total - math.tau) <= 1e-7 and abs(covered - math.tau) <= 1e-7


def _complete_recess_wall(group: dict[str, Any]) -> bool:
    # Ordinary bores can have axial subdivisions. Recess joins require equal Z spans.
    intervals = []
    for low, high, arcs in group["sections"]:
        if abs(low - group["z_min"]) > CYLINDER_GROUP_MM or abs(high - group["z_max"]) > CYLINDER_GROUP_MM:
            return False
        intervals.extend(arcs)
    return _complete_turn(intervals)


def _edges(face: Any):
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    edges = TopExp_Explorer(face, TopAbs_EDGE)
    while edges.More():
        yield TopoDS.Edge(edges.Current())
        edges.Next()


def _transition_groups(transitions: list[Any], edge_faces: Any):
    """Group coplanar line-adjacent planar shoulders and edge-connected cone patches."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Line
    from OCP.TopAbs import TopAbs_REVERSED

    cones = IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    pending_cones: dict[int, Any] = {}
    planes = IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    pending_planes: dict[int, tuple[Any, float, int]] = {}
    for face in transitions:
        surface = BRepAdaptor_Surface(face, True)
        if surface.GetType() == GeomAbs_Cone:
            pending_cones[cones.Add(face)] = face
        else:
            plane = surface.Plane()
            nz = plane.Axis().Direction().Z()
            if face.Orientation() == TopAbs_REVERSED:
                nz = -nz
            sign = 1 if nz > 0 else -1
            pending_planes[planes.Add(face)] = (face, plane.Location().Z(), sign)

    while pending_planes:
        seed_face, seed_z, seed_sign = pending_planes.popitem()[1]
        stack = [seed_face]
        group = []
        while stack:
            face = stack.pop()
            group.append(face)
            for edge in _edges(face):
                if BRep_Tool.Degenerated_s(edge) or BRep_Tool.IsClosed_s(edge, face):
                    continue
                if BRepAdaptor_Curve(edge).GetType() != GeomAbs_Line:
                    continue
                for neighbour in edge_faces.FindFromKey(edge):
                    index = planes.FindIndex(neighbour)
                    if index in pending_planes:
                        nbr_face, nbr_z, nbr_sign = pending_planes[index]
                        if nbr_sign == seed_sign and abs(nbr_z - seed_z) <= PLANE_GROUP_MM:
                            pending_planes.pop(index)
                            stack.append(nbr_face)
        yield group, False

    while pending_cones:
        stack = [pending_cones.popitem()[1]]
        group = []
        while stack:
            face = stack.pop()
            group.append(face)
            for edge in _edges(face):
                for neighbour in edge_faces.FindFromKey(edge):
                    index = cones.FindIndex(neighbour)
                    if index in pending_cones:
                        stack.append(pending_cones.pop(index))
        yield group, True


@dataclass
class _Rim:
    radius: float
    xy: tuple[float, float]
    z: float
    neighbours: list[Any] = field(default_factory=list)
    intervals: list[tuple[float, float]] = field(default_factory=list)


def _round_rims(faces: list[Any], edge_faces: Any) -> list[_Rim]:
    """Merge complementary arcs in world coordinates, retaining every adjacent face."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
    from OCP.TopoDS import TopoDS

    rims: list[_Rim] = []
    for face in faces:
        for edge in _edges(face):
            if BRep_Tool.IsClosed_s(edge, face):
                continue
            neighbours = [other for other in edge_faces.FindFromKey(edge) if not other.IsSame(face)]
            if len(neighbours) != 1:
                return []
            other = TopoDS.Face(neighbours[0])
            curve = BRepAdaptor_Curve(edge)
            if any(other.IsSame(f) for f in faces):
                if curve.GetType() != GeomAbs_Line:  # Only line seams join cone or planar shoulder patches.
                    return []
                continue
            if curve.GetType() != GeomAbs_Circle:
                return []
            circle = curve.Circle()
            if not is_measured_z_axis(circle.Axis().Direction().Coord()):
                return []
            x, y, z = circle.Location().Coord()
            for rim in rims:
                if (abs(rim.radius - circle.Radius()) <= CYLINDER_GROUP_MM
                        and math.dist((*rim.xy, rim.z), (x, y, z)) <= CYLINDER_GROUP_MM):
                    break
            else:
                rim = _Rim(circle.Radius(), (x, y), z)
                rims.append(rim)
            rim.neighbours.append(other)
            first, last = curve.FirstParameter(), curve.LastParameter()
            mid = curve.Value((first + last) / 2)
            width = last - first
            start = (math.atan2(mid.Y() - y, mid.X() - x) - width / 2) % math.tau
            end = start + width
            rim.intervals.append((start, min(end, math.tau)))
            if end > math.tau:
                rim.intervals.append((0.0, end - math.tau))
    return rims if all(_complete_turn(rim.intervals) for rim in rims) else []


def _cone_half_angle(faces: list[Any], small: _Rim, large: _Rim) -> float | None:
    """Every patch must span both rims of the same analytic frustum."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    if not all(BRepAdaptor_Surface(f).GetType() == GeomAbs_Plane for f in large.neighbours):
        return None
    tol = CYLINDER_GROUP_MM
    low, high = sorted((small.z, large.z))
    if high - low <= tol:
        return None
    angle = None
    for face in faces:
        cone = BRepAdaptor_Surface(face).Cone()
        axis = cone.Axis().Direction()
        lower, upper = _exact_bbox(face)
        if (not is_measured_z_axis(axis.Coord()) or abs(lower[2] - low) > tol or abs(upper[2] - high) > tol):
            return None
        semi = abs(cone.SemiAngle())
        if angle is not None and abs(angle - semi) > 1e-9:
            return None
        angle = semi
        x, y, z = cone.Location().Coord()
        for rim in (small, large):
            offset = (rim.z - z) / axis.Z()
            center = (x + offset * axis.X(), y + offset * axis.Y())
            radius = cone.RefRadius() + offset * math.tan(cone.SemiAngle())
            if math.dist(center, rim.xy) > tol or abs(radius - rim.radius) > tol:
                return None
    return math.degrees(angle)


def _join_recesses(
    walls: list[dict[str, Any]], holes: list[RawHoleObservation], transitions: list[Any],
    edge_faces: Any, bottom: float | None, top: float | None,
) -> list[RawHoleObservation]:
    """Join a pilot only across an actual annular shoulder or a complete conical wall."""
    if bottom is None or top is None:
        return holes
    tol = CYLINDER_GROUP_MM
    consumed = set()
    candidates = {
        i for i, (wall, hole) in enumerate(zip(walls, holes, strict=True))
        if hole.kind == "unclassified" and hole.continuous_axial_wall and _complete_recess_wall(wall)
    }

    def wall_at(rim: _Rim, z1: float, z2: float) -> int | None:
        for i in candidates:
            hole = holes[i]
            if (abs(rim.radius - hole.radius_mm) > tol or math.dist(rim.xy, hole.center_xy_mm) > tol
                    or abs(min(z1, z2) - hole.z_min_mm) > tol or abs(max(z1, z2) - hole.z_max_mm) > tol):
                continue
            faces = walls[i]["faces"]
            if (all(any(f.IsSame(n) for f in faces) for n in rim.neighbours)
                    and all(any(f.IsSame(n) for n in rim.neighbours) for f in faces)):
                return i
        return None

    for faces, cone in _transition_groups(transitions, edge_faces):
        rims = _round_rims(faces, edge_faces)
        if len(rims) != 2:
            continue
        small, large = sorted(rims, key=lambda rim: rim.radius)
        if large.radius - small.radius <= tol or math.dist(small.xy, large.xy) > tol:
            continue
        junction = small.z
        if not bottom + tol < junction < top - tol:
            continue
        semi_angle = None
        if cone:
            semi_angle = _cone_half_angle(faces, small, large)
            if semi_angle is None:
                continue
        elif abs(large.z - junction) > tol:
            continue
        for opening, entry, exit_z in (("+Z", top, bottom), ("-Z", bottom, top)):
            pilot = wall_at(small, junction, exit_z)
            if pilot is None:
                continue
            if cone:
                if abs(large.z - entry) > tol:
                    continue
                recess_faces = len(faces)
            else:
                outer = wall_at(large, junction, entry)
                if outer is None:
                    continue
                recess_faces = holes[outer].face_count
                candidates.remove(outer)
                consumed.add(outer)
            candidates.remove(pilot)
            holes[pilot] = holes[pilot].model_copy(update=dict(
                kind="countersink" if cone else "counterbore", opening=opening,
                outer_diameter_mm=2 * large.radius, recess_depth_mm=abs(entry - junction),
                semi_angle_deg=semi_angle, recess_face_count=recess_faces,
            ))
            break
    return [hole for i, hole in enumerate(holes) if i not in consumed]


def _pkg_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in ("brep-witness-bench", "cadquery-ocp"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "unknown"
    return versions


def _surface_manifest(shape: Any, digest: str):
    """Collect the optional per-face observation for closed completeness."""
    from ..surface_signature import build_manifest
    from .face_scan import scan_faces

    return build_manifest(scan_faces(shape), observed_step_sha256=digest)


def _run_ocp_supplement(shape: Any, *, step_digest: str = "") -> WorkerBSupplement:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.collections import (
        IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher,
        IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher,
    )
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS

    # 1. Inspect shells belonging to solids vs free shells & orphan faces outside solids.
    solid_shell_count = 0
    solid_shells_closed = True
    solid_count = 0
    solids = []

    sol_exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while sol_exp.More():
        solid_count += 1
        solid = sol_exp.Current()
        solids.append(solid)
        has_shell = False
        sh_exp = TopExp_Explorer(solid, TopAbs_SHELL)
        while sh_exp.More():
            has_shell = True
            solid_shell_count += 1
            sh = sh_exp.Current()
            if not (bool(sh.Closed()) or bool(BRep_Tool.IsClosed_s(sh))):
                solid_shells_closed = False
            sh_exp.Next()
        if not has_shell:
            solid_shells_closed = False
        sol_exp.Next()

    if solid_count == 0:
        solid_shells_closed = False

    free_shell_count = 0
    free_shells_closed = True
    free_sh_exp = TopExp_Explorer(shape, TopAbs_SHELL, TopAbs_SOLID)
    while free_sh_exp.More():
        free_shell_count += 1
        sh = free_sh_exp.Current()
        if not (bool(sh.Closed()) or bool(BRep_Tool.IsClosed_s(sh))):
            free_shells_closed = False
        free_sh_exp.Next()

    free_face_count = 0
    free_f_exp = TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SHELL)
    while free_f_exp.More():
        free_face_count += 1
        free_f_exp.Next()

    all_shells_closed = all_shells_are_closed(solid_count, solid_shells_closed, free_shell_count, free_face_count)

    bounds_min, bounds_max = _exact_bbox(shape)
    edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_faces)
    unique_edges = IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, unique_edges)

    planes: list[CapPlaneInfo] = []
    cylinders: list[dict[str, Any]] = []
    hole_walls: list[dict[str, Any]] = []
    transitions = []
    non_z_cylinders = 0
    faces = TopExp_Explorer(shape, TopAbs_FACE)
    while faces.More():
        face = TopoDS.Face(faces.Current())
        faces.Next()
        surface = BRepAdaptor_Surface(face, True)
        if surface.GetType() == GeomAbs_Cylinder:
            convex = _cylinder_is_convex(face, surface)
            groups = cylinders if convex else hole_walls
            if not _add_cylinder(groups, face, surface, convex=convex):
                non_z_cylinders += 1
        if surface.GetType() == GeomAbs_Cone:
            transitions.append(face)
        if surface.GetType() != GeomAbs_Plane:
            continue
        plane = surface.Plane()
        nz = plane.Axis().Direction().Z()
        if abs(nz) < 0.9999:
            continue
        if face.Orientation() == TopAbs_REVERSED:
            nz = -nz
        sign = 1 if nz > 0 else -1
        z = plane.Location().Z()
        extreme = bounds_max[2] if sign == 1 else bounds_min[2]
        external = abs(z - extreme) <= EXTREME_CAP_MM and not _is_blind_floor(face, edge_faces)
        if not external:
            transitions.append(face)
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        area = abs(props.Mass())
        for group in planes:
            if (
                group.normal_z_sign == sign and group.is_external_cap == external
                and abs(group.z_mm - z) <= PLANE_GROUP_MM
            ):
                group.area_mm2 += area
                group.face_count += 1
                break
        else:
            planes.append(CapPlaneInfo(z_mm=z, normal_z_sign=sign, area_mm2=area,
                                       face_count=1, is_external_cap=external))

    planes.sort(key=lambda plane: (plane.z_mm, plane.normal_z_sign))
    external_caps = [plane for plane in planes if plane.is_external_cap]
    bottom_z = min((p.z_mm for p in external_caps if p.normal_z_sign == -1), default=None)
    top_z = max((p.z_mm for p in external_caps if p.normal_z_sign == 1), default=None)
    cap_span = external_cap_span(bottom_z, top_z)
    outer_cylinders = []
    for cylinder in cylinders:
        low, high = cylinder["z_min"], cylinder["z_max"]
        coverage = _minimum_axial_coverage(cylinder, low, high)
        spans_caps = outer_cylinder_matches_external_caps(low, high, bottom_z, top_z)
        height = cap_span if spans_caps and cap_span is not None else high - low
        expected_area = math.tau * cylinder["radius"] * height
        full = outer_cylinder_is_full_360(
            coverage, cylinder["inner_cutout"], cylinder["lateral_area"], expected_area,
        )
        cap_coverage = (
            _minimum_axial_coverage(cylinder, bottom_z, top_z)
            if spans_caps and bottom_z is not None and top_z is not None else 0.0
        )
        outer_cylinders.append(OuterCylinderInfo(
            diameter_mm=2 * cylinder["radius"], radius_mm=cylinder["radius"], center_xy_mm=cylinder["center"],
            axis=cylinder["axis"], z_min_mm=cylinder["z_min"], z_max_mm=cylinder["z_max"],
            angular_coverage_deg=coverage, is_full_360=full,
            has_inner_cutout=cylinder["inner_cutout"], lateral_area_mm2=cylinder["lateral_area"],
            expected_full_lateral_area_mm2=expected_area,
            matches_external_caps=spans_caps,
            continuous_cap_to_cap=outer_cylinder_continuous_cap_to_cap(full, spans_caps, cap_coverage),
            face_count=cylinder["face_count"],
        ))

    raw_holes = [_hole_observation(group, solids, bottom_z, top_z) for group in hole_walls]
    if any(h.kind == "unclassified" for h in raw_holes):
        raw_holes = _join_recesses(hole_walls, raw_holes, transitions, edge_faces, bottom_z, top_z)

    try:
        manifest = _surface_manifest(shape, step_digest)
    except Exception:
        manifest = None

    return WorkerBSupplement(
        solid_shell_count=solid_shell_count,
        free_shell_count=free_shell_count,
        free_face_count=free_face_count,
        solid_shells_closed=solid_shells_closed,
        free_shells_closed=free_shells_closed,
        all_shells_closed=all_shells_closed,
        unique_edge_count=unique_edges.Extent(),
        exact_bbox_min_mm=bounds_min,
        exact_bbox_max_mm=bounds_max,
        external_bottom_cap_z_mm=bottom_z,
        external_top_cap_z_mm=top_z,
        external_cap_thickness_mm=cap_span,
        external_cap_planes=external_caps,
        interior_z_planes=[plane for plane in planes if not plane.is_external_cap],
        outer_cylinders=outer_cylinders,
        non_z_cylindrical_face_count=non_z_cylinders,
        raw_holes=raw_holes,
        surface_manifest=manifest,
    )


def _step_length_unit(model: Any) -> str | None:
    from OCP.StepBasic import StepBasic_ConversionBasedUnitAndLengthUnit, StepBasic_SiUnitAndLengthUnit
    from OCP.STEPConstruct import STEPConstruct_UnitContext
    from OCP.StepData import StepData_Factors
    from OCP.StepShape import StepShape_ShapeRepresentation

    # Resolve units attached to the shape representations. An unrelated SI_UNIT
    # entity elsewhere in the Part 21 data does not establish a length unit.
    length_factors = []
    length_types = (StepBasic_SiUnitAndLengthUnit, StepBasic_ConversionBasedUnitAndLengthUnit)
    for index in range(1, model.NbEntities() + 1):
        representation = model.Value(index)
        if not isinstance(representation, StepShape_ShapeRepresentation):
            continue
        context = representation.ContextOfItems()
        if not hasattr(context, "NbUnits"):
            return None
        units = [context.UnitsValue(j) for j in range(1, context.NbUnits() + 1)]
        declared_lengths = [unit for unit in units if isinstance(unit, length_types)]
        if len(declared_lengths) != 1:
            return None
        unit_context = STEPConstruct_UnitContext()
        if unit_context.ComputeFactors(declared_lengths[0], StepData_Factors()) or not unit_context.LengthDone():
            return None
        length_factors.append(unit_context.LengthFactor())
    if not length_factors:
        return None
    return "mm" if all(factor == 1.0 for factor in length_factors) else "non-mm or mixed"


def _load_step_and_unit(step_path: Path) -> tuple[Any, str | None]:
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

    return reader.OneShape(), _step_length_unit(reader.StepModel())


class _UnsupportedTransfer(Exception):
    """The container loaded successfully but its shape transfer was incomplete."""


def _execute(req: WorkerRequest) -> WorkerBOutput:
    fault = os.environ.get("CAD_WITNESS_TEST_FAULT_B", "")
    if fault == "crash":
        sys.stderr.write("injected worker_b crash\n")
        sys.stderr.flush()
        raise SystemExit(19)
    if fault == "timeout":
        time.sleep(10.0)

    versions = _pkg_versions()
    try:
        with snapshot_step(Path(req.step_path)) as (snapshot, digest):
            return _inspect(snapshot, digest, versions)
    except OSError:
        return WorkerBOutput(
            protocol_version=SUBPROCESS_PROTOCOL_VERSION, status="input_error", error_code="STEP_READ_ERROR",
            reason="Worker B could not read the STEP input",
            runtime_versions=versions,
        )


def _inspect(step_path: Path, digest: str, versions: dict[str, str]) -> WorkerBOutput:
    from brep_witness_bench.ocp_analyzer import inspect_step_file, parse_step_metadata

    provenance = {
        "protocol_version": SUBPROCESS_PROTOCOL_VERSION, "observed_step_sha256": digest, "runtime_versions": versions,
    }
    schema, _ = parse_step_metadata(step_path)
    try:
        shape, unit = _load_step_and_unit(step_path)
    except _UnsupportedTransfer as exc:
        return WorkerBOutput(status="unsupported", step_schema=schema, error_code="STEP_INCOMPLETE_ROOT_TRANSFER",
                             reason=str(exc), **provenance)
    except ValueError as exc:
        return WorkerBOutput(status="input_error", step_schema=schema, error_code="STEP_LOAD_ERROR",
                             reason=str(exc), **provenance)
    except Exception as exc:
        return WorkerBOutput(status="error", step_schema=schema, error_code="WORKER_B_LOAD_EXCEPTION",
                             reason=f"{type(exc).__name__} during Worker B STEP load", **provenance)

    if unit != "mm":
        return WorkerBOutput(
            status="input_error", step_schema=schema, step_length_unit=unit, error_code="STEP_UNSUPPORTED_UNIT",
            reason="STEP requires an explicit millimetre length unit in its shape representation", **provenance,
        )

    try:
        inspection = inspect_step_file(step_path).model_dump(
            mode="json", exclude={"file_path", "elapsed_ms", "step_length_unit", "step_schema"},
        )
    except Exception as exc:
        return WorkerBOutput(
            status="error", step_schema=schema, step_length_unit=unit, error_code="WORKER_B_INSPECTION_EXCEPTION",
            reason=f"{type(exc).__name__} during Worker B inspection", **provenance,
        )

    try:
        if os.environ.get("CAD_WITNESS_TEST_FAULT_B") == "supplement":
            raise RuntimeError("injected supplement fault")
        supplement = _run_ocp_supplement(shape, step_digest=digest)
    except Exception as exc:
        return WorkerBOutput(
            status="error", step_schema=schema, step_length_unit=unit, error_code="WORKER_B_SUPPLEMENT_EXCEPTION",
            reason=f"{type(exc).__name__} during Worker B supplement", **provenance,
        )

    unsupported = inspection.get("solid_count") == 0
    return WorkerBOutput(
        status="unsupported" if unsupported else "ok", step_schema=schema, step_length_unit=unit,
        error_code="STEP_ZERO_SOLIDS" if unsupported else None,
        reason="STEP shape has zero B-Rep solids" if unsupported else None,
        inspection=inspection, supplement=supplement, **provenance,
    )


def main() -> int:
    return serve_worker(_execute, batch=sys.argv[1:] == ["--batch-worker"])


if __name__ == "__main__":
    raise SystemExit(main())
