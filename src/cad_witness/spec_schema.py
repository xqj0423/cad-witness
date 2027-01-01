"""Specification Schema v0.1 for CAD Witness.

Fail-closed validation of engineering specifications (JSON required, YAML optional).
Any missing required field, unsupported unit (only 'mm' in v0.1), ambiguous or missing
coordinate system/datum, missing holes list, missing explicit tolerance, or attempt to
loosen float_guard_mm raises SpecValidationError (mapped to CLI exit code 2).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path
from stat import S_ISREG
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .constants import FLOAT_GUARD_MM, SPEC_SCHEMA_VERSION

_RECT_DIMS = ("length_x_mm", "width_y_mm", "bbox_min_mm")
_FLANGE_DIMS = ("outer_diameter_mm", "center_xy_mm", "z_min_mm")
_RECT_TOLS = ("envelope_mm",)
_FLANGE_TOLS = ("outer_diameter_mm", "center_xy_mm")
_MAX_JSON_NESTING = 512
_JSON_STRUCTURE = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]', re.DOTALL)
_DEPTH_ERROR = "Specification exceeds maximum nesting depth"
PART_BRANCHES = {
    "rectangular_plate": (_RECT_DIMS, _FLANGE_DIMS, _RECT_TOLS, _FLANGE_TOLS),
    "circular_flange": (_FLANGE_DIMS, _RECT_DIMS, _FLANGE_TOLS, _RECT_TOLS),
}


class SpecValidationError(ValueError):
    """Raised when a specification file cannot be parsed or fails schema validation."""

    def __init__(self, message: str, field: str | None = None, code: str = "SPEC_INVALID") -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.code = code
        self.spec_sha256: str | None = None


def _require_finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number, not {type(value).__name__}")
    try:
        val = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite")
    return val


def _require_strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, not {type(value).__name__}")
    return value


def _vec3_finite(value: Any, name: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must be a 3-element numeric vector")
    return (
        _require_finite_number(value[0], f"{name}[0]"),
        _require_finite_number(value[1], f"{name}[1]"),
        _require_finite_number(value[2], f"{name}[2]"),
    )


def _vec2_finite(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} must be a 2-element numeric vector")
    return (
        _require_finite_number(value[0], f"{name}[0]"),
        _require_finite_number(value[1], f"{name}[1]"),
    )


class CoordinateSystemSpec(BaseModel):
    """Explicit right-handed Cartesian coordinate system and datum definition.

    v0.1 forbids guessing, auto-centering, auto-rotating, or mirroring models to pass.
    """

    model_config = ConfigDict(extra="forbid")

    handedness: Literal["right_handed"] = Field(
        ...,
        description="Coordinate system handedness. Must be 'right_handed' in v0.1.",
    )
    datum_name: str = Field(
        ...,
        min_length=1,
        description="Explicit human-readable datum reference name (e.g. plate_min_corner_bottom_z).",
    )
    origin_mm: tuple[float, float, float] = Field(
        ...,
        description="Datum origin coordinates [x, y, z] in mm.",
    )
    x_axis: tuple[float, float, float] = Field(
        ...,
        description="Unit +X axis direction; must be canonical [1, 0, 0] in v0.1.",
    )
    y_axis: tuple[float, float, float] = Field(
        ...,
        description="Unit +Y axis direction; must be canonical [0, 1, 0] in v0.1.",
    )
    z_axis: tuple[float, float, float] = Field(
        ...,
        description="Unit +Z axis direction; must be canonical [0, 0, 1] in v0.1.",
    )

    @field_validator("datum_name")
    @classmethod
    def _non_blank_datum(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("datum_name must not be blank")
        return s

    @field_validator("origin_mm", "x_axis", "y_axis", "z_axis", mode="before")
    @classmethod
    def _validate_vec3(cls, v: Any, info: Any) -> tuple[float, float, float]:
        return _vec3_finite(v, info.field_name)

    @model_validator(mode="after")
    def _validate_canonical_basis(self) -> CoordinateSystemSpec:
        if (self.x_axis, self.y_axis, self.z_axis) != ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
            raise ValueError(
                "v0.1 requires canonical right-handed axes "
                "x_axis=[1,0,0], y_axis=[0,1,0], z_axis=[0,0,1]"
            )
        return self


class DimensionTolerancesSpec(BaseModel):
    """Explicit dimensional tolerances in mm (all non-negative)."""

    model_config = ConfigDict(extra="forbid")

    thickness_mm: float = Field(..., description="Symmetric ± tolerance on plate/flange thickness.")
    envelope_mm: float | None = Field(
        default=None,
        description="Symmetric ± tolerance on rectangular plate bbox/length/width (required for rectangular_plate).",
    )
    outer_diameter_mm: float | None = Field(
        default=None,
        description="Symmetric ± tolerance on flange outer diameter (required for circular_flange).",
    )
    center_xy_mm: float | None = Field(
        default=None,
        description="Radial tolerance on flange outer cylinder center XY (required for circular_flange).",
    )

    @field_validator(
        "thickness_mm", "envelope_mm", "outer_diameter_mm", "center_xy_mm", mode="before"
    )
    @classmethod
    def _validate_nonneg_tol(cls, v: Any, info: Any) -> float | None:
        if v is None:
            return None
        val = _require_finite_number(v, info.field_name)
        if val < 0.0:
            raise ValueError(f"{info.field_name} must be >= 0")
        return val


class DimensionsSpec(BaseModel):
    """Outer geometry and thickness expectations (rectangular_plate or circular_flange)."""

    model_config = ConfigDict(extra="forbid")

    thickness_mm: float = Field(..., description="Nominal part thickness along Z in mm (> 0).")

    # Rectangular plate fields
    length_x_mm: float | None = Field(
        default=None,
        description="Nominal X length in mm (required for rectangular_plate).",
    )
    width_y_mm: float | None = Field(
        default=None,
        description="Nominal Y width in mm (required for rectangular_plate).",
    )
    bbox_min_mm: tuple[float, float, float] | None = Field(
        default=None,
        description=(
            "Explicit minimum bounding-box corner [x_min, y_min, z_min] in mm "
            "(required for rectangular_plate)."
        ),
    )

    # Circular flange fields
    outer_diameter_mm: float | None = Field(
        default=None,
        description="Nominal cylindrical outer diameter in mm (required for circular_flange).",
    )
    center_xy_mm: tuple[float, float] | None = Field(
        default=None,
        description="Explicit flange cylinder center [cx, cy] in mm (required for circular_flange).",
    )
    z_min_mm: float | None = Field(
        default=None,
        description="Explicit bottom cap plane Z coordinate in mm (required for circular_flange).",
    )

    tolerances: DimensionTolerancesSpec = Field(
        ...,
        description="Explicit dimensional tolerances in mm.",
    )

    @field_validator(
        "thickness_mm", "length_x_mm", "width_y_mm", "outer_diameter_mm", mode="before"
    )
    @classmethod
    def _validate_positive(cls, v: Any, info: Any) -> float | None:
        if v is None:
            return None
        val = _require_finite_number(v, info.field_name)
        if val <= 0.0:
            raise ValueError(f"{info.field_name} must be > 0")
        return val

    @field_validator("z_min_mm", mode="before")
    @classmethod
    def _validate_z_min(cls, v: Any) -> float | None:
        if v is None:
            return None
        return _require_finite_number(v, "z_min_mm")

    @field_validator("bbox_min_mm", mode="before")
    @classmethod
    def _validate_bbox_min(cls, v: Any) -> tuple[float, float, float] | None:
        if v is None:
            return None
        return _vec3_finite(v, "bbox_min_mm")

    @field_validator("center_xy_mm", mode="before")
    @classmethod
    def _validate_center_xy(cls, v: Any) -> tuple[float, float] | None:
        if v is None:
            return None
        return _vec2_finite(v, "center_xy_mm")


RECESS_FIELDS = {
    "counterbore": ("counterbore_diameter_mm", "counterbore_depth_mm"),
    "countersink": ("countersink_diameter_mm", "countersink_angle_deg"),
}


class HoleTolerancesSpec(BaseModel):
    """Default explicit hole tolerances applied when per-hole overrides are omitted."""

    model_config = ConfigDict(extra="forbid")

    position_mm: float = Field(..., description="Radial XY axis position tolerance in mm (>= 0).")
    diameter_mm: float = Field(..., description="Symmetric ± hole diameter tolerance in mm (>= 0).")
    depth_mm: float | None = Field(
        default=None,
        description=(
            "Symmetric ± blind or counterbore depth tolerance in mm (>= 0; required when "
            "these holes exist without per-hole depth_tolerance_mm)."
        ),
    )

    angle_deg: float | None = Field(default=None, description="Included countersink angle tolerance in degrees.")

    @field_validator("position_mm", "diameter_mm", "depth_mm", "angle_deg", mode="before")
    @classmethod
    def _validate_nonneg(cls, v: Any, info: Any) -> float | None:
        if v is None:
            return None
        val = _require_finite_number(v, info.field_name)
        if val < 0.0:
            raise ValueError(f"{info.field_name} must be >= 0")
        return val


class HoleSpec(BaseModel):
    """Single expected vertical hole, including unreleased recessed through holes."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, description="Unique hole identifier (e.g. 'H1').")
    x_mm: float = Field(..., description="Expected hole axis X coordinate in mm.")
    y_mm: float = Field(..., description="Expected hole axis Y coordinate in mm.")
    axis: Literal["+Z", "-Z"] = Field(..., description="Declared bore axis: +Z or -Z.")
    diameter_mm: float = Field(..., description="Expected hole diameter in mm (> 0).")
    kind: Literal["through", "blind", "counterbore", "countersink"]
    counterbore_diameter_mm: float | None = Field(default=None, gt=0)
    counterbore_depth_mm: float | None = Field(default=None, gt=0)
    countersink_diameter_mm: float | None = Field(default=None, gt=0)
    countersink_angle_deg: float | None = Field(default=None, gt=0, lt=180)
    angle_tolerance_deg: float | None = Field(default=None, ge=0)
    depth_mm: float | None = Field(
        default=None,
        description="Expected blind hole depth in mm (required for kind='blind', forbidden for kind='through').",
    )
    opening: Literal["+Z", "-Z"] | None = Field(
        default=None,
        description="Opening side of a blind hole or the larger end of a recessed hole.",
    )
    position_tolerance_mm: float | None = Field(
        default=None,
        description="Optional per-hole radial position tolerance override in mm (>= 0).",
    )
    diameter_tolerance_mm: float | None = Field(
        default=None,
        description="Optional per-hole diameter tolerance override in mm (>= 0).",
    )
    depth_tolerance_mm: float | None = Field(
        default=None,
        description="Optional per-hole blind or counterbore depth tolerance override in mm (>= 0).",
    )

    @field_validator("id")
    @classmethod
    def _non_blank_id(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("hole id must not be blank")
        return s

    @field_validator("x_mm", "y_mm", mode="before")
    @classmethod
    def _validate_xy(cls, v: Any, info: Any) -> float:
        return _require_finite_number(v, info.field_name)

    @field_validator("diameter_mm", mode="before")
    @classmethod
    def _validate_diameter(cls, v: Any) -> float:
        val = _require_finite_number(v, "diameter_mm")
        if val <= 0.0:
            raise ValueError("diameter_mm must be > 0")
        return val

    @field_validator(
        "counterbore_diameter_mm", "counterbore_depth_mm", "countersink_diameter_mm",
        "countersink_angle_deg", mode="before",
    )
    @classmethod
    def _validate_recess_number(cls, v: Any, info: Any) -> float:
        return _require_finite_number(v, info.field_name)

    @field_validator("depth_mm", mode="before")
    @classmethod
    def _validate_depth(cls, v: Any) -> float | None:
        if v is None:
            return None
        val = _require_finite_number(v, "depth_mm")
        if val <= 0.0:
            raise ValueError("depth_mm must be > 0")
        return val

    @field_validator(
        "position_tolerance_mm", "diameter_tolerance_mm", "depth_tolerance_mm", "angle_tolerance_deg", mode="before"
    )
    @classmethod
    def _validate_tols(cls, v: Any, info: Any) -> float | None:
        if v is None:
            return None
        val = _require_finite_number(v, info.field_name)
        if val < 0.0:
            raise ValueError(f"{info.field_name} must be >= 0")
        return val

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> HoleSpec:
        for kind, names in RECESS_FIELDS.items():
            if self.kind != kind and self.model_fields_set.intersection(names):
                raise ValueError(f"hole '{self.id}': {self.kind} cannot declare {kind} fields")
        if self.kind != "countersink" and "angle_tolerance_deg" in self.model_fields_set:
            raise ValueError(f"hole '{self.id}': angle_tolerance_deg requires countersink")
        if self.kind != "through" and self.opening is None:
            raise ValueError(f"hole '{self.id}': {self.kind} hole requires explicit opening ('+Z' or '-Z')")
        if self.kind == "blind":
            if self.depth_mm is None:
                raise ValueError(f"hole '{self.id}': blind hole requires explicit depth_mm")
        elif "depth_mm" in self.model_fields_set:
            raise ValueError(f"hole '{self.id}': {self.kind} hole must not set depth_mm")
        if self.kind in RECESS_FIELDS:
            for name in RECESS_FIELDS[self.kind]:
                if getattr(self, name) is None:
                    raise ValueError(f"hole '{self.id}': {self.kind} requires {name}")
            if self.outer_diameter_mm <= self.diameter_mm:
                raise ValueError(f"hole '{self.id}': {self.kind}_diameter_mm must exceed diameter_mm")
        return self

    @property
    def outer_diameter_mm(self) -> float | None:
        return self.counterbore_diameter_mm or self.countersink_diameter_mm

    @property
    def measured_depth_mm(self) -> float | None:
        return self.counterbore_depth_mm if self.kind == "counterbore" else self.depth_mm

    @property
    def axis_vector(self) -> tuple[float, float, float]:
        return (0.0, 0.0, 1.0 if self.axis == "+Z" else -1.0)


class TopologySpec(BaseModel):
    """Topology expectations.

    In v0.1, omitting `solid_count` defaults explicitly to 1 (documented in schema & report).
    `face_count` and `edge_count` are optional: when declared, they are strictly checked
    (pass/fail); when omitted, they are marked `not_verified` while actual counts are always
    reported as evidence.
    """

    model_config = ConfigDict(extra="forbid")

    solid_count: int = Field(
        default=1,
        description="Expected number of B-Rep solids (v0.1 default is 1 when omitted).",
    )
    require_closed_shell: Literal[True] = Field(
        default=True,
        description="Require all shells to be closed with zero orphan/free faces or open shells.",
    )
    face_count: int | None = Field(
        default=None,
        description=(
            "Optional exact expected face count. Omit to mark not_verified "
            "(do not set on split-face equivalence tests)."
        ),
    )
    edge_count: int | None = Field(
        default=None,
        description="Optional exact expected unique topological edge count. Omit to mark not_verified.",
    )

    @field_validator("solid_count", "face_count", "edge_count", mode="before")
    @classmethod
    def _validate_positive_int(cls, v: Any, info: Any) -> int | None:
        if v is None:
            return None
        val = _require_strict_int(v, info.field_name)
        if val < 1:
            raise ValueError(f"{info.field_name} must be >= 1")
        return val


    @field_validator("require_closed_shell", mode="before")
    @classmethod
    def _locked_closed_shell(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError("Topology closure must be true in v0.1")
        return value


class ValiditySpec(BaseModel):
    """Solid validity requirements (OCCT validity, positive volume, closed shells)."""

    model_config = ConfigDict(extra="forbid")

    require_occt_valid: Literal[True] = Field(default=True)
    require_positive_volume: Literal[True] = Field(default=True)
    require_closed_shell: Literal[True] = Field(default=True)


    @field_validator("require_occt_valid", "require_positive_volume", "require_closed_shell", mode="before")
    @classmethod
    def _locked_true(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError("Validity requirements must be true in v0.1")
        return value


class ComparisonPolicySpec(BaseModel):
    """Locked comparison policy (forbids sneaking tolerance loosening through spec)."""

    model_config = ConfigDict(extra="forbid")

    boundary_rule: Literal["closed_interval"] = Field(
        default="closed_interval",
        description="Closed-interval rule: |delta| <= tolerance + float_guard_mm.",
    )
    float_guard_mm: Literal[1e-9] = Field(
        default=FLOAT_GUARD_MM,
        description="IEEE 754 rounding guard (exactly 1e-9 mm).",
    )

    @field_validator("float_guard_mm", mode="before")
    @classmethod
    def _validate_guard(cls, v: Any) -> float:
        val = _require_finite_number(v, "float_guard_mm")
        if val != FLOAT_GUARD_MM:
            raise ValueError(f"float_guard_mm must be exactly {FLOAT_GUARD_MM} mm")
        return val


class SpecificationV01(BaseModel):
    """Root CAD Witness v0.1 engineering specification."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["0.1"] = Field(
        ...,
        description=f"Specification schema version (must be '{SPEC_SCHEMA_VERSION}').",
    )
    part_id: str = Field(..., min_length=1, description="Unique part/spec identifier.")
    description: str | None = Field(default=None, description="Optional short description.")
    units: Literal["mm"] = Field(
        ...,
        description="Engineering length unit. v0.1 accepts ONLY 'mm'.",
    )
    coordinate_system: CoordinateSystemSpec = Field(
        ...,
        description="Explicit right-handed coordinate system and datum definition.",
    )
    part_type: Literal["rectangular_plate", "circular_flange"] = Field(
        ...,
        description="Supported v0.1 part geometry family.",
    )
    dimensions: DimensionsSpec = Field(
        ...,
        description="Outer geometry, thickness, and explicit tolerances.",
    )
    holes: list[HoleSpec] = Field(
        ...,
        description="Complete expected hole table. Must be explicit ([] for zero holes).",
    )
    hole_tolerances: HoleTolerancesSpec | None = Field(
        default=None,
        description="Default hole tolerances (position_mm, diameter_mm, optional depth_mm and angle_deg).",
    )
    completeness: Literal["open", "closed"] = Field(
        default="open",
        description=(
            "Surface completeness mode. 'open' preserves the five-check contract and records completeness "
            "as not_verified; 'closed' accounts every observed surface against the derivable specification."
        ),
    )
    topology: TopologySpec = Field(
        default_factory=TopologySpec,
        description="Topology expectations (solid_count defaults to 1 if omitted).",
    )
    validity: ValiditySpec = Field(
        default_factory=ValiditySpec,
        description="Solid validity requirements.",
    )
    comparison_policy: ComparisonPolicySpec = Field(
        default_factory=ComparisonPolicySpec,
        description="Explicit comparison boundary rule and float guard.",
    )

    @field_validator("part_id")
    @classmethod
    def _non_blank_part_id(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("part_id must not be blank")
        return s

    @model_validator(mode="after")
    def _cross_validate(self) -> SpecificationV01:
        dim = self.dimensions
        tols = dim.tolerances

        dims, forbidden_dims, tolerances, forbidden_tolerances = PART_BRANCHES[self.part_type]
        for group, required, forbidden in ((dim, dims, forbidden_dims), (tols, tolerances, forbidden_tolerances)):
            if any(getattr(group, field) is None for field in required):
                raise ValueError(f"{self.part_type} requires {', '.join(required)}")
            if group.model_fields_set.intersection(forbidden):
                raise ValueError(f"{self.part_type} forbids {', '.join(forbidden)}")

        if self.part_type == "rectangular_plate":
            datum = dim.bbox_min_mm
        else:
            assert dim.center_xy_mm is not None
            datum = (*dim.center_xy_mm, dim.z_min_mm)
        if self.coordinate_system.origin_mm != datum:
            raise ValueError("coordinate_system.origin_mm must equal the nominal part datum")

        seen_ids: set[str] = set()
        for hole in self.holes:
            if hole.id in seen_ids:
                raise ValueError(f"duplicate hole id '{hole.id}'")
            seen_ids.add(hole.id)

            pos_tol = (
                hole.position_tolerance_mm
                if hole.position_tolerance_mm is not None
                else (self.hole_tolerances.position_mm if self.hole_tolerances else None)
            )
            dia_tol = (
                hole.diameter_tolerance_mm
                if hole.diameter_tolerance_mm is not None
                else (self.hole_tolerances.diameter_mm if self.hole_tolerances else None)
            )
            if pos_tol is None:
                raise ValueError(
                    f"hole '{hole.id}' missing explicit position tolerance "
                    "(set hole.position_tolerance_mm or hole_tolerances.position_mm)"
                )
            if dia_tol is None:
                raise ValueError(
                    f"hole '{hole.id}' missing explicit diameter tolerance "
                    "(set hole.diameter_tolerance_mm or hole_tolerances.diameter_mm)"
                )
            if hole.kind in ("blind", "counterbore"):
                dep_tol = (
                    hole.depth_tolerance_mm
                    if hole.depth_tolerance_mm is not None
                    else (self.hole_tolerances.depth_mm if self.hole_tolerances else None)
                )
                if dep_tol is None:
                    raise ValueError(
                        f"{hole.kind} hole '{hole.id}' missing explicit depth tolerance "
                        "(set hole.depth_tolerance_mm or hole_tolerances.depth_mm)"
                    )
                if hole.measured_depth_mm >= dim.thickness_mm:
                    raise ValueError(
                        f"{hole.kind} hole '{hole.id}' depth_mm ({hole.measured_depth_mm}) must be "
                        f"strictly less than part thickness_mm ({dim.thickness_mm})"
                    )
            if hole.kind == "countersink":
                if self.effective_angle_tolerance(hole) is None:
                    raise ValueError(f"countersink '{hole.id}' missing explicit angle tolerance")
                slope = math.tan(math.radians(hole.countersink_angle_deg / 2))
                radius_change = (hole.countersink_diameter_mm - hole.diameter_mm) / 2
                if slope <= 0 or not 0 < radius_change / slope < dim.thickness_mm:
                    raise ValueError(f"countersink '{hole.id}' derived depth must be strictly less than thickness_mm")
        return self

    def effective_angle_tolerance(self, hole: HoleSpec) -> float | None:
        if hole.kind != "countersink":
            return None
        return self.effective_axis_tolerance(hole)

    def effective_axis_tolerance(self, hole: HoleSpec) -> float | None:
        """Resolve the closed-world hole axis tolerance in degrees."""
        if hole.angle_tolerance_deg is not None:
            return hole.angle_tolerance_deg
        return self.hole_tolerances.angle_deg if self.hole_tolerances else None

    def effective_hole_tolerances(self, hole: HoleSpec) -> tuple[float, float, float | None]:
        """Return resolved (position_mm, diameter_mm, depth_mm | None) for a hole."""
        pos = (
            hole.position_tolerance_mm
            if hole.position_tolerance_mm is not None
            else self.hole_tolerances.position_mm  # type: ignore[union-attr]
        )
        dia = (
            hole.diameter_tolerance_mm
            if hole.diameter_tolerance_mm is not None
            else self.hole_tolerances.diameter_mm  # type: ignore[union-attr]
        )
        dep: float | None = None
        if hole.kind in ("blind", "counterbore"):
            dep = (
                hole.depth_tolerance_mm
                if hole.depth_tolerance_mm is not None
                else self.hole_tolerances.depth_mm  # type: ignore[union-attr]
            )
        return (pos, dia, dep)

    def expected_bbox_mm(self) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        """Compute exact nominal (min_mm, max_mm) from declared dimensions."""
        d = self.dimensions
        if self.part_type == "rectangular_plate":
            assert d.bbox_min_mm is not None
            assert d.length_x_mm is not None
            assert d.width_y_mm is not None
            x0, y0, z0 = d.bbox_min_mm
            return (
                (x0, y0, z0),
                (x0 + d.length_x_mm, y0 + d.width_y_mm, z0 + d.thickness_mm),
            )
        assert d.center_xy_mm is not None
        assert d.outer_diameter_mm is not None
        assert d.z_min_mm is not None
        r = 0.5 * d.outer_diameter_mm
        cx, cy = d.center_xy_mm
        return (
            (cx - r, cy - r, d.z_min_mm),
            (cx + r, cy + r, d.z_min_mm + d.thickness_mm),
        )


def _json_no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise SpecValidationError(f"Duplicate JSON key: '{k}'", field=k, code="SPEC_DUPLICATE_KEY")
        obj[k] = v
    return obj


class _UniqueKeyYamlLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(loader: yaml.SafeLoader, node: yaml.Node, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hash(key)
        except TypeError as exc:
            raise SpecValidationError("YAML mapping contains unhashable/complex key", code="SPEC_PARSE_ERROR") from exc
        if key in mapping:
            raise SpecValidationError(
                f"Duplicate YAML key: '{key}'", field=str(key), code="SPEC_DUPLICATE_KEY"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyYamlLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def parse_spec_bytes(raw: bytes, *, suffix: str = ".json") -> SpecificationV01:
    """Parse and strictly validate a Specification v0.1 from raw bytes."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpecValidationError(
            f"Specification file is not valid UTF-8: {exc}", code="SPEC_ENCODING"
        ) from exc

    ext = suffix.lower()
    try:
        if ext in {".yaml", ".yml"}:
            data = yaml.load(text, Loader=_UniqueKeyYamlLoader)
        else:
            # Bound nesting before decoding so the diagnostic is independent
            # of the interpreter build's recursion limit. Ignore quoted strings.
            depth = 0
            for token in _JSON_STRUCTURE.finditer(text):
                char = text[token.start()]
                if char in "[{":
                    depth += 1
                    if depth > _MAX_JSON_NESTING:
                        raise SpecValidationError(_DEPTH_ERROR, code="SPEC_PARSE_ERROR")
                elif char in "]}":
                    depth -= 1
            data = json.loads(text, object_pairs_hook=_json_no_duplicate_keys)
    except SpecValidationError:
        raise
    except RecursionError as exc:
        raise SpecValidationError(_DEPTH_ERROR, code="SPEC_PARSE_ERROR") from exc
    except (yaml.YAMLError, ValueError) as exc:
        kind = "YAML" if ext in {".yaml", ".yml"} else "JSON"
        raise SpecValidationError(f"Invalid {kind} syntax", code="SPEC_PARSE_ERROR") from exc

    if not isinstance(data, dict):
        raise SpecValidationError(
            "Specification root must be a JSON/YAML object", code="SPEC_ROOT_TYPE"
        )

    # Explicit unit check first so unit errors always surface with clear code.
    if "units" in data and data["units"] != "mm":
        raise SpecValidationError(
            "Unsupported specification units: CAD Witness v0.1 accepts only mm",
            field="units",
            code="SPEC_UNSUPPORTED_UNITS",
        )

    try:
        return SpecificationV01.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ()))
        msg = f"{loc}: {first.get('msg', 'validation error')}" if loc else first.get("msg", "validation error")
        raise SpecValidationError(msg, field=loc or None, code="SPEC_SCHEMA_ERROR") from exc


