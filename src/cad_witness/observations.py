"""Typed, dependency-free evidence shared by reports and the worker wire protocol."""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from .constants import (
    DUAL_SOURCE_CONFLICT_THRESHOLD_MM,
    FLOAT_GUARD_MM,
    FULL_CYLINDER_MAX_GAP_DEG,
    SAME_SOURCE_CAP_ALIGNMENT_TOL_MM,
    is_measured_z_axis,
)
from .surface_signature import SurfaceManifest as SurfaceManifest


def outer_cylinder_matches_external_caps(
    z_min: float, z_max: float, bottom_cap_z: float | None, top_cap_z: float | None,
) -> bool:
    return (
        bottom_cap_z is not None and top_cap_z is not None
        and abs(z_min - bottom_cap_z) <= SAME_SOURCE_CAP_ALIGNMENT_TOL_MM
        and abs(z_max - top_cap_z) <= SAME_SOURCE_CAP_ALIGNMENT_TOL_MM
    )


def external_cap_span(bottom_cap_z: float | None, top_cap_z: float | None) -> float | None:
    return top_cap_z - bottom_cap_z if bottom_cap_z is not None and top_cap_z is not None else None


def raw_hole_is_full_360(angular_coverage_deg: float) -> bool:
    return angular_coverage_deg >= 360.0 - FULL_CYLINDER_MAX_GAP_DEG


def raw_hole_continuous_axial_wall(is_full_360: bool, angular_coverage_deg: float) -> bool:
    # The input is the minimum angular coverage across the entire axial span.
    return is_full_360 and raw_hole_is_full_360(angular_coverage_deg)


def all_shells_are_closed(
    solid_count: int, solid_shells_closed: bool, free_shell_count: int, free_face_count: int,
) -> bool:
    return solid_count > 0 and solid_shells_closed and free_shell_count == free_face_count == 0


def shell_counts_and_closure_consistent(
    solid_count: int, inspection_shell_count: int, solid_shell_count: int, free_shell_count: int,
    free_face_count: int, solid_shells_closed: bool, all_shells_closed: bool,
) -> bool:
    return (
        inspection_shell_count == solid_shell_count + free_shell_count
        and (solid_count != 0 or solid_shell_count == 0)
        and (not solid_shells_closed or 0 < solid_count <= solid_shell_count)
        and all_shells_closed == all_shells_are_closed(
            solid_count, solid_shells_closed, free_shell_count, free_face_count,
        )
    )


def lateral_area_complete(actual: float, expected: float) -> bool:
    """Check completeness with the same area guard used by cylindrical observations."""
    return abs(actual - expected) <= max(1e-3, 1e-4 * expected)


def outer_cylinder_is_full_360(coverage: float, has_cutout: bool, area: float, expected_area: float) -> bool:
    return raw_hole_is_full_360(coverage) and not has_cutout and lateral_area_complete(area, expected_area)


def outer_cylinder_continuous_cap_to_cap(is_full_360: bool, caps_match: bool, cap_span_coverage: float) -> bool:
    return is_full_360 and caps_match and raw_hole_is_full_360(cap_span_coverage)


def _array_as_tuple(value: Any) -> Any:
    return tuple(value) if isinstance(value, list) else value


Vec2 = Annotated[tuple[float, float], BeforeValidator(_array_as_tuple)]
Vec3 = Annotated[tuple[float, float, float], BeforeValidator(_array_as_tuple)]
Count = Annotated[StrictInt, Field(ge=0)]


class UpstreamObservation(BaseModel):
    """Validate the measured fields while retaining upstream extension data on the wire."""

    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)


class WorkerAHoleStage(UpstreamObservation):
    x: float
    y: float
    axis_drift_mm: float
    diameter: float
    depth: float
    z_min: float
    z_max: float
    faces: list[Count]


class WorkerAHoleTrace(UpstreamObservation):
    entry_face: Count
    entry_region: list[Count]
    end_regions: list[list[Count]]
    end_faces: list[Count]
    end_z: float
    termination: str
    checks: list[str]


RECESSED_KINDS = ("counterbore", "countersink")


