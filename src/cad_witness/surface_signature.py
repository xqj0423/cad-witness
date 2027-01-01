"""Closed-world observation layer: canonical surface signatures and deterministic face grouping.

Stage 1 scope (observation only): every face of a STEP shape is reduced to a
canonical analytic signature (plane / cylinder / cone; sphere and torus keep
canonical parameters under ``other``; every remaining subtype is kept as
``other`` with its subtype name), faces sharing a signature are merged across
facets and seams, tiny slivers are flagged, and the full manifest is
serialised to byte-stable JSON. No checks, verdicts, report or schema changes
hang off this module yet.

Pure Python + pydantic: safe to import from the main process. The OCP face
extraction lives in :mod:`cad_witness.workers.face_scan` and must run in an
isolated worker subprocess.

Tolerances (deliberately separate from any future spec-matching tolerance):

- ``MERGE_TOL_MM`` / ``MERGE_TOL_DEG`` (1e-6): two faces merge only when every
  canonical parameter agrees within this band. 1e-6 mm is 10x the OCCT/STEP
  transfer precision (``Precision::Confusion`` = 1e-7 mm) and the same order
  as the existing same-source grouping constants in ``workers.worker_b``
  (``PLANE_GROUP_MM`` / ``CYLINDER_GROUP_MM`` = 1e-7), loose enough to absorb
  reader-side reparameterisation of split faces, while staying 50x below the
  1e-3 mm dual-source conflict threshold and five orders below the 0.05 mm
  spec tolerance. Analytic surface parameters survive the STEP text round
  trip at full double precision (measured: offsets written as 5e-6 and
  1.000005 read back exactly), so the band carries several orders of margin
  over observed round-trip noise.
- ``AMBIGUOUS_TOL_MM`` / ``AMBIGUOUS_TOL_DEG`` (1e-5): faces whose parameters
  fall between the merge band and this ceiling are NOT merged and carry an
  ``ambiguous`` flag on both sides; the ceiling matches
  ``SAME_SOURCE_CAP_ALIGNMENT_TOL_MM``. Beyond the ceiling faces are
  unambiguously distinct.
- ``TINY_FACE_AREA_MM2`` (1e-3): observability-only sliver marker, three
  orders below the smallest area a 0.05 mm spec tolerance could meaningfully
  judge and far above STEP numerical noise; the actual threshold policy is
  deferred to the next stage, this stage only guarantees visibility.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Sequence

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _array_as_tuple(value: Any) -> Any:
    return tuple(value) if isinstance(value, list) else value


# Local Vec3 to keep this module importable without observations.py
# (observations.py re-exports its own Vec3 for the rest of the protocol).
Vec3 = Annotated[tuple[float, float, float], BeforeValidator(_array_as_tuple)]

MERGE_TOL_MM: float = 1e-6
MERGE_TOL_DEG: float = 1e-6
AMBIGUOUS_TOL_MM: float = 1e-5
AMBIGUOUS_TOL_DEG: float = 1e-5
TINY_FACE_AREA_MM2: float = 1e-3

# Direction components below this are treated as zero when picking the
# canonical sign, so that STEP noise cannot flip the canonicalisation.
DIRECTION_ZERO_EPS: float = 1e-9

# Non-analytic `other` subtypes that still carry canonical parameters and can
# therefore be merged across split facets.
PARAMETRIC_OTHER_SUBTYPES = frozenset({"sphere", "torus"})

TOLERANCES = {
    "merge_mm": MERGE_TOL_MM,
    "merge_deg": MERGE_TOL_DEG,
    "ambiguous_mm": AMBIGUOUS_TOL_MM,
    "ambiguous_deg": AMBIGUOUS_TOL_DEG,
    "tiny_face_area_mm2": TINY_FACE_AREA_MM2,
}


SurfaceKind = Literal["plane", "cylinder", "cone", "other"]


class SurfaceSignature(BaseModel):
    """Canonical, orientation-independent parameters of one face's surface.

    Field meaning per subtype: ``normal``/``offset_mm`` describe the plane
    ``normal . x = offset_mm``; ``axis``/``axis_point_mm`` hold the cylinder
    axis with the point on it closest to the origin, the cone apex, the sphere
    centre, or the torus centre; ``radius_mm`` is the cylinder or sphere
    radius; ``semi_angle_deg`` is the absolute cone half-angle; ``major_radius_mm``
    /``minor_radius_mm`` are the torus radii. Faces of freeform subtypes
    (bspline, bezier, ...) carry no parameters and are never merged.
    """

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    kind: SurfaceKind
    subtype: str
    normal: Vec3 | None = None
    offset_mm: float | None = None
    axis: Vec3 | None = None
    axis_point_mm: Vec3 | None = None
    radius_mm: float | None = Field(default=None, gt=0)
    semi_angle_deg: float | None = Field(default=None, gt=0, lt=90)
    major_radius_mm: float | None = Field(default=None, gt=0)
    minor_radius_mm: float | None = Field(default=None, gt=0)


class FaceObservation(BaseModel):
    """Complete per-face record; nothing is dropped from the manifest."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    index: int = Field(ge=0)
    signature: SurfaceSignature
    area_mm2: float = Field(ge=0)
    centroid_mm: Vec3
    bbox_min_mm: Vec3
    bbox_max_mm: Vec3
    tiny: bool
    ambiguous: bool = False
    group_index: int | None = None