def load_spec_file(path: Path | str) -> tuple[SpecificationV01, bytes]:
    """Read raw bytes and validate a JSON or YAML specification file."""
    p = Path(path)
    try:
        if not S_ISREG(p.stat().st_mode):
            raise SpecValidationError(f"Specification path is not a file: {p.name}", code="SPEC_NOT_FILE")
        raw = p.read_bytes()
    except FileNotFoundError as exc:
        raise SpecValidationError(f"Specification file not found: {p.name}", code="SPEC_NOT_FOUND") from exc
    except OSError as exc:
        raise SpecValidationError("Cannot read specification", code="SPEC_READ_ERROR") from exc
    try:
        spec = parse_spec_bytes(raw, suffix=p.suffix)
    except SpecValidationError as exc:
        exc.spec_sha256 = hashlib.sha256(raw).hexdigest()
        raise
    return spec, raw


def export_spec_json_schema() -> dict[str, Any]:
    """Export JSON Schema (Draft 2020-12 compatible) for Specification v0.1."""
    schema = SpecificationV01.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://cad-witness.local/schemas/spec.v0.1.schema.json"
    definitions = schema["$defs"]
    coordinate = definitions["CoordinateSystemSpec"]["properties"]
    for key, axis in (("x_axis", [1, 0, 0]), ("y_axis", [0, 1, 0]), ("z_axis", [0, 0, 1])):
        coordinate[key]["const"] = axis

    nonnegative = {"type": "number", "minimum": 0, "maximum": sys.float_info.max}
    positive = {"type": "number", "exclusiveMinimum": 0, "maximum": sys.float_info.max}

    def require_numeric(*names: str) -> dict[str, Any]:
        return {"required": list(names), "properties": dict.fromkeys(names, nonnegative)}

    def kind(value: str) -> dict[str, Any]:
        return {"properties": {"kind": {"const": value}}, "required": ["kind"]}

    def field_rules(required: tuple[str, ...], forbidden: tuple[str, ...]) -> dict[str, Any]:
        return {
            "required": list(required),
            "properties": {name: {"not": {"type": "null"}} for name in required},
            "not": {"anyOf": [{"required": [name]} for name in forbidden]},
        }

    schema["allOf"] = []
    for branch, (dims, forbidden, tolerances, forbidden_tols) in PART_BRANCHES.items():
        dimensions = field_rules(dims, forbidden)
        dimensions["properties"]["tolerances"] = field_rules(tolerances, forbidden_tols)
        schema["allOf"].append({
            "if": {"properties": {"part_type": {"const": branch}}, "required": ["part_type"]},
            "then": {"properties": {"dimensions": dimensions}},
        })

    definitions["HoleSpec"]["allOf"] = [{
        "if": kind("blind"),
        "then": {
            "required": ["depth_mm", "opening"],
            "properties": {"depth_mm": positive, "opening": {"enum": ["+Z", "-Z"]}},
        },
        "else": {"not": {"required": ["depth_mm"]}},
    }]
    for recess, names in RECESS_FIELDS.items():
        forbidden = names + (("angle_tolerance_deg",) if recess == "countersink" else ())
        definitions["HoleSpec"]["allOf"].append({
            "if": kind(recess),
            "then": {
                "required": [*names, "opening"],
                "properties": {**dict.fromkeys(names, positive), "opening": {"enum": ["+Z", "-Z"]}},
            },
            "else": {"not": {"anyOf": [{"required": [name]} for name in forbidden]}},
        })
    for default_name, override, kinds in (
        ("position_mm", "position_tolerance_mm", ()),
        ("diameter_mm", "diameter_tolerance_mm", ()),
        ("depth_mm", "depth_tolerance_mm", ("blind", "counterbore")),
        ("angle_deg", "angle_tolerance_deg", ("countersink",)),
    ):
        holes = require_numeric(override)
        if kinds:
            holes = {"if": {"anyOf": [kind(k) for k in kinds]}, "then": holes}
        schema["allOf"].append({
            "if": {"not": {
                "required": ["hole_tolerances"],
                "properties": {"hole_tolerances": {"type": "object", **require_numeric(default_name)}},
            }},
            "then": {"properties": {"holes": {"items": holes}}},
        })

    for model, names, constraints in (
        ("DimensionsSpec", ("length_x_mm", "width_y_mm", "outer_diameter_mm", "thickness_mm"), positive),
        ("DimensionTolerancesSpec", ("envelope_mm", "center_xy_mm", "outer_diameter_mm", "thickness_mm"), nonnegative),
        ("HoleTolerancesSpec", ("position_mm", "diameter_mm", "depth_mm", "angle_deg"), nonnegative),
        (
            "HoleSpec",
            ("position_tolerance_mm", "diameter_tolerance_mm", "depth_tolerance_mm", "angle_tolerance_deg"),
            nonnegative,
        ),
        ("HoleSpec", ("diameter_mm", "depth_mm"), positive),
        ("TopologySpec", ("solid_count", "face_count", "edge_count"), {"type": "integer", "minimum": 1}),
    ):
        for name in names:
            node = definitions[model]["properties"][name]
            number = node["anyOf"][0] if "anyOf" in node else node
            number.update(constraints)

    def bound_numbers(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "number":
                node.setdefault("minimum", -sys.float_info.max)
                node.setdefault("maximum", sys.float_info.max)
            for value in node.values():
                bound_numbers(value)
        elif isinstance(node, list):
            for value in node:
                bound_numbers(value)

    bound_numbers(schema)
    id_fields = (coordinate["datum_name"], schema["properties"]["part_id"], definitions["HoleSpec"]["properties"]["id"])
    for node in id_fields:
        node["pattern"] = r"\S"
    return schema