class WorkerAHole(UpstreamObservation):
    type: str
    x: float
    y: float
    z: float | None = None
    axis: Vec3
    opening: Literal["+Z", "-Z"] | None = None
    through: bool | None = None
    diameter: float
    depth: float
    max_axis_drift_mm: float | None = None
    stages: list[WorkerAHoleStage] | None = None
    evidence: WorkerAHoleTrace | None = None
    angle_deg: float | None = None
    patch_angles_deg: list[float] | None = None
    outer_diameter_mm: float | None = None
    cone_depth_mm: float | None = None
    pilot_diameter_mm: float | None = None

    @property
    def bore_diameter_mm(self) -> float:
        if self.type in RECESSED_KINDS:
            if not self.through or not self.stages or len(self.stages) != 2:
                raise ValueError("Expected two stages with a through pilot")
            return self.stages[1].diameter
        return self.diameter


class WorkerAOutlineProfile(UpstreamObservation):
    type: str
    vertices: list[Vec2] | None = None
    center: Vec2 | None = None
    radius: float | None = None


class WorkerAOutline(UpstreamObservation):
    planes_z: Vec2 | None = None
    profiles: list[WorkerAOutlineProfile] | None = None
    regions: list[list[Count]] | None = None


def rectangular_cap_profiles(outline: WorkerAOutline) -> bool:
    """Certify an axis-aligned four-sided cap, not just its bounding box."""
    profiles = outline.profiles or []
    if outline.planes_z is None or len(profiles) != 2:
        return False
    boxes = []
    tol = SAME_SOURCE_CAP_ALIGNMENT_TOL_MM
    for profile in profiles:
        points = profile.vertices or []
        if profile.type != "polygon" or len(points) != 4:
            return False
        xs, ys = zip(*points, strict=True)
        lo_x, hi_x, lo_y, hi_y = min(xs), max(xs), min(ys), max(ys)
        if hi_x - lo_x <= tol or hi_y - lo_y <= tol:
            return False
        corners = set()
        for x, y in points:
            side_x = 0 if abs(x - lo_x) <= tol else 1 if abs(x - hi_x) <= tol else None
            side_y = 0 if abs(y - lo_y) <= tol else 1 if abs(y - hi_y) <= tol else None
            if side_x is None or side_y is None:
                return False
            corners.add((side_x, side_y))
        if len(corners) != 4 or any(
            (abs(x - nx) <= tol) == (abs(y - ny) <= tol)
            for (x, y), (nx, ny) in zip(points, points[1:] + points[:1], strict=True)
        ):
            return False
        boxes.append((lo_x, lo_y, hi_x, hi_y))
    return all(abs(a - b) <= tol for a, b in zip(*boxes, strict=True))


class WorkerAObservation(UpstreamObservation):
    solids: Count
    valid: bool
    volume_mm3: float | None = None
    holes: list[WorkerAHole]
    outline: WorkerAOutline

    @property
    def counts(self) -> tuple[int, int]:
        return len(self.holes), self.solids


class WorkerBBoundingBox(UpstreamObservation):
    min_mm: Vec3
    max_mm: Vec3
    size_mm: Vec3


class WorkerBRoundFeature(UpstreamObservation):
    center_mm: Vec3
    axis: Vec3
    diameter_mm: float
    radius_mm: float
    angular_coverage_deg: float = 360.0
    face_count: Count = 1


class WorkerBInspectionHole(WorkerBRoundFeature):
    depth_mm: float
    axial_min_mm: float | None = None
    axial_max_mm: float | None = None
    hole_kind: str = "unknown"
    is_stepped_member: bool = False


class WorkerBInspectionBoss(WorkerBRoundFeature):
    length_mm: float


class WorkerBFillet(UpstreamObservation):
    radius_mm: float
    concavity: str
    angular_coverage_deg: float
    axis: Vec3
    length_mm: float


class WorkerBCone(UpstreamObservation):
    apex_mm: Vec3
    axis: Vec3
    semi_angle_deg: float
    min_radius_mm: float
    max_radius_mm: float
    height_mm: float
    concavity: str


class WorkerBSphere(UpstreamObservation):
    center_mm: Vec3
    radius_mm: float
    concavity: str


