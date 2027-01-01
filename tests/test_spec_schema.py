"""Unit tests for Specification v0.1 schema validation and fail-closed rules."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

from cad_witness.spec_schema import (
    SpecValidationError,
    export_spec_json_schema,
    parse_spec_bytes,
)


def _valid_rect_spec() -> dict:
    return {
        "schema_version": "0.1",
        "part_id": "RECT-01",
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
        "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05, "depth_mm": 0.05},
        "holes": [
            {
                "id": "H1",
                "x_mm": 20.0,
                "y_mm": 30.0,
                "axis": "+Z",
                "diameter_mm": 10.0,
                "kind": "through",
            },
            {
                "id": "H2",
                "x_mm": 60.0,
                "y_mm": 30.0,
                "axis": "+Z",
                "diameter_mm": 8.0,
                "kind": "blind",
                "depth_mm": 6.0,
                "opening": "+Z",
            },
        ],
    }


def _valid_flange_spec() -> dict:
    return {
        "schema_version": "0.1",
        "part_id": "FLANGE-100x15-6H",
        "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed",
            "datum_name": "flange_center_bottom_z",
            "origin_mm": [0.0, 0.0, 0.0],
            "x_axis": [1.0, 0.0, 0.0],
            "y_axis": [0.0, 1.0, 0.0],
            "z_axis": [0.0, 0.0, 1.0],
        },
        "part_type": "circular_flange",
        "dimensions": {
            "outer_diameter_mm": 100.0,
            "thickness_mm": 15.0,
            "center_xy_mm": [0.0, 0.0],
            "z_min_mm": 0.0,
            "tolerances": {
                "outer_diameter_mm": 0.05,
                "thickness_mm": 0.05,
                "center_xy_mm": 0.05,
            },
        },
        "hole_tolerances": {"position_mm": 0.05, "diameter_mm": 0.05},
        "holes": [
            {
                "id": "H1",
                "x_mm": 37.5,
                "y_mm": 0.0,
                "axis": "+Z",
                "diameter_mm": 9.0,
                "kind": "through",
            }
        ],
    }


def test_valid_rect_plate_and_defaults() -> None:
    raw = json.dumps(_valid_rect_spec()).encode("utf-8")
    spec = parse_spec_bytes(raw, suffix=".json")
    assert spec.topology.solid_count == 1
    assert spec.topology.face_count is None
    assert spec.topology.edge_count is None
    assert spec.expected_bbox_mm() == ((0.0, 0.0, 0.0), (80.0, 60.0, 12.0))
    assert spec.effective_hole_tolerances(spec.holes[0]) == (0.05, 0.05, None)
    assert spec.effective_hole_tolerances(spec.holes[1]) == (0.05, 0.05, 0.05)


def test_valid_circular_flange_and_yaml() -> None:
    data = _valid_flange_spec()
    yaml_bytes = yaml.safe_dump(data).encode("utf-8")
    spec = parse_spec_bytes(yaml_bytes, suffix=".yaml")
    assert spec.part_type == "circular_flange"
    assert spec.expected_bbox_mm() == ((-50.0, -50.0, 0.0), (50.0, 50.0, 15.0))
    jsonschema.validate(instance=data, schema=export_spec_json_schema())


@pytest.mark.parametrize("bad_unit", ["inch", "in", "m", "cm", "", None])
def test_reject_non_mm_units(bad_unit: object) -> None:
    data = _valid_rect_spec()
    data["units"] = bad_unit
    with pytest.raises(SpecValidationError) as exc_info:
        parse_spec_bytes(json.dumps(data).encode("utf-8"))
    assert exc_info.value.code == "SPEC_UNSUPPORTED_UNITS"


@pytest.mark.parametrize(
    "missing_key",
    ["schema_version", "units", "coordinate_system", "holes", "dimensions"],
)
def test_reject_missing_required_fields(missing_key: str) -> None:
    data = _valid_rect_spec()
    del data[missing_key]
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode("utf-8"))


def test_reject_ambiguous_or_noncanonical_csys() -> None:
    data = _valid_rect_spec()
    data["coordinate_system"]["z_axis"] = [0.0, 0.0, -1.0]
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode("utf-8"))


def test_reject_widening_float_guard_mm() -> None:
    data = _valid_rect_spec()
    data["comparison_policy"] = {"boundary_rule": "closed_interval", "float_guard_mm": 0.001}
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode("utf-8"))


def test_reject_duplicate_json_and_yaml_keys() -> None:
    dup_json = b'{"schema_version": "0.1", "schema_version": "0.1"}'
    with pytest.raises(SpecValidationError) as exc_j:
        parse_spec_bytes(dup_json, suffix=".json")
    assert exc_j.value.code == "SPEC_DUPLICATE_KEY"

    dup_yaml = b"schema_version: '0.1'\nschema_version: '0.1'\n"
    with pytest.raises(SpecValidationError) as exc_y:
        parse_spec_bytes(dup_yaml, suffix=".yaml")
    assert exc_y.value.code == "SPEC_DUPLICATE_KEY"


def test_reject_blind_hole_without_depth_or_depth_ge_thickness() -> None:
    data = _valid_rect_spec()
    del data["holes"][1]["depth_mm"]
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode("utf-8"))

    data2 = copy.deepcopy(_valid_rect_spec())
    data2["holes"][1]["depth_mm"] = 12.0
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data2).encode("utf-8"))


_SPEC_SCHEMA = json.loads((Path(__file__).parents[1] / "schemas/spec.v0.1.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("path", "value"), [
    (("dimensions", "outer_diameter_mm"), 8.0),
    (("dimensions", "center_xy_mm"), None),
    (("dimensions", "length_x_mm"), None),
    (("dimensions", "width_y_mm"), -1),
    (("dimensions", "tolerances", "envelope_mm"), None),
    (("dimensions", "tolerances", "thickness_mm"), float("inf")),
    (("dimensions", "tolerances", "thickness_mm"), 10**400),
    (("dimensions", "tolerances", "outer_diameter_mm"), 0.05),
    (("coordinate_system", "x_axis"), [1, 1e-10, 0]),
    (("coordinate_system", "handedness"), "left_handed"),
    (("coordinate_system", "origin_mm"), [0, 0, float("inf")]),
    (("comparison_policy", "float_guard_mm"), 0.0),
    (("comparison_policy", "float_guard_mm"), 1e-8),
    (("topology", "require_closed_shell"), False),
    (("topology", "require_closed_shell"), 1),
    (("validity", "require_occt_valid"), False),
    (("validity", "require_positive_volume"), False),
    (("validity", "require_closed_shell"), False),
    (("holes", 0, "depth_mm"), None),
    (("holes", 1, "depth_mm"), None),
    (("holes", 1, "opening"), None),
    (("hole_tolerances", "depth_mm"), None),
    (("hole_tolerances", "depth_mm"), -1),
    (("hole_tolerances", "position_mm"), -1),
])
def test_spec_static_constraints_rejected_in_both_validators(path, value):
    data = _valid_rect_spec()
    target = data
    for key in path[:-1]:
        target = target.setdefault(key, {}) if isinstance(target, dict) else target[key]
    target[path[-1]] = value
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode("utf-8"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _SPEC_SCHEMA)


@pytest.mark.parametrize("calibration", [None, 0.025])
def test_blind_depth_can_use_explicit_per_hole_override(calibration):
    data = _valid_rect_spec()
    del data["hole_tolerances"]["depth_mm"]
    if calibration is not None:
        data["holes"][1]["depth_tolerance_mm"] = calibration
        assert parse_spec_bytes(json.dumps(data).encode()).holes[1].depth_tolerance_mm == calibration
        jsonschema.validate(data, _SPEC_SCHEMA)
    else:
        with pytest.raises(SpecValidationError):
            parse_spec_bytes(json.dumps(data).encode())
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(data, _SPEC_SCHEMA)


@pytest.mark.parametrize("field", ["outer_diameter_mm", "center_xy_mm", "z_min_mm"])
def test_circular_required_branch_fields(field):
    data = _valid_flange_spec()
    del data["dimensions"][field]
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _SPEC_SCHEMA)


def test_completeness_defaults_open_for_legacy_specs_and_accepts_closed():
    data = _valid_rect_spec()
    assert "completeness" not in data
    legacy = parse_spec_bytes(json.dumps(data).encode())
    assert legacy.completeness == "open"
    jsonschema.validate(data, _SPEC_SCHEMA)
    data["completeness"] = "closed"
    closed = parse_spec_bytes(json.dumps(data).encode())
    assert closed.completeness == "closed"
    jsonschema.validate(data, _SPEC_SCHEMA)
    data["completeness"] = "partial"
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _SPEC_SCHEMA)


def test_datum_origin_is_nominal_geometry_reference():
    assert _SPEC_SCHEMA == export_spec_json_schema()
    for data in (_valid_rect_spec(), _valid_flange_spec()):
        data["coordinate_system"]["origin_mm"] = [2, 3, 4]
        with pytest.raises(SpecValidationError, match="origin_mm"):
            parse_spec_bytes(json.dumps(data).encode())
        if data["part_type"] == "rectangular_plate":
            data["dimensions"]["bbox_min_mm"] = [2, 3, 4]
        else:
            data["dimensions"].update(center_xy_mm=[2, 3], z_min_mm=4)
        spec = parse_spec_bytes(json.dumps(data).encode())
        jsonschema.validate(spec.model_dump(mode="json", exclude_none=True), _SPEC_SCHEMA)


@pytest.mark.parametrize("invalid_axis", [[0.001, 0, 1], [0, 0, 1], [0, 0, -1], [0, 0, 5], "Z"])
def test_spec_hole_axis_only_accepts_plus_or_minus_z_enum(invalid_axis):
    data = _valid_rect_spec()
    data["holes"][0]["axis"] = invalid_axis
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(data).encode())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _SPEC_SCHEMA)
    for axis in ("+Z", "-Z"):
        data["holes"][0]["axis"] = axis
        spec = parse_spec_bytes(json.dumps(data).encode())
        assert spec.holes[0].axis == axis
        jsonschema.validate(data, _SPEC_SCHEMA)


def test_yaml_complex_unhashable_mapping_key_is_input_error():
    with pytest.raises(SpecValidationError, match="unhashable/complex key") as exc:
        parse_spec_bytes(b"{[a, b]: 1}", suffix=".yaml")
    assert exc.value.code == "SPEC_PARSE_ERROR"


@pytest.mark.parametrize(("extension", "start", "end"), [(".json", '{"large":', "}"), (".yaml", "large: ", "")])
def test_huge_int_specs_are_structured_parse_errors(extension, start, end):
    with pytest.raises(SpecValidationError) as exc:
        parse_spec_bytes((start + "9" * 5000 + end).encode(), suffix=extension)
    assert exc.value.code == "SPEC_PARSE_ERROR"


@pytest.mark.parametrize("suffix", [".json", ".yaml"])
def test_deep_specs_return_a_structured_nesting_limit_error(suffix):
    with pytest.raises(SpecValidationError, match="exceeds maximum nesting depth") as exc:
        parse_spec_bytes(("[" * 5000 + "]" * 5000).encode(), suffix=suffix)
    assert exc.value.code == "SPEC_PARSE_ERROR"


def test_deep_json_object_returns_nesting_limit_error():
    raw = ('{"nested":' * 513 + 'null' + '}' * 513).encode()
    with pytest.raises(SpecValidationError, match="exceeds maximum nesting depth") as exc:
        parse_spec_bytes(raw)
    assert exc.value.code == "SPEC_PARSE_ERROR"


def test_json_string_delimiters_do_not_count_toward_nesting_depth():
    spec = _valid_rect_spec()
    spec["part_id"] = '"\\' + "[{" * 513
    parsed = parse_spec_bytes(json.dumps(spec).encode())
    assert parsed.part_id == spec["part_id"]


def test_countersink_angle_tolerance_null_follows_default_and_schema_parity():
    node = _SPEC_SCHEMA["$defs"]["HoleSpec"]["properties"]["angle_tolerance_deg"]
    assert "type" not in node and "minimum" not in node and "maximum" not in node
    assert node["default"] is None
    assert node["anyOf"] == _SPEC_SCHEMA["$defs"]["HoleSpec"]["properties"]["depth_tolerance_mm"]["anyOf"]

    base = _valid_rect_spec()
    base["hole_tolerances"]["angle_deg"] = 0.5
    base["holes"] = [
        {
            "id": "H1",
            "kind": "countersink",
            "x_mm": 20.0,
            "y_mm": 30.0,
            "axis": "+Z",
            "diameter_mm": 8.0,
            "countersink_diameter_mm": 14.0,
            "countersink_angle_deg": 90.0,
            "opening": "+Z",
            "angle_tolerance_deg": None,
        }
    ]
    spec = parse_spec_bytes(json.dumps(base).encode())
    assert spec.effective_angle_tolerance(spec.holes[0]) == 0.5
    jsonschema.validate(base, _SPEC_SCHEMA)

    no_default = copy.deepcopy(base)
    del no_default["hole_tolerances"]["angle_deg"]
    with pytest.raises(SpecValidationError):
        parse_spec_bytes(json.dumps(no_default).encode())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(no_default, _SPEC_SCHEMA)

    for other_kind, extra in (
        ("through", {}),
        ("blind", {"depth_mm": 5.0, "opening": "+Z"}),
        ("counterbore", {"counterbore_diameter_mm": 14.0, "counterbore_depth_mm": 4.0, "opening": "+Z"}),
    ):
        wrong = copy.deepcopy(base)
        wrong["holes"] = [
            {
                "id": "H1",
                "kind": other_kind,
                "x_mm": 20.0,
                "y_mm": 30.0,
                "axis": "+Z",
                "diameter_mm": 8.0,
                "angle_tolerance_deg": None,
                **extra,
            }
        ]
        with pytest.raises(SpecValidationError):
            parse_spec_bytes(json.dumps(wrong).encode())
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(wrong, _SPEC_SCHEMA)