class SurfaceGroup(BaseModel):
    """Faces sharing one canonical signature, merged across facets and seams."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    group_index: int = Field(ge=0)
    signature: SurfaceSignature
    face_indices: list[int]
    face_count: int
    total_area_mm2: float
    area_weighted_centroid_mm: Vec3
    bbox_min_mm: Vec3
    bbox_max_mm: Vec3
    has_tiny_faces: bool
    ambiguous: bool
    mergeable: bool


class SurfaceManifest(BaseModel):
    """Deterministic, JSON-serialisable closed-world surface observation."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    observed_step_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    face_count: int = Field(ge=0)
    group_count: int = Field(ge=0)
    total_area_mm2: float
    tiny_face_count: int = Field(ge=0)
    tiny_face_total_area_mm2: float
    ambiguous_face_count: int = Field(ge=0)
    tolerances: dict[str, float]
    groups: list[SurfaceGroup]
    faces: list[FaceObservation]


def _clean(value: float) -> float:
    """Normalise negative zero so identical geometry always serialises alike."""
    return value + 0.0


def _clean_vec(vec: Vec3) -> Vec3:
    return tuple(_clean(component) for component in vec)


def canonical_direction(direction: Vec3) -> Vec3:
    """Unit direction with a deterministic sign: the first significant component is positive."""
    if not all(math.isfinite(component) for component in direction):
        raise ValueError("surface direction must be finite")
    length = math.sqrt(math.fsum(component * component for component in direction))
    if length == 0:
        raise ValueError("surface direction must be nonzero")
    unit = tuple(component / length for component in direction)
    for component in unit:
        if abs(component) > DIRECTION_ZERO_EPS:
            return _clean_vec(unit if component > 0 else tuple(-part for part in unit))
    raise ValueError("degenerate direction with only noise components")


def canonical_plane(normal: Vec3, point: Vec3) -> SurfaceSignature:
    """Canonical plane signature from any normal orientation and any point on the plane."""
    unit = canonical_direction(normal)
    offset = math.fsum(n * p for n, p in zip(unit, point)) + 0.0
    return SurfaceSignature(kind="plane", subtype="plane", normal=unit, offset_mm=offset)


def canonical_cylinder(direction: Vec3, location: Vec3, radius: float) -> SurfaceSignature:
    """Canonical cylinder: axis sign fixed, axis point reduced to the closest point to the origin."""
    unit = canonical_direction(direction)
    along = math.fsum(coord * axis for coord, axis in zip(location, unit))
    closest = _clean_vec(tuple(coord - along * axis for coord, axis in zip(location, unit)))
    return SurfaceSignature(
        kind="cylinder", subtype="cylinder", axis=unit, axis_point_mm=closest, radius_mm=_clean(radius),
    )


def canonical_cone(direction: Vec3, apex: Vec3, semi_angle_deg: float) -> SurfaceSignature:
    """Canonical cone: axis sign fixed, apex is a true point and needs no reduction."""
    return SurfaceSignature(
        kind="cone", subtype="cone", axis=canonical_direction(direction), axis_point_mm=_clean_vec(apex),
        semi_angle_deg=_clean(abs(semi_angle_deg)),
    )


def canonical_sphere(center: Vec3, radius: float) -> SurfaceSignature:
    return SurfaceSignature(
        kind="other", subtype="sphere", axis_point_mm=_clean_vec(center), radius_mm=_clean(radius),
    )


def canonical_torus(direction: Vec3, center: Vec3, major_radius: float, minor_radius: float) -> SurfaceSignature:
    return SurfaceSignature(
        kind="other", subtype="torus", axis=canonical_direction(direction), axis_point_mm=_clean_vec(center),
        major_radius_mm=_clean(major_radius), minor_radius_mm=_clean(minor_radius),
    )


def is_parametric(signature: SurfaceSignature) -> bool:
    """Freeform faces have no canonical parameters and are never merged."""
    if signature.kind != "other":
        return True
    return signature.subtype in PARAMETRIC_OTHER_SUBTYPES


def signature_deviation(a: SurfaceSignature, b: SurfaceSignature) -> tuple[float, float] | None:
    """Max (linear mm, angular deg) deviation, or None when the signatures are incomparable."""
    if a.kind != b.kind or a.subtype != b.subtype or not is_parametric(a):
        return None
    linear = 0.0
    for left, right in (
        (a.normal, b.normal), (a.axis, b.axis), (a.axis_point_mm, b.axis_point_mm),
        (a.offset_mm, b.offset_mm), (a.radius_mm, b.radius_mm),
        (a.major_radius_mm, b.major_radius_mm), (a.minor_radius_mm, b.minor_radius_mm),
    ):
        if (left is None) != (right is None):
            return None
        if left is None:
            continue
        if isinstance(left, tuple):
            linear = max(linear, max(abs(first - second) for first, second in zip(left, right)))
        else:
            linear = max(linear, abs(left - right))
    angular = 0.0
    if (a.semi_angle_deg is None) != (b.semi_angle_deg is None):
        return None
    if a.semi_angle_deg is not None:
        angular = abs(a.semi_angle_deg - b.semi_angle_deg)
    return linear, angular