class WorkerBChamfer(UpstreamObservation):
    normal: Vec3
    area_mm2: float
    angle_to_principal_deg: float
    centroid_mm: Vec3
    bbox_size_mm: Vec3


class WorkerBInspection(UpstreamObservation):
    solid_count: Count
    shell_count: Count
    face_count: Count
    edge_count: Count
    vertex_count: Count
    topology_valid: bool
    is_closed: bool | None = None
    volume_mm3: float
    surface_area_mm2: float | None = None
    centroid_mm: Vec3 | None = None
    surface_type_counts: dict[str, Count] | None = None
    bbox_mm: WorkerBBoundingBox
    holes: list[WorkerBInspectionHole]
    bosses: list[WorkerBInspectionBoss] | None = None
    fillet_arcs: list[WorkerBFillet] | None = None
    cones: list[WorkerBCone] | None = None
    spheres: list[WorkerBSphere] | None = None
    chamfer_candidates: list[WorkerBChamfer] | None = None
    limitations: list[str] | None = None


class CapPlaneInfo(BaseModel):
    """Z-normal planar face group discovered by Worker B read-only OCP inspection."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    z_mm: float
    normal_z_sign: Literal[-1, 1]
    area_mm2: float
    face_count: Count
    is_external_cap: bool


    @field_validator("normal_z_sign", mode="before")
    @classmethod
    def _strict_normal_sign(cls, value: Any) -> int:
        if type(value) is not int:
            raise ValueError("Cap plane normal sign must be an integer")
        return value


class OuterCylinderInfo(BaseModel):
    """Raw observation of a group of coaxial, equal-radius convex faces."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    diameter_mm: float
    radius_mm: float
    center_xy_mm: Vec2
    axis: Vec3
    z_min_mm: float
    z_max_mm: float
    angular_coverage_deg: float
    is_full_360: bool
    matches_external_caps: bool
    continuous_cap_to_cap: bool
    has_inner_cutout: bool
    lateral_area_mm2: float
    expected_full_lateral_area_mm2: float
    face_count: Count


    @model_validator(mode="after")
    def _validate_closure_flags(self) -> OuterCylinderInfo:
        if self.is_full_360 and not outer_cylinder_is_full_360(
            self.angular_coverage_deg, self.has_inner_cutout,
            self.lateral_area_mm2, self.expected_full_lateral_area_mm2,
        ):
            raise ValueError("is_full_360 contradicts raw coverage, inner cutout or lateral area")
        if self.continuous_cap_to_cap and not outer_cylinder_continuous_cap_to_cap(
            self.is_full_360, self.matches_external_caps, self.angular_coverage_deg,
        ):
            raise ValueError("continuous_cap_to_cap contradicts raw closure or external cap alignment")
        return self