def _optional(value):
    return (0,) if value is None else (1, value)


def _signature_sort_key(signature: SurfaceSignature) -> tuple:
    return (
        signature.kind, signature.subtype,
        _optional(signature.normal), _optional(signature.offset_mm),
        _optional(signature.axis), _optional(signature.axis_point_mm),
        _optional(signature.radius_mm), _optional(signature.semi_angle_deg),
        _optional(signature.major_radius_mm), _optional(signature.minor_radius_mm),
    )


def _face_sort_key(face: FaceObservation) -> tuple:
    return (
        _signature_sort_key(face.signature), face.area_mm2, face.centroid_mm,
        face.bbox_min_mm, face.bbox_max_mm, face.index,
    )


@dataclass
class _Cluster:
    signature: SurfaceSignature
    members: list[FaceObservation] = field(default_factory=list)
    ambiguous: bool = False
    mergeable: bool = True


def build_manifest(faces: Sequence[FaceObservation], *, observed_step_sha256: str) -> SurfaceManifest:
    """Group faces deterministically: canonical sort order, greedy first-match clustering.

    A face joins the first cluster whose representative agrees within the merge
    band. When no cluster merges but one lies in the ambiguous band, the face
    forms its own group and both sides are flagged ``ambiguous`` — faces in the
    ambiguous interval are never merged.
    """
    ordered = sorted(faces, key=_face_sort_key)
    clusters: list[_Cluster] = []
    for face in ordered:
        target = None
        near_miss: list[_Cluster] = []
        for cluster in clusters:
            deviation = signature_deviation(cluster.signature, face.signature)
            if deviation is None:
                continue
            linear, angular = deviation
            if linear <= MERGE_TOL_MM and angular <= MERGE_TOL_DEG:
                target = cluster
                break
            if linear <= AMBIGUOUS_TOL_MM and angular <= AMBIGUOUS_TOL_DEG:
                near_miss.append(cluster)
        if target is not None:
            target.members.append(face)
            continue
        if near_miss:
            face = face.model_copy(update={"ambiguous": True})
            for cluster in near_miss:
                cluster.ambiguous = True
        clusters.append(_Cluster(
            signature=face.signature, members=[face], ambiguous=bool(near_miss),
            mergeable=is_parametric(face.signature),
        ))

    aggregates = []
    for cluster in clusters:
        members = cluster.members
        indices = sorted(member.index for member in members)
        total = math.fsum(member.area_mm2 for member in members)
        centroid = tuple(
            math.fsum(member.area_mm2 * member.centroid_mm[axis] for member in members) / total for axis in range(3)
        )
        bbox_min = tuple(min(member.bbox_min_mm[axis] for member in members) for axis in range(3))
        bbox_max = tuple(max(member.bbox_max_mm[axis] for member in members) for axis in range(3))
        aggregates.append((cluster, indices, total, centroid, bbox_min, bbox_max))
    aggregates.sort(key=lambda item: (_signature_sort_key(item[0].signature), min(item[1])))

    groups: list[SurfaceGroup] = []
    group_of_face: dict[int, int] = {}
    for group_index, (cluster, indices, total, centroid, bbox_min, bbox_max) in enumerate(aggregates):
        groups.append(SurfaceGroup(
            group_index=group_index, signature=cluster.signature, face_indices=indices,
            face_count=len(indices), total_area_mm2=total, area_weighted_centroid_mm=_clean_vec(centroid),
            bbox_min_mm=_clean_vec(bbox_min), bbox_max_mm=_clean_vec(bbox_max),
            has_tiny_faces=any(member.tiny for member in cluster.members),
            ambiguous=cluster.ambiguous, mergeable=cluster.mergeable,
        ))
        for index in indices:
            group_of_face[index] = group_index

    all_faces = sorted(
        (member for cluster in clusters for member in cluster.members), key=lambda face: face.index,
    )
    observed = [face.model_copy(update={"group_index": group_of_face[face.index]}) for face in all_faces]
    tiny = [face for face in observed if face.tiny]
    return SurfaceManifest(
        observed_step_sha256=observed_step_sha256,
        face_count=len(observed),
        group_count=len(groups),
        total_area_mm2=math.fsum(face.area_mm2 for face in observed),
        tiny_face_count=len(tiny),
        tiny_face_total_area_mm2=math.fsum(face.area_mm2 for face in tiny),
        ambiguous_face_count=sum(1 for face in observed if face.ambiguous),
        tolerances=dict(TOLERANCES),
        groups=groups,
        faces=observed,
    )


def serialize_manifest_json(manifest: SurfaceManifest) -> str:
    """Byte-stable JSON: sorted keys, ASCII, no NaN, shortest float repr."""
    return json.dumps(manifest.model_dump(mode="json"), sort_keys=True, ensure_ascii=True, allow_nan=False)