class RawHoleObservation(BaseModel):
    """Unrounded measurements of a concave cylindrical OCP face group."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    center_xy_mm: Vec2
    axis: Vec3
    radius_mm: float
    diameter_mm: float
    z_min_mm: float
    z_max_mm: float
    depth_mm: float
    angular_coverage_deg: float
    is_full_360: bool
    continuous_axial_wall: bool
    face_count: Count
    kind: Literal["through", "blind", "counterbore", "countersink", "unclassified"]
    outer_diameter_mm: float | None = Field(default=None, gt=0)
    recess_depth_mm: float | None = Field(default=None, gt=0)
    recess_face_count: Count = 0
    semi_angle_deg: float | None = Field(default=None, gt=0, lt=90)
    opening: Literal["+Z", "-Z"] | None

    @model_serializer(mode="wrap")
    def _omit_non_recess_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if self.kind not in RECESSED_KINDS and (
            data.get("outer_diameter_mm") is None
            and data.get("recess_depth_mm") is None
            and data.get("recess_face_count", 0) == 0
            and data.get("semi_angle_deg") is None
        ):
            for key in ("outer_diameter_mm", "recess_depth_mm", "recess_face_count", "semi_angle_deg"):
                data.pop(key, None)
        return data

    @model_validator(mode="after")
    def _validate_wall_measurements(self) -> RawHoleObservation:
        if self.kind in RECESSED_KINDS:
            if (not self.opening or not self.recess_face_count or not self.recess_depth_mm or self.depth_mm <= 0
                    or not self.outer_diameter_mm
                    or self.outer_diameter_mm <= self.diameter_mm or not self.continuous_axial_wall):
                raise ValueError("Incomplete through pilot or recess measurements")
            if self.kind == "countersink":
                if self.semi_angle_deg is None:
                    raise ValueError("Missing cone half-angle")
                change = self.recess_depth_mm * math.tan(math.radians(self.semi_angle_deg))
                if abs(change - (self.outer_diameter_mm - self.diameter_mm) / 2) > SAME_SOURCE_CAP_ALIGNMENT_TOL_MM:
                    raise ValueError("Cone half-angle contradicts its radii and depth")
            elif self.semi_angle_deg is not None:
                raise ValueError("A counterbore cannot carry a cone angle")
        elif self.recess_face_count or any(
            v is not None for v in (self.outer_diameter_mm, self.recess_depth_mm, self.semi_angle_deg)
        ):
            raise ValueError("Unexpected recess measurements")
        if self.is_full_360 and not raw_hole_is_full_360(self.angular_coverage_deg):
            raise ValueError("Raw hole is_full_360 contradicts angular coverage")
        if self.continuous_axial_wall and not raw_hole_continuous_axial_wall(
            self.is_full_360, self.angular_coverage_deg,
        ):
            raise ValueError("Raw hole continuous_axial_wall requires full angular coverage")
        if abs(self.diameter_mm - 2 * self.radius_mm) > FLOAT_GUARD_MM:
            raise ValueError("Raw hole diameter_mm contradicts twice its radius_mm")
        if abs(self.depth_mm - (self.z_max_mm - self.z_min_mm)) > FLOAT_GUARD_MM:
            raise ValueError("Raw hole depth_mm contradicts its axial span")
        return self


def recess_agrees(a: WorkerAHole, b: RawHoleObservation) -> bool:
    """Worker A lists the wide stage first. Worker B records the pilot plus the recess."""
    if (a.type != b.kind or b.kind not in RECESSED_KINDS or not a.through or a.opening != b.opening
            or not a.stages or len(a.stages) != 2):
        return False
    large, pilot = a.stages
    tol = DUAL_SOURCE_CONFLICT_THRESHOLD_MM
    if (large.diameter <= pilot.diameter or a.diameter != large.diameter
            or abs(large.diameter - b.outer_diameter_mm) > tol
            or abs(large.depth - b.recess_depth_mm) > tol
            or abs(pilot.diameter - b.diameter_mm) > tol or abs(pilot.depth - b.depth_mm) > tol
            or abs(pilot.z_min - b.z_min_mm) > tol or abs(pilot.z_max - b.z_max_mm) > tol
            or any(math.dist((stage.x, stage.y), b.center_xy_mm) > tol for stage in a.stages)):
        return False
    if b.kind == "countersink":
        return (a.angle_deg is not None and abs(a.angle_deg - 2 * b.semi_angle_deg) <= 1e-7
                and a.pilot_diameter_mm == pilot.diameter and a.outer_diameter_mm == large.diameter
                and a.cone_depth_mm == large.depth)
    return True


class WorkerBSupplement(BaseModel):
    """Read-only OCP supplementary observations executed inside Worker B ONLY.

    1. Free/non-solid shells and orphan faces (bypasses brep-witness-bench 0.3.0
       is_closed omission of non-solid shells/faces).
    2. External Z-normal cap planes excluding interior blind-hole floors.
    """

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    solid_shell_count: Count
    free_shell_count: Count
    free_face_count: Count
    solid_shells_closed: bool
    free_shells_closed: bool
    all_shells_closed: bool
    unique_edge_count: Count
    outer_cylinders: list[OuterCylinderInfo] = Field(default_factory=list)
    non_z_cylindrical_face_count: Count
    raw_holes: list[RawHoleObservation]
    exact_bbox_min_mm: Vec3 | None = None
    exact_bbox_max_mm: Vec3 | None = None
    external_bottom_cap_z_mm: float | None = None
    external_top_cap_z_mm: float | None = None
    external_cap_thickness_mm: float | None = None
    external_cap_planes: list[CapPlaneInfo] = Field(default_factory=list)
    interior_z_planes: list[CapPlaneInfo] = Field(default_factory=list)
    surface_manifest: SurfaceManifest | None = None


    @model_validator(mode="after")
    def _validate_derived_observations(self) -> WorkerBSupplement:
        closed = all_shells_are_closed(
            self.solid_shell_count, self.solid_shells_closed, self.free_shell_count, self.free_face_count,
        )
        if self.all_shells_closed != closed:
            raise ValueError("all_shells_closed contradicts solid shell closure or free topology counts")
        bottom, top = self.external_bottom_cap_z_mm, self.external_top_cap_z_mm
        for hole in self.raw_holes:
            if hole.kind in RECESSED_KINDS:
                low, high = hole.z_min_mm, hole.z_max_mm
                if hole.opening == "+Z":
                    high += hole.recess_depth_mm
                else:
                    low -= hole.recess_depth_mm
                if not outer_cylinder_matches_external_caps(low, high, bottom, top):
                    raise ValueError("Recess and pilot must span both external caps")
        for cylinder in self.outer_cylinders:
            if cylinder.matches_external_caps != outer_cylinder_matches_external_caps(
                cylinder.z_min_mm, cylinder.z_max_mm, bottom, top,
            ):
                raise ValueError("Cylinder matches_external_caps contradicts its Z extent and the external caps")
        span = external_cap_span(bottom, top)
        thickness = self.external_cap_thickness_mm
        if (span is None) != (thickness is None) or (
            span is not None and thickness is not None and abs(thickness - span) > FLOAT_GUARD_MM
        ):
            raise ValueError("external_cap_thickness_mm contradicts the external cap span")
        return self


class WorkerBObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    inspection: WorkerBInspection
    supplement: WorkerBSupplement

    @model_validator(mode="after")
    def _validate_shell_counts_and_closure(self) -> WorkerBObservation:
        inspection, supplement = self.inspection, self.supplement
        if not shell_counts_and_closure_consistent(
            inspection.solid_count, inspection.shell_count, supplement.solid_shell_count, supplement.free_shell_count,
            supplement.free_face_count, supplement.solid_shells_closed, supplement.all_shells_closed,
        ):
            raise ValueError("Shell counts and closure contradict the solid count, including zero solids")
        return self

    @property
    def counts(self) -> tuple[int, int]:
        return len(self.supplement.raw_holes), self.inspection.solid_count

    @property
    def has_unsupported_surfaces(self) -> bool:
        counts = self.inspection.surface_type_counts or {}
        cone_faces = sum(h.recess_face_count for h in self.supplement.raw_holes if h.kind == "countersink")
        return counts.get("cone", 0) != cone_faces or any(
            counts.get(kind, 0) for kind in ("sphere", "torus", "bspline", "other")
        )

    @property
    def has_unresolved_fillet_arcs(self) -> bool:
        """An upstream partial periodic face can be a patch of a complete, coaxial wall."""
        arcs = self.inspection.fillet_arcs
        if not arcs:
            return False
        supplement = self.supplement
        supported_walls = [
            (hole.face_count, hole.radius_mm, hole.z_max_mm - hole.z_min_mm, "concave_internal")
            for hole in supplement.raw_holes
            if hole.is_full_360 and hole.continuous_axial_wall
        ] + [
            (hole.recess_face_count, hole.outer_diameter_mm / 2, hole.recess_depth_mm, "concave_internal")
            for hole in supplement.raw_holes if hole.kind == "counterbore"
        ] + [
            (wall.face_count, wall.radius_mm, wall.z_max_mm - wall.z_min_mm, "convex_external")
            for wall in supplement.outer_cylinders if wall.is_full_360 and wall.continuous_cap_to_cap
        ]
        if sum(wall[0] for wall in supported_walls) != (self.inspection.surface_type_counts or {}).get("cylinder"):
            return True
        threshold = DUAL_SOURCE_CONFLICT_THRESHOLD_MM
        return any(
            not is_measured_z_axis(arc.axis) or not any(
                count > 1 and arc.concavity == side
                and abs(radius - arc.radius_mm) <= threshold and abs(length - arc.length_mm) <= threshold
                for count, radius, length, side in supported_walls
            )
            for arc in arcs
        )

    def isolated_exterior_arcs(self, a: WorkerAObservation) -> bool:
        """Narrow evidence for local bores only; never certifies a rounded outline.

        Admit only a simple extrusion with four distinct convex quarter walls and
        fully accounted vertical through holes. Unknown/mixed partial surfaces,
        recesses, and cutouts stay on the existing unsupported path.
        """
        i, s = self.inspection, self.supplement
        arcs, walls = i.fillet_arcs or [], s.outer_cylinders
        low, high = s.exact_bbox_min_mm, s.exact_bbox_max_mm
        if a.outline.profiles or low is None or high is None or len(arcs) != 4 or len(walls) != 4:
            return False
        counts = i.surface_type_counts or {}
        if counts.get("plane") != 6 or counts.get("cylinder") != 4 + sum(h.face_count for h in s.raw_holes):
            return False
        if any(h.kind != "through" or not h.is_full_360 or not h.continuous_axial_wall for h in s.raw_holes):
            return False
        tol = SAME_SOURCE_CAP_ALIGNMENT_TOL_MM
        radius = walls[0].radius_mm
        height = high[2] - low[2]
        if not 0 < 2 * radius < min(high[0] - low[0], high[1] - low[1]) or height <= 0:
            return False
        centers = {(x, y) for x in (low[0] + radius, high[0] - radius)
                   for y in (low[1] + radius, high[1] - radius)}
        for wall in walls:
            candidates = {center for center in centers if math.dist(center, wall.center_xy_mm) <= tol}
            if (len(candidates) != 1 or wall.face_count != 1 or wall.has_inner_cutout
                    or not is_measured_z_axis(wall.axis) or not wall.matches_external_caps
                    or abs(wall.z_min_mm - low[2]) > tol or abs(wall.z_max_mm - high[2]) > tol
                    or abs(wall.radius_mm - radius) > tol
                    or abs(wall.angular_coverage_deg - 90) > FULL_CYLINDER_MAX_GAP_DEG
                    or not lateral_area_complete(wall.lateral_area_mm2, math.tau * radius * height / 4)):
                return False
            centers.difference_update(candidates)
        if any(arc.concavity != "convex_external" or not is_measured_z_axis(arc.axis)
               or abs(arc.radius_mm - radius) > tol or abs(arc.length_mm - height) > tol
               or abs(arc.angular_coverage_deg - 90) > FULL_CYLINDER_MAX_GAP_DEG for arc in arcs):
            return False
        # Refuse a bore near/intersecting the exterior, even if a worker labels
        # it a through-hole. This is a conservative separation test, not a
        # tangent/outer-wire certification; rounded dimensions remain unsupported.
        return all(
            low[0] + hole.radius_mm + tol < hole.center_xy_mm[0] < high[0] - hole.radius_mm - tol
            and low[1] + hole.radius_mm + tol < hole.center_xy_mm[1] < high[1] - hole.radius_mm - tol
            and all(math.dist(hole.center_xy_mm, wall.center_xy_mm) > hole.radius_mm + radius + tol
                    for wall in walls)
            for hole in s.raw_holes
        )

    def topology_values(self) -> dict[str, int | bool]:
        inspection, supplement = self.inspection, self.supplement
        return dict(
            solid_count=inspection.solid_count, shell_count=inspection.shell_count,
            free_shell_count=supplement.free_shell_count, free_face_count=supplement.free_face_count,
            face_count=inspection.face_count, edge_count=supplement.unique_edge_count,
            unique_edge_count=supplement.unique_edge_count, edge_occurrence_count=inspection.edge_count,
            vertex_count=inspection.vertex_count, all_shells_closed=supplement.all_shells_closed,
        )

    def validity_values(self) -> dict[str, float | bool]:
        return dict(occt_valid=self.inspection.topology_valid, volume_mm3=self.inspection.volume_mm3,
                    all_shells_closed=self.supplement.all_shells_closed)
