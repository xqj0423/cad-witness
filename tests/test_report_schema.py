"""Unit tests for Report v0.1 invariants, priority, and byte-level determinism."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError
from test_spec_schema import _valid_flange_spec, _valid_rect_spec

from cad_witness import __version__
from cad_witness.constants import CheckStatus, ExitCode, Verdict
from cad_witness.report_schema import (
    PASS_DEPENDENCIES,
    WORKER_VERSIONS,
    BatchVerificationReport,
    CompletenessCheck,
    DimensionsCheck,
    FiveChecks,
    HoleDiametersCheck,
    HolePositionsCheck,
    InputProvenance,
    SolidValidityCheck,
    SpecBinding,
    TopologyCheck,
    VerificationReport,
    WorkerDiagnostic,
    aggregate_verdict,
    canonical_scalar_delta,
    export_report_json_schema,
    serialize_report_json,
    summarize_batch,
    validate_report_strict,
)
from cad_witness.spec_schema import SpecificationV01


def _make_report(
    statuses: tuple[CheckStatus, CheckStatus, CheckStatus, CheckStatus, CheckStatus],
    verdict: Verdict,
    exit_code: int,
    *,
    deterministic: bool = True,
) -> VerificationReport:
    reasons = ["Fixture failure" if status == CheckStatus.FAIL else None for status in statuses]
    check_kwargs = {}
    if verdict == Verdict.INTERNAL_ERROR:
        check_kwargs["completeness"] = CompletenessCheck(
            status=CheckStatus.NOT_RUN, mode="open", reason="Fixture not run",
        )
    return VerificationReport(
        deterministic=deterministic,
        inputs=InputProvenance(
            step_file="part.step",
            step_sha256="a" * 64,
            spec_file="spec.json",
            spec_sha256="b" * 64,
            part_id="P1",
        ),
        verdict=verdict,
        exit_code=exit_code,
        checks=FiveChecks(
            dimensions=DimensionsCheck(status=statuses[0], reason=reasons[0]),
            hole_positions=HolePositionsCheck(status=statuses[1], reason=reasons[1]),
            hole_diameters=HoleDiametersCheck(status=statuses[2], reason=reasons[2]),
            topology=TopologyCheck(status=statuses[3], reason=reasons[3]),
            solid_validity=SolidValidityCheck(status=statuses[4], reason=reasons[4]),
            **check_kwargs,
        ),
        worker_diagnostics={} if verdict == Verdict.INTERNAL_ERROR else {
            "worker_a": WorkerDiagnostic(worker="worker_a_cadparts", ran=True, status="ok", exit_code=0),
            "worker_b": WorkerDiagnostic(worker="worker_b_brep_ocp", ran=True, status="ok", exit_code=0),
        },
        errors=[{"code": "FIXTURE", "message": "Internal error"}] if verdict == Verdict.INTERNAL_ERROR else [],
    )


def test_unsupported_can_never_become_pass() -> None:
    with pytest.raises(ValidationError):
        _make_report(
            (
                CheckStatus.PASS,
                CheckStatus.UNSUPPORTED,
                CheckStatus.PASS,
                CheckStatus.PASS,
                CheckStatus.PASS,
            ),
            Verdict.PASS,
            0,
        )


def test_verdict_priority_rules() -> None:
    # FAIL dominates UNSUPPORTED
    v, c = aggregate_verdict(
        (
            CheckStatus.FAIL,
            CheckStatus.UNSUPPORTED,
            CheckStatus.PASS,
            CheckStatus.PASS,
            CheckStatus.PASS,
        )
    )
    assert (v, c) == (Verdict.FAIL, ExitCode.FAIL)

    # No FAIL + any UNSUPPORTED -> UNSUPPORTED (3)
    v, c = aggregate_verdict(
        (
            CheckStatus.PASS,
            CheckStatus.UNSUPPORTED,
            CheckStatus.PASS,
            CheckStatus.PASS,
            CheckStatus.PASS,
        )
    )
    assert (v, c) == (Verdict.UNSUPPORTED, ExitCode.UNSUPPORTED)

    # All five PASS -> PASS (0)
    v, c = aggregate_verdict((CheckStatus.PASS,) * 5)
    assert (v, c) == (Verdict.PASS, ExitCode.PASS)

    # INPUT_ERROR (2) overrides everything
    v, c = aggregate_verdict((CheckStatus.FAIL,) * 5, has_input_error=True)
    assert (v, c) == (Verdict.INPUT_ERROR, ExitCode.INPUT_ERROR)


def test_deterministic_json_is_byte_identical_and_validates_schema() -> None:
    r1 = VerificationReport.model_validate(_pass_data())
    r2 = VerificationReport.model_validate(_pass_data())
    s1 = serialize_report_json(r1, spec_binding=_rect_binding())
    s2 = serialize_report_json(r2, spec_binding=_rect_binding())
    assert s1.encode("utf-8") == s2.encode("utf-8")
    schema = export_report_json_schema()
    assert _REPORT_SCHEMA == schema
    assert "default" not in schema["properties"]["tool_version"]
    data = json.loads(s1)
    assert data["tool_version"] == __version__
    jsonschema.validate(instance=data, schema=schema)
    del data["tool_version"]
    with pytest.raises(jsonschema.ValidationError, match="'tool_version' is a required property"):
        jsonschema.validate(instance=data, schema=schema)


_REPORT_SCHEMA = json.loads((Path(__file__).parents[1] / "schemas/report.v0.2.schema.json").read_text(encoding="utf-8"))


def _pass_data() -> dict:
    data = _make_report((CheckStatus.UNSUPPORTED,) * 5, Verdict.UNSUPPORTED, 3).model_dump(mode="json")
    data.update(verdict="PASS", exit_code=0, dependency_versions=dict.fromkeys(PASS_DEPENDENCIES, "1.2.3"))
    data["inputs"].update(step_length_unit="mm", part_id="RECT-01")
    for label, packages in WORKER_VERSIONS.items():
        data["worker_diagnostics"][label].update(
            observed_step_sha256=data["inputs"]["step_sha256"], observed_hole_count=0, observed_solid_count=1,
            runtime_versions=dict.fromkeys(packages, "1.2.3"),
        )
    data["worker_diagnostics"]["worker_a"]["observation"] = dict(
        solids=1, valid=True, holes=[], outline=dict(
            planes_z=[0, 12], profiles=[
                dict(type="polygon", vertices=[[0, 0], [80, 0], [80, 60], [0, 60]]) for _ in range(2)
            ],
        ),
    )
    data["worker_diagnostics"]["worker_b"]["observation"] = dict(
        inspection=dict(
            solid_count=1, shell_count=1, face_count=6, edge_count=24, vertex_count=48,
            topology_valid=True, volume_mm3=100,
            bbox_mm=dict(min_mm=[0, 0, 0], max_mm=[80, 60, 12], size_mm=[80, 60, 12]), holes=[],
        ),
        supplement=dict(
            solid_shell_count=1, free_shell_count=0, free_face_count=0, solid_shells_closed=True,
            free_shells_closed=True, all_shells_closed=True, unique_edge_count=12,
            exact_bbox_min_mm=[0, 0, 0], exact_bbox_max_mm=[80, 60, 12],
            external_bottom_cap_z_mm=0, external_top_cap_z_mm=12, external_cap_thickness_mm=12,
            non_z_cylindrical_face_count=0, raw_holes=[], outer_cylinders=[],
        ),
    )
    checks = data["checks"]
    for name, check in checks.items():
        if name != "completeness":
            check["status"] = "pass"

    def item(name, expected=1, actual=1):
        return dict(name=name, status="pass", expected=expected, actual=actual, delta=0,
                    tolerance=0, evidence_source="worker_b_brep_ocp")

    nominal = {
        "bbox_min_x": 0, "bbox_min_y": 0, "bbox_min_z": 0, "bbox_max_x": 80, "bbox_max_y": 60,
        "bbox_max_z": 12, "length_x": 80, "width_y": 60, "thickness": 12,
    }
    checks["dimensions"]["items"] = [
        dict(item(name, value, value), tolerance=0.05) for name, value in nominal.items()
    ]
    checks["hole_positions"].update(expected_count=0, actual_count=0)
    checks["topology"]["measured"].update(
        solid_count=1, shell_count=1, free_shell_count=0, free_face_count=0, face_count=6,
        edge_count=12, unique_edge_count=12, edge_occurrence_count=24, vertex_count=48, all_shells_closed=True,
    )
    checks["topology"]["items"] = [
        item("solid_count"), item("closed_shell", True, True),
        dict(name="face_count", status="not_verified", actual=6),
        dict(name="edge_count", status="not_verified", actual=12),
    ]
    data["unverified_items"] = ["topology.face_count", "topology.edge_count"]
    checks["solid_validity"]["measured"].update(occt_valid=True, volume_mm3=100, all_shells_closed=True)
    data["unverified_warnings"] = [f"{name} not declared" for name in data["unverified_items"]]
    checks["solid_validity"]["items"] = [
        item("occt_valid", True, True), dict(item("positive_volume", 0, 100), delta=100),
        item("closed_shell", True, True),
    ]
    return data


def _input_error_data() -> dict:
    data = _make_report((CheckStatus.NOT_RUN,) * 5, Verdict.UNSUPPORTED, 3).model_dump(mode="json")
    data.update(verdict="INPUT_ERROR", exit_code=2, errors=[dict(code="BAD_STEP", message="Invalid STEP")])
    data["checks"]["completeness"].update(status="not_run", reason="Fixture not run")
    return data


@pytest.mark.parametrize(("path", "value"), [
    (("exit_code",), 1),
    (("checks", "dimensions", "items"), []),
    (("checks", "topology", "items"), []),
    (("checks", "solid_validity", "items"), []),
    (("checks", "hole_positions", "expected_count"), None),
    (("checks", "hole_positions", "expected_count"), 1),
    (("checks", "hole_positions", "actual_count"), -1),
    (("checks", "hole_positions", "actual_count"), 1),
    (("inputs", "step_sha256"), "X" * 64),
    (("inputs", "spec_sha256"), None),
    (("dependency_versions", "nanocct"), "unknown"),
    (("worker_diagnostics", "worker_a", "status"), "timeout"),
    (("worker_diagnostics", "worker_a", "ran"), False),
    (("worker_diagnostics", "worker_b", "exit_code"), 9),
    (("worker_diagnostics", "worker_b", "timed_out"), True),
    (("policy", "float_guard_mm"), 0),
    (("policy", "dual_source_conflict_threshold_mm"), 1),
    (("checks", "topology", "measured", "solid_count"), 2),
    (("checks", "topology", "measured", "free_shell_count"), 1),
    (("checks", "topology", "measured", "all_shells_closed"), None),
    (("checks", "solid_validity", "measured", "occt_valid"), None),
    (("checks", "solid_validity", "measured", "volume_mm3"), None),
    (("checks", "solid_validity", "measured", "all_shells_closed"), None),
])
def test_pass_schema_and_model_reject_missing_or_conflicting_evidence(path, value):
    data = _pass_data()
    target = data
    for field in path[:-1]:
        target = target[field]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize("verdict", list(Verdict))
def test_every_verdict_rejects_conflicting_exit_code(verdict):
    data = _pass_data()
    data.update(verdict=verdict, exit_code=9)
    with pytest.raises(ValidationError, match="does not match verdict"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize("counterexample", ["status", "items", "measured", "holes", "observation", "errors"])
def test_input_error_isolation(counterexample):
    data = _input_error_data()
    jsonschema.validate(data, _REPORT_SCHEMA)
    VerificationReport.model_validate(data)
    checks = data["checks"]
    if counterexample == "status":
        checks["dimensions"]["status"] = "unsupported"
    elif counterexample == "items":
        checks["solid_validity"]["items"] = [{"name": "occt_valid", "status": "pass"}]
    elif counterexample == "measured":
        checks["topology"]["measured"]["edge_count"] = 12
    elif counterexample == "holes":
        checks["hole_positions"]["actual_count"] = 0
    elif counterexample == "observation":
        data["worker_diagnostics"]["worker_a"]["observation"] = {"volume_mm3": 1}
    else:
        data["errors"] = []
    with pytest.raises(ValidationError, match="INPUT_ERROR"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize("status", ["fail", "unsupported", "not_run", "not_verified"])
def test_parent_cannot_pass_with_mandatory_nonpass_child(status):
    data = _pass_data()
    data["checks"]["dimensions"]["items"][0]["status"] = status
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize(("child", "parent"), [("fail", "unsupported"), ("unsupported", "not_run")])
def test_child_status_propagates_even_on_unsupported_report(child, parent):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["dimensions"]["status"] = parent
    data["checks"]["dimensions"]["items"][0]["status"] = child
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)


@pytest.mark.parametrize(("key", "value"), [
    ("delta", None), ("delta", 0.050000002), ("tolerance", float("inf")),
    ("tolerance", -0.1), ("evidence_source", " "),
])
def test_raw_finite_source_evidence_revalidated_when_mutated(key, value):
    report = VerificationReport.model_validate(_pass_data())
    item = report.checks.dimensions.items[-1]
    item.tolerance = 0.05
    setattr(item, key, value)
    with pytest.raises(ValueError):
        serialize_report_json(report, spec_binding=_rect_binding())


def _worker_a(data):
    return data["worker_diagnostics"]["worker_a"]["observation"]


def _worker_b(data):
    return data["worker_diagnostics"]["worker_b"]["observation"]


def _raw_hole(x=60, y=30, diameter=8):
    return dict(
        center_xy_mm=[x, y], axis=[0, 0, 1], radius_mm=diameter / 2, diameter_mm=diameter,
        z_min_mm=6, z_max_mm=12, depth_mm=6, angular_coverage_deg=360, is_full_360=True,
        continuous_axial_wall=True, face_count=1, kind="blind", opening="+Z",
    )


def _set_observed_thickness(data, actual):
    _worker_a(data)["outline"]["planes_z"][1] = actual
    raw_b = _worker_b(data)
    box = raw_b["inspection"]["bbox_mm"]
    box["max_mm"][2] = box["size_mm"][2] = actual
    supplement = raw_b["supplement"]
    supplement["exact_bbox_max_mm"][2] = actual
    supplement.update(external_top_cap_z_mm=actual, external_cap_thickness_mm=actual)
    for item in data["checks"]["dimensions"]["items"]:
        if item["name"] == "bbox_max_z":
            item.update(actual=actual, delta=canonical_scalar_delta(actual, item["expected"]))


def _failing_thickness(data, *, actual=12.1, delta=0.1):
    data.update(verdict="FAIL", exit_code=1)
    check = data["checks"]["dimensions"]
    item = check["items"][-1]
    item.update(actual=actual, delta=delta, status="fail")
    check.update(items=[item], status="fail")
    _set_observed_thickness(data, actual)
    return data


def _hole_data() -> dict:
    data = _pass_data()
    checks = data["checks"]
    for worker in data["worker_diagnostics"].values():
        worker["observed_hole_count"] = 1
    _worker_a(data)["holes"] = [dict(
        type="blind", x=60, y=30, axis=[0, 0, 1], opening="+Z", diameter=8, depth=6, through=False,
        stages=[dict(x=60, y=30, axis_drift_mm=0, diameter=8, depth=6, z_min=6, z_max=12, faces=[1])],
    )]
    _worker_b(data)["supplement"]["raw_holes"] = [_raw_hole()]
    checks["hole_positions"].update(expected_count=1, actual_count=1, holes=[dict(
        hole_id="H2", kind="blind", status="pass", expected_xy_mm=[60, 30], actual_xy_mm=[60, 30],
        delta_x_mm=0, delta_y_mm=0, radial_delta_mm=0, position_tolerance_mm=0.05,
        expected_axis=[0, 0, 1], actual_axis=[0, 0, 1], expected_opening="+Z", actual_opening="+Z",
        expected_depth_mm=6, actual_depth_mm=6, delta_depth_mm=0, depth_tolerance_mm=0.05,
        evidence_source="dual source",
    )])
    checks["hole_diameters"]["holes"] = [dict(
        hole_id="H2", status="pass", expected_mm=8, actual_mm=8, delta_mm=0, tolerance_mm=0.05,
        evidence_source="dual source",
    )]
    return data


@pytest.mark.parametrize(
    "case", ["empty_positions", "empty_diameters", "diameter_id", "extra", "missing_depth", "rounded"],
)
def test_nonzero_hole_evidence_is_complete_and_unrounded(case):
    data = _hole_data()
    jsonschema.validate(data, _REPORT_SCHEMA)
    VerificationReport.model_validate(data)
    pos = data["checks"]["hole_positions"]
    dia = data["checks"]["hole_diameters"]
    if case == "empty_positions":
        pos["holes"] = []
    elif case == "empty_diameters":
        dia["holes"] = []
    elif case == "diameter_id":
        dia["holes"][0]["hole_id"] = "H1"
    elif case == "extra":
        pos["extra_holes"] = [dict(actual_xy_mm=[2, 2], kind="through", diameter_mm=1, axis=[0, 0, 1])]
    elif case == "missing_depth":
        pos["holes"][0]["actual_depth_mm"] = None
    else:
        dia["holes"][0].update(actual_mm=8.050000002, delta_mm=0.05)
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)
    if case in {"empty_positions", "empty_diameters", "extra"}:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(data, _REPORT_SCHEMA)


def _rect_binding(*, with_hole=False) -> SpecBinding:
    data = _valid_rect_spec()
    data["holes"] = [data["holes"][1]] if with_hole else []
    return SpecBinding(spec=SpecificationV01.model_validate(data), spec_sha256="b" * 64, spec_file="spec.json")


@pytest.mark.parametrize("change", [
    "diameter", "opening", "tolerance", "expected_axis", "expected_xy", "depth", "solid_count",
    "face_count", "edge_count", "part_id", "sha",
], ids=[
    "spec_h2_diameter_changed_8_to_9", "spec_h2_opening_changed_plus_to_minus_z",
    "spec_diameter_tolerance_changed", "spec_axis_changed", "spec_position_changed", "spec_blind_depth_changed",
    "spec_declares_two_solids", "spec_declares_face_count", "spec_declares_edge_count", "part_id_mismatch",
    "spec_sha_mismatch",
])
def test_reject_pass_when_bound_spec_expectations_contradict_report(change):
    report = VerificationReport.model_validate(_hole_data())
    binding = _rect_binding(with_hole=True)
    validate_report_strict(report, spec_binding=binding)
    data = _valid_rect_spec()
    data["holes"] = [data["holes"][1]]
    hole = data["holes"][0]
    if change in {"solid_count", "face_count", "edge_count"}:
        data["topology"] = {change: 2}
    elif change == "part_id":
        data["part_id"] = "WRONG"
    else:
        edits = {"diameter": ("diameter_mm", 9), "opening": ("opening", "-Z"),
                 "tolerance": ("diameter_tolerance_mm", 0.04), "expected_axis": ("axis", "-Z"),
                 "expected_xy": ("x_mm", 61), "depth": ("depth_mm", 5)}
        if change in edits:
            key, value = edits[change]
            hole[key] = value
    digest = "c" * 64 if change == "sha" else binding.spec_sha256
    invalid = SpecBinding(spec=SpecificationV01.model_validate(data), spec_sha256=digest, spec_file="spec.json")
    with pytest.raises(ValueError):
        serialize_report_json(report, spec_binding=invalid)


def test_missing_required_thickness_and_missing_binding_rejected():
    report = VerificationReport.model_validate(_pass_data())
    with pytest.raises(ValueError, match="SpecBinding"):
        serialize_report_json(report)
    report.checks.dimensions.items.pop()
    with pytest.raises(ValueError, match="measurement items"):
        serialize_report_json(report, spec_binding=_rect_binding())


def _flange_data():
    flange_spec = _valid_flange_spec()
    flange_spec["holes"] = []
    circular = SpecBinding(
        spec=SpecificationV01.model_validate(flange_spec), spec_sha256="c" * 64, spec_file="spec.json",
    )
    data = _pass_data()
    data["inputs"].update(part_id=flange_spec["part_id"], spec_sha256=circular.spec_sha256)
    values = ["outer_diameter", "center_x", "center_y", "z_min", "z_max", "thickness"]
    supplement = _worker_b(data)["supplement"]
    supplement.pop("external_bottom_cap_z_mm")
    supplement.pop("external_top_cap_z_mm")
    supplement.update(external_cap_thickness_mm=15, outer_cylinders=[dict(
        diameter_mm=100, radius_mm=50, center_xy_mm=[0, 0], axis=[0, 0, 1],
        z_min_mm=0, z_max_mm=15, angular_coverage_deg=360, is_full_360=True,
        matches_external_caps=True, continuous_cap_to_cap=True, has_inner_cutout=False,
        lateral_area_mm2=4712, expected_full_lateral_area_mm2=4712, face_count=1,
    )])
    data["checks"]["dimensions"].update(
        outer_cylinder_is_full_360=True, outer_cylinder_continuous_cap_to_cap=True,
        items=[dict(name=name, expected=value, actual=value, tolerance=0.05,
                    delta=0, status="pass", evidence_source="Worker B")
               for name, value in zip(values, (100, 0, 0, 0, 15, 15), strict=True)],
    )
    return data, circular


def _legal_flange_data():
    data, binding = _flange_data()
    _worker_a(data)["outline"] = dict(
        planes_z=[0, 15], profiles=[dict(type="circle", center=[0, 0], radius=50)] * 2,
    )
    low, high = [-50, -50, 0], [50, 50, 15]
    worker = _worker_b(data)
    worker["inspection"]["bbox_mm"] = dict(min_mm=low, max_mm=high, size_mm=[100, 100, 15])
    supplement = worker["supplement"]
    supplement.update(exact_bbox_min_mm=low, exact_bbox_max_mm=high, external_bottom_cap_z_mm=0,
                      external_top_cap_z_mm=15)
    wall_area = math.tau * 50 * 15
    supplement["outer_cylinders"][0].update(lateral_area_mm2=wall_area, expected_full_lateral_area_mm2=wall_area)
    return data, binding


def test_reject_batch_reusing_single_spec_for_different_parts():
    rect = VerificationReport.model_validate(_pass_data())
    data, circular = _legal_flange_data()
    flange = VerificationReport.model_validate(data)
    verdict, counts = summarize_batch([rect, flange])
    batch = BatchVerificationReport(verdict=verdict, exit_code=0, counts=counts, reports=[rect, flange])
    assert json.loads(serialize_report_json(batch, spec_bindings=[_rect_binding(), circular]))["exit_code"] == 0
    for invalid in (None, [_rect_binding()], [_rect_binding(), _rect_binding()], [circular, _rect_binding()]):
        with pytest.raises(ValueError):
            serialize_report_json(batch, spec_bindings=invalid)
    with pytest.raises(ValueError):
        serialize_report_json(batch, spec_binding=_rect_binding())
    flange.checks.dimensions.outer_cylinder_continuous_cap_to_cap = False
    with pytest.raises(ValueError, match="continuity"):
        serialize_report_json(batch, spec_bindings=[_rect_binding(), circular])


@pytest.mark.parametrize("case", [
    "sha", "holes", "solids", "unit", "none_unit", "worker_id", "runtime",
    "closed_shell", "occt_valid", "numeric_string", "numeric_bool", "mandatory_unverified", "missing_warning",
], ids=[
    "worker_a_step_sha_conflicts_with_input", "worker_a_observes_holes_report_claims_zero",
    "worker_a_solid_count_conflict", "step_unit_inch", "step_unit_absent", "wrong_worker_identity",
    "runtime_version_conflict", "closed_shell_actual_false_parent_true", "occt_actual_false_parent_true",
    "thickness_actual_is_string", "thickness_actual_is_bool", "mandatory_item_unverified",
    "missing_warning_for_undeclared_topology",
])
def test_pass_rejects_conflicting_provenance_and_strict_types(case):
    data = _pass_data()
    worker = data["worker_diagnostics"]["worker_a"]
    checks = data["checks"]
    if case in {"sha", "holes", "solids", "worker_id", "runtime"}:
        key, val = {
            "sha": ("observed_step_sha256", "f" * 64), "holes": ("observed_hole_count", 1),
            "solids": ("observed_solid_count", 2), "worker_id": ("worker", "worker_b_brep_ocp"),
            "runtime": ("runtime_versions", dict.fromkeys(WORKER_VERSIONS["worker_a"], "other")),
        }[case]
        worker[key] = val
    elif case in {"unit", "none_unit"}:
        data["inputs"]["step_length_unit"] = "inch" if case == "unit" else None
    elif case == "closed_shell":
        checks["topology"]["items"][1]["actual"] = False
    elif case == "occt_valid":
        checks["solid_validity"]["items"][0]["actual"] = False
    elif case in {"numeric_string", "numeric_bool"}:
        checks["dimensions"]["items"][-1]["actual"] = "12.051" if case == "numeric_string" else True
    elif case == "mandatory_unverified":
        data["unverified_items"].append("dimensions.thickness")
    else:
        data["unverified_warnings"].pop()
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)
    if case not in {"sha", "holes", "runtime"}:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(data, _REPORT_SCHEMA)


def test_reject_pass_when_raw_delta_12p05000000100001_exceeds_guard():
    data = _pass_data()
    item = data["checks"]["dimensions"]["items"][-1]
    item.update(actual=12.050000001, expected=12.0, tolerance=0.05, delta=0.050000001)
    _set_observed_thickness(data, item["actual"])
    serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding())
    item.update(actual=12.05000000100001, delta=0.05000000100001)
    _set_observed_thickness(data, item["actual"])
    with pytest.raises(ValidationError, match="status contradicts"):
        VerificationReport.model_validate(data)


def test_decimal_radial_boundary_uses_recomputed_actual():
    data = _hole_data()
    hole = data["checks"]["hole_positions"]["holes"][0]
    b_hole = _worker_b(data)["supplement"]["raw_holes"][0]
    a_hole = _worker_a(data)["holes"][0]
    hole.update(actual_xy_mm=[60.050000001, 30], delta_x_mm=0.050000001, radial_delta_mm=0.050000001)
    b_hole["center_xy_mm"], a_hole["x"] = hole["actual_xy_mm"], hole["actual_xy_mm"][0]
    serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding(with_hole=True))
    hole["actual_xy_mm"][0] = a_hole["x"] = 60.05000000100001
    hole["delta_x_mm"] = hole["radial_delta_mm"] = 0.05000000100001
    with pytest.raises(ValidationError, match="status contradicts"):
        VerificationReport.model_validate(data)


def test_fail_dominates_unsupported_and_cannot_aggregate_empty():
    data = _failing_thickness(_pass_data())
    data.update(verdict="UNSUPPORTED", exit_code=3)
    with pytest.raises(ValidationError, match="aggregation"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)
    with pytest.raises(ValueError, match="empty"):
        aggregate_verdict(())


def _p1_binding() -> SpecBinding:
    data = _valid_rect_spec()
    data["part_id"] = "P1"
    return SpecBinding(spec=SpecificationV01.model_validate(data), spec_sha256="b" * 64, spec_file="spec.json")


def test_batch_aggregation_and_mutated_child_revalidation():
    reports = [
        VerificationReport.model_validate(_pass_data()),
        VerificationReport.model_validate(_input_error_data()),
        _make_report((CheckStatus.NOT_RUN,) * 5, Verdict.INTERNAL_ERROR, 4),
        _make_report((CheckStatus.UNSUPPORTED,) * 5, Verdict.UNSUPPORTED, 3),
        VerificationReport.model_validate(_failing_thickness(_pass_data())),
    ]
    verdict, counts = summarize_batch(reports)
    assert verdict == Verdict.INTERNAL_ERROR
    batch = BatchVerificationReport(verdict=verdict, exit_code=4, counts=counts, reports=reports)
    bindings = [_rect_binding(), None, _p1_binding(), _p1_binding(), _rect_binding()]
    assert json.loads(serialize_report_json(batch, spec_bindings=bindings))["counts"]["total"] == 5
    for remove in range(4):
        assert summarize_batch([reports[i] for i in ([2, 1, 4, 3, 0][remove:])])[0] == (
            Verdict.INTERNAL_ERROR, Verdict.INPUT_ERROR, Verdict.FAIL, Verdict.UNSUPPORTED,
        )[remove]
    for invalid in (
        {"reports": [], "counts": dict.fromkeys(type(counts).model_fields, 0), "verdict": Verdict.PASS, "exit_code": 0},
        {"counts": {**counts.model_dump(), "passed": 2}},
        {"counts": {**counts.model_dump(), "total": 4}},
        {"verdict": Verdict.INPUT_ERROR, "exit_code": 2},
    ):
        payload = copy.deepcopy(batch.model_dump())
        payload.update(invalid)
        with pytest.raises(ValidationError):
            BatchVerificationReport.model_validate(payload)
    batch.reports[0].checks.dimensions.items.clear()
    with pytest.raises(ValueError):
        serialize_report_json(batch)


def test_non_input_error_report_requires_independent_spec_binding():
    report = _make_report((CheckStatus.UNSUPPORTED,) * 5, Verdict.UNSUPPORTED, 3)
    with pytest.raises(ValueError, match="SpecBinding"):
        validate_report_strict(report)
    with pytest.raises(ValueError, match="SpecBinding"):
        serialize_report_json(report)
    assert json.loads(serialize_report_json(report, spec_binding=_p1_binding()))["exit_code"] == 3


def test_reject_pass_when_worker_a_raw_observation_has_hole_but_summary_claims_zero():
    data = _pass_data()
    _worker_a(data)["holes"].append(dict(type="through", x=0, y=0, axis=[0, 0, 1], diameter=8, depth=12))
    with pytest.raises(ValidationError, match="raw observation conflicts"):
        VerificationReport.model_validate(data)


@pytest.mark.parametrize(("field", "raw"), [
    ("topology_valid", False), ("all_shells_closed", False), ("volume_mm3", 0),
    ("non_z_cylindrical_face_count", 1),
], ids=["invalid_topology", "open_shell", "nonpositive_volume", "non_z_hole"])
def test_reject_pass_when_worker_b_raw_observation_invalid_or_non_z_despite_ok_summary(field, raw):
    data = _pass_data()
    target = "inspection" if field in {"topology_valid", "volume_mm3"} else "supplement"
    _worker_b(data)[target][field] = raw
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)


@pytest.mark.parametrize("worker", ["worker_a", "worker_b"])
def test_reject_pass_when_worker_raw_observation_missing_for_zero_hole_report(worker):
    data = _pass_data()
    data["worker_diagnostics"][worker]["observation"] = None
    with pytest.raises(ValidationError, match="requires a raw observation"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize(("path", "bad"), [
    (("checks", "solid_validity", "measured", "volume_mm3"), "100"),
    (("checks", "solid_validity", "measured", "volume_mm3"), True),
    (("checks", "topology", "measured", "solid_count"), "1"),
    (("checks", "topology", "measured", "vertex_count"), True),
    (("checks", "hole_positions", "holes", 0, "actual_xy_mm"), ["60", 30]),
    (("checks", "hole_diameters", "holes", 0, "merged_face_count"), "1"),
    (("checks", "dimensions", "items", 0, "actual"), True),
    (("worker_diagnostics", "worker_a", "elapsed_ms"), "1.5"),
    (("policy", "float_guard_mm"), "1e-9"),
    (("deterministic",), "yes"),
    (("timing_ms",), True),
])
def test_reject_string_and_bool_before_coercion_on_volume_mm3_and_measured_numerics(path, bad):
    data = _hole_data()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = bad
    with pytest.raises(ValidationError):
        VerificationReport.model_validate(data)


@pytest.mark.parametrize(("verdict", "code", "status"), [("UNSUPPORTED", 3, "unsupported"), ("FAIL", 1, "fail")])
def test_reject_contradictory_h2_expected_diameter_even_when_overall_verdict_is_unsupported_or_fail(
    verdict, code, status,
):
    data = _hole_data()
    data.update(verdict=verdict, exit_code=code)
    if status == "fail":
        _failing_thickness(data)
    else:
        data["checks"]["dimensions"].update(status=status, items=[], reason="Phase 1 placeholder")
    binding = _rect_binding(with_hole=True)
    report = VerificationReport.model_validate(data)
    assert json.loads(serialize_report_json(report, spec_binding=binding))["verdict"] == verdict
    data["checks"]["hole_diameters"]["holes"][0].update(expected_mm=8.001, delta_mm=-0.001)
    with pytest.raises(ValueError, match="H2 nominal diameter"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=binding)


@pytest.mark.parametrize("field", ["outer_cylinder_is_full_360", "outer_cylinder_continuous_cap_to_cap"])
def test_reject_input_error_carrying_outer_cylinder_is_full_360_or_geometric_evidence(field):
    data = _input_error_data()
    data["checks"]["dimensions"][field] = True
    with pytest.raises(ValidationError, match="INPUT_ERROR"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


def test_reject_spec_binding_attached_to_different_spec_path():
    data = _pass_data()
    data["inputs"]["spec_file"] = "other.json"
    with pytest.raises(ValueError, match="spec file"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding())


def test_reject_fail_check_without_traceable_failure_evidence():
    data = _pass_data()
    data.update(verdict="FAIL", exit_code=1)
    data["checks"]["dimensions"].update(status="fail", items=[], reason="  ")
    with pytest.raises(ValidationError, match="traceable failure evidence"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


def test_reject_unmeasured_unsupported_hole_with_fabricated_actual():
    data = _hole_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    check = data["checks"]["hole_diameters"]
    check["status"] = check["holes"][0]["status"] = "unsupported"
    with pytest.raises(ValidationError, match="unmeasured"):
        VerificationReport.model_validate(data)


def test_reject_nonzero_1e12_delta_when_actual_equals_expected_12():
    data = _pass_data()
    data["checks"]["dimensions"]["items"][-1]["delta"] = 1e-12
    with pytest.raises(ValidationError, match="canonical raw observation"):
        VerificationReport.model_validate(data)


def test_reject_nonzero_1e12_radial_delta_when_xy_equals_expected():
    data = _hole_data()
    data["checks"]["hole_positions"]["holes"][0]["radial_delta_mm"] = 1e-12
    with pytest.raises(ValidationError, match="canonical raw XY"):
        VerificationReport.model_validate(data)


def test_reject_noncanonical_delta_in_partial_fail_report():
    data = _failing_thickness(_pass_data())
    data["checks"]["dimensions"]["items"][-1]["delta"] = 1e-12
    with pytest.raises(ValidationError, match="canonical raw observation"):
        VerificationReport.model_validate(data)


def test_reject_zero_hole_pass_with_real_nested_worker_b_non_z_measurement(tmp_path):
    from test_subprocess_protocol import _geometry_fixture

    from cad_witness.workers import run_worker_b

    step = tmp_path / "tilted_bore.step"
    _geometry_fixture(step, """
box = BRepPrimAPI_MakeBox(50, 40, 10).Shape()
axis = gp_Ax2(gp_Pnt(20, 20, -1), gp_Dir(0.001, 0, 1))
bore = BRepPrimAPI_MakeCylinder(axis, 3, 12).Shape()
part = BRepAlgoAPI_Cut(box, bore).Shape()
""")
    observed = run_worker_b(step, deterministic=True).diagnostic.observation
    assert observed["supplement"]["non_z_cylindrical_face_count"] == 1
    assert observed["supplement"]["raw_holes"] == []
    data = _pass_data()
    data["worker_diagnostics"]["worker_b"]["observation"] = observed
    with pytest.raises(ValidationError, match="non-Z cylindrical"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


def test_reject_rounded_or_substituted_8_against_worker_b_raw_8p050004():
    data = _hole_data()
    _worker_b(data)["supplement"]["raw_holes"][0].update(diameter_mm=8.050004, radius_mm=8.050004 / 2)
    with pytest.raises(ValidationError, match="diameter contradicts"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding(with_hole=True))


@pytest.mark.parametrize(("field", "value"), [
    ("volume_mm3", "100"), ("diameter_mm", "8.0"), ("non_z_cylindrical_face_count", False),
    ("topology_valid", 1), ("all_shells_closed", "true"),
])
def test_reject_raw_observation_coercion_in_nested_worker_payload(field, value):
    data = _hole_data()
    raw = _worker_b(data)
    if field == "diameter_mm":
        target = raw["supplement"]["raw_holes"][0]
    else:
        target = raw["inspection" if field in ("volume_mm3", "topology_valid") else "supplement"]
    target[field] = value
    with pytest.raises(ValidationError):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding(with_hole=True))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


@pytest.mark.parametrize(("field", "value"), [("volume_mm3", 99), ("solid_count", 2), ("unique_edge_count", 11)])
def test_reject_worker_b_raw_topology_or_volume_disagreeing_with_report(field, value):
    data = _pass_data()
    scope = "supplement" if field == "unique_edge_count" else "inspection"
    _worker_b(data)[scope][field] = value
    if field == "solid_count":
        data["worker_diagnostics"]["worker_b"]["observed_solid_count"] = value
    with pytest.raises(ValidationError):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding())


@pytest.mark.parametrize(("field", "value"), [
    ("is_full_360", False), ("continuous_cap_to_cap", False), ("has_inner_cutout", True), ("diameter_mm", 99),
])
def test_reject_flange_pass_contradicting_referenced_raw_outer_cylinder(field, value):
    data, binding = _legal_flange_data()
    _worker_b(data)["supplement"]["outer_cylinders"][0][field] = value
    with pytest.raises(ValidationError):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=binding)


def _two_hole_data():
    data = _hole_data()
    checks = data["checks"]
    positions, diameters = checks["hole_positions"], checks["hole_diameters"]
    positions.update(expected_count=2, actual_count=2)
    for worker in data["worker_diagnostics"].values():
        worker["observed_hole_count"] = 2
    _worker_a(data)["holes"].append(dict(
        type="through", x=20, y=30, axis=[0, 0, 1], diameter=10, depth=12, through=True,
        stages=[dict(x=20, y=30, axis_drift_mm=0, diameter=10, depth=12, z_min=0, z_max=12, faces=[2])],
    ))
    through = _raw_hole(x=20, diameter=10)
    through.update(kind="through", depth_mm=12, z_min_mm=0, opening=None)
    _worker_b(data)["supplement"]["raw_holes"].insert(0, through)
    for table in (positions["holes"], diameters["holes"]):
        table[0].update(worker_a_hole_index=0, worker_b_hole_index=1)
    positions["holes"].append(dict(
        hole_id="H1", kind="through", status="pass", expected_xy_mm=[20, 30], actual_xy_mm=[20, 30],
        delta_x_mm=0, delta_y_mm=0, radial_delta_mm=0, position_tolerance_mm=0.05,
        expected_axis=[0, 0, 1], actual_axis=[0, 0, 1], evidence_source="dual source",
        worker_a_hole_index=1, worker_b_hole_index=0,
    ))
    diameters["holes"].append(dict(
        hole_id="H1", status="pass", expected_mm=10, actual_mm=10, delta_mm=0,
        tolerance_mm=0.05, evidence_source="dual source", worker_a_hole_index=1, worker_b_hole_index=0,
    ))
    binding = SpecBinding(spec=SpecificationV01.model_validate(_valid_rect_spec()),
                          spec_sha256="b" * 64, spec_file="spec.json")
    return data, binding


def test_multi_hole_pass_uses_explicit_independent_source_indices_instead_of_pairing_order():
    data, binding = _two_hole_data()
    diameters = data["checks"]["hole_diameters"]
    report = VerificationReport.model_validate(data)
    assert json.loads(serialize_report_json(report, spec_binding=binding))["exit_code"] == 0
    del diameters["holes"][0]["worker_b_hole_index"]
    with pytest.raises(ValidationError, match="explicit observation index"):
        VerificationReport.model_validate(data)


def _unsupported_with_measured_h2():
    data = _hole_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["dimensions"].update(status="unsupported", items=[])
    return data


def test_reject_out_of_tolerance_h2_marked_pass_inside_overall_unsupported_report():
    data = _unsupported_with_measured_h2()
    hole = data["checks"]["hole_diameters"]["holes"][0]
    hole.update(actual_mm=8.051, delta_mm=0.051)
    _worker_a(data)["holes"][0]["diameter"] = 8.051
    _worker_b(data)["supplement"]["raw_holes"][0].update(diameter_mm=8.051, radius_mm=8.051 / 2)
    with pytest.raises(ValidationError, match="H2 status contradicts"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding(with_hole=True))
    hole["status"] = data["checks"]["hole_diameters"]["status"] = "fail"
    with pytest.raises(ValidationError, match="aggregation"):
        VerificationReport.model_validate(data)
    data.update(verdict="FAIL", exit_code=1)
    assert json.loads(serialize_report_json(VerificationReport.model_validate(data),
                                            spec_binding=_rect_binding(with_hole=True)))["exit_code"] == 1


def test_reject_flipped_blind_opening_marked_pass_inside_overall_unsupported_report():
    data = _unsupported_with_measured_h2()
    hole = data["checks"]["hole_positions"]["holes"][0]
    hole["actual_opening"] = _worker_b(data)["supplement"]["raw_holes"][0]["opening"] = "-Z"
    _worker_a(data)["holes"][0]["opening"] = "-Z"
    with pytest.raises(ValidationError, match="H2 status contradicts"):
        serialize_report_json(VerificationReport.model_validate(data), spec_binding=_rect_binding(with_hole=True))


@pytest.mark.parametrize("failure_fact_missing", [False, True], ids=["reason_only", "child_without_actual"])
def test_reject_fail_check_with_reason_only_or_missing_failure_fact(failure_fact_missing):
    data = _pass_data()
    data.update(verdict="FAIL", exit_code=1)
    dimensions = data["checks"]["dimensions"]
    dimensions.update(status="fail", reason="There was a failure", items=[])
    if failure_fact_missing:
        dimensions["items"] = [dict(name="thickness", status="fail", expected=12, tolerance=0.05)]
    with pytest.raises(ValidationError, match="traceable failure evidence|concrete measurement"):
        VerificationReport.model_validate(data)


def test_allow_missing_hole_fail_without_fabricated_coordinates():
    data = _hole_data()
    data.update(verdict="FAIL", exit_code=1)
    checks = data["checks"]
    checks["hole_positions"].update(status="fail", actual_count=0)
    checks["hole_positions"]["holes"][0].update(
        status="fail", issue_kind="missing", actual_xy_mm=None, actual_axis=None, actual_opening=None,
        actual_depth_mm=None, delta_x_mm=None, delta_y_mm=None, radial_delta_mm=None, delta_depth_mm=None,
    )
    checks["hole_diameters"]["status"] = "fail"
    checks["hole_diameters"]["holes"][0].update(status="fail", actual_mm=None, delta_mm=None)
    for job in data["worker_diagnostics"].values():
        job["observed_hole_count"] = 0
    _worker_a(data)["holes"] = []
    _worker_b(data)["supplement"]["raw_holes"] = []
    report = VerificationReport.model_validate(data)
    result = json.loads(serialize_report_json(report, spec_binding=_rect_binding(with_hole=True)))
    assert result["exit_code"] == 1
    assert result["checks"]["hole_positions"]["holes"][0]["actual_xy_mm"] is None
    assert result["checks"]["hole_diameters"]["holes"][0]["actual_mm"] is None
    checks["hole_positions"]["holes"][0]["actual_xy_mm"] = [60, 30]
    with pytest.raises(ValidationError, match="unmeasured"):
        VerificationReport.model_validate(data)


@pytest.mark.parametrize("field", ["actual_count", "volume_mm3", "outer_cylinder_is_full_360"])
def test_reject_not_run_check_carrying_actual_count_99_or_measured_values(field):
    data = _unsupported_with_measured_h2()
    key, extra = {
        "actual_count": ("hole_positions", {"actual_count": 99, "holes": [], "expected_count": None}),
        "volume_mm3": ("solid_validity", {"measured": {"volume_mm3": 100}, "items": []}),
        "outer_cylinder_is_full_360": ("dimensions", {field: True, "items": []}),
    }[field]
    data["checks"][key].update(status="not_run", **extra)
    with pytest.raises(ValidationError, match="did not run"):
        VerificationReport.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _REPORT_SCHEMA)


def test_reject_dual_source_hole_diameter_straddling_tolerance_in_partial_report():
    data = _unsupported_with_measured_h2()
    _worker_a(data)["holes"][0]["diameter"] = 8.05001
    _worker_b(data)["supplement"]["raw_holes"][0].update(diameter_mm=8.05, radius_mm=8.05 / 2)
    data["checks"]["hole_diameters"]["holes"][0].update(actual_mm=8.05, delta_mm=0.05)
    with pytest.raises(ValidationError, match="straddle"):
        VerificationReport.model_validate(data)


def _serialize(data, binding):
    return json.loads(serialize_report_json(VerificationReport.model_validate(data), spec_binding=binding))


def _bound_target(report, binding, batch):
    if not batch:
        return report, {"spec_binding": binding}
    reports = [VerificationReport.model_validate(_pass_data()), report]
    verdict, counts = summarize_batch(reports)
    target = BatchVerificationReport(verdict=verdict, exit_code=report.exit_code, counts=counts, reports=reports)
    return target, {"spec_bindings": [_rect_binding(), binding]}


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("update_thickness", [False, True], ids=["stale_thickness", "matching_thickness"])
def test_reject_outer_cylinder_matches_external_caps_true_when_top_cap_diff_exceeds_1e5(batch, update_thickness):
    data, binding = _legal_flange_data()
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, binding, batch)
    supplement = report.worker_diagnostics["worker_b"].observation["supplement"]
    supplement["external_top_cap_z_mm"] = 14.9995
    if update_thickness:
        supplement["external_cap_thickness_mm"] = 14.9995
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="matches_external_caps"):
            validate(target, **kwargs)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_reject_stale_external_cap_thickness_when_endpoints_are_present(batch):
    report = VerificationReport.model_validate(_pass_data())
    target, kwargs = _bound_target(report, _rect_binding(), batch)
    report.worker_diagnostics["worker_b"].observation["supplement"]["external_cap_thickness_mm"] = 12.00001
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="external_cap_thickness_mm"):
            validate(target, **kwargs)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("full", [True, False], ids=["full_360_true", "only_continuous_true"])
def test_reject_raw_hole_full_360_or_continuous_true_when_angular_coverage_is_359p95(batch, full):
    report = VerificationReport.model_validate(_hole_data())
    target, kwargs = _bound_target(report, _rect_binding(with_hole=True), batch)
    raw = report.worker_diagnostics["worker_b"].observation["supplement"]["raw_holes"][0]
    raw.update(angular_coverage_deg=359.95, is_full_360=full)
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="is_full_360|continuous_axial_wall"):
            validate(target, **kwargs)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(report.model_dump(mode="json"), _REPORT_SCHEMA)


@pytest.mark.parametrize(("key", "value"), [("diameter_mm", 8.00001), ("depth_mm", 6.00001)])
def test_reject_raw_hole_dimensions_inconsistent_with_radius_or_axial_span(key, value):
    data = _hole_data()
    _worker_b(data)["supplement"]["raw_holes"][0][key] = value
    with pytest.raises(ValueError, match=key):
        _serialize(data, _rect_binding(with_hole=True))


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_reject_solid_shells_closed_true_when_solid_shell_count_is_zero_for_one_solid(batch):
    report = VerificationReport.model_validate(_pass_data())
    target, kwargs = _bound_target(report, _rect_binding(), batch)
    report.worker_diagnostics["worker_b"].observation["supplement"]["solid_shell_count"] = 0
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="shell"):
            validate(target, **kwargs)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(report.model_dump(mode="json"), _REPORT_SCHEMA)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize(("solids", "solid_shells", "free_shells"), [(1, 1, 0), (0, 0, 1), (2, 2, 0)],
                         ids=["open_solid", "free_open_shell", "multiple_closed_solids"])
def test_valid_traceable_fail_reports_with_open_or_free_shells_still_pass_validation(
    batch, solids, solid_shells, free_shells,
):
    data = _pass_data()
    data.update(verdict="FAIL", exit_code=1)
    _worker_a(data)["solids"] = solids
    b = _worker_b(data)
    b["inspection"].update(solid_count=solids, shell_count=solid_shells + free_shells)
    closed = solids == 2
    b["supplement"].update(
        solid_shell_count=solid_shells, free_shell_count=free_shells, free_shells_closed=not free_shells,
        solid_shells_closed=closed, all_shells_closed=closed,
    )
    for diagnostic in data["worker_diagnostics"].values():
        diagnostic["observed_solid_count"] = solids
    topology = data["checks"]["topology"]
    topology["status"] = "fail"
    topology["measured"].update(solid_count=solids, shell_count=solid_shells + free_shells,
                                free_shell_count=free_shells, all_shells_closed=closed)
    for item in topology["items"]:
        if item["name"] == "solid_count" and solids != 1:
            item.update(status="fail", actual=solids, delta=solids - 1)
        if item["name"] == "closed_shell" and not closed:
            item.update(status="fail", actual=False, delta=-1)
    data["checks"]["solid_validity"].update(status="unsupported", items=[], measured={})
    # Preserve the independent topology FAIL without claiming hole or dimension
    # evidence from open shells or multiple solids.
    data["checks"]["dimensions"].update(status="unsupported", items=[])
    _set_hole_checks_unsupported(data, "No complete same-STEP single-solid evidence")
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, _rect_binding(), batch)
    validate_report_strict(target, **kwargs)
    assert json.loads(serialize_report_json(target, **kwargs))["exit_code"] == 1


def test_reject_flange_with_a_and_b_bbox_height_12_but_caps_and_report_thickness_15():
    contradictory, binding = _flange_data()
    assert _worker_a(contradictory)["outline"]["planes_z"] == [0, 12]
    assert _worker_b(contradictory)["inspection"]["bbox_mm"]["size_mm"][2] == 12
    assert _worker_b(contradictory)["supplement"]["external_cap_thickness_mm"] == 15
    with pytest.raises(ValueError, match="matches_external_caps"):
        _serialize(contradictory, binding)
    _worker_b(contradictory)["supplement"].update(external_bottom_cap_z_mm=0, external_top_cap_z_mm=15)
    with pytest.raises(ValueError, match=r"Dimension .* sources conflict"):
        _serialize(contradictory, binding)

    legal, binding = _legal_flange_data()
    assert _serialize(legal, binding)["exit_code"] == 0


def test_thickness_a_12p051_b_12_conflict_requires_unsupported():
    data = _pass_data()
    _worker_a(data)["outline"]["planes_z"][1] = 12.051
    items = data["checks"]["dimensions"]["items"]
    items.insert(0, items.pop())
    with pytest.raises(ValueError, match="thickness sources conflict beyond 0.001 mm and require UNSUPPORTED"):
        _serialize(data, _rect_binding())

    data["checks"]["dimensions"].update(status="unsupported", items=[], reason="Cap sources disagree")
    data.update(verdict="UNSUPPORTED", exit_code=3)
    assert _serialize(data, _rect_binding())["exit_code"] == 3


def test_thickness_sources_within_0p001_but_straddling_tolerance_require_unsupported():
    data = _pass_data()
    _set_observed_thickness(data, 12.05)
    data["checks"]["dimensions"]["items"][-1].update(actual=12.05, delta=0.05)
    _worker_a(data)["outline"]["planes_z"][1] = 12.0505
    items = data["checks"]["dimensions"]["items"]
    items.insert(0, items.pop())
    with pytest.raises(ValueError, match="thickness sources straddle tolerance and require UNSUPPORTED"):
        _serialize(data, _rect_binding())


def test_reject_inspection_bbox_extent_conflicting_with_exact_rectangular_extent():
    data = _pass_data()
    bbox = _worker_b(data)["inspection"]["bbox_mm"]
    bbox["max_mm"][0] = bbox["size_mm"][0] = 79.99
    with pytest.raises(ValueError, match="bbox_max_x sources conflict"):
        _serialize(data, _rect_binding())


@pytest.mark.parametrize(("key", "observed"), [("radius", 50.01), ("center", [0.01, 0])],
                         ids=["diameter", "radial_center"])
def test_reject_circular_outline_conflicting_with_b_outer_cylinder(key, observed):
    data, binding = _legal_flange_data()
    _worker_a(data)["outline"]["profiles"][0][key] = observed
    with pytest.raises(ValueError, match="sources conflict"):
        _serialize(data, binding)


@pytest.mark.parametrize(("field", "value", "message"), [
    ("matches_external_caps", False, "continuous_cap_to_cap"),
    ("angular_coverage_deg", 359.95, "is_full_360"),
    ("lateral_area_mm2", 4500, "is_full_360"),
], ids=["no_external_cap_match", "coverage_359p95", "incomplete_lateral_area"])
def test_reject_true_outer_cylinder_flags_contradicted_by_raw_observation(field, value, message):
    data, binding = _legal_flange_data()
    _worker_b(data)["supplement"]["outer_cylinders"][0][field] = value
    with pytest.raises(ValueError, match=message):
        _serialize(data, binding)


def test_reject_all_shells_closed_true_when_solid_shells_closed_false():
    data = _pass_data()
    _worker_b(data)["supplement"]["solid_shells_closed"] = False
    with pytest.raises(ValueError, match="all_shells_closed contradicts"):
        _serialize(data, _rect_binding())


def test_reject_all_shells_closed_with_zero_worker_b_solids():
    data = _pass_data()
    _worker_b(data)["inspection"]["solid_count"] = 0
    data["worker_diagnostics"]["worker_b"]["observed_solid_count"] = 0
    with pytest.raises(ValueError, match="zero solids"):
        _serialize(data, _rect_binding())


def _one_h1_binding(*, solid_count=1):
    spec = _valid_rect_spec()
    spec["holes"] = spec["holes"][:1]
    spec.setdefault("topology", {})["solid_count"] = solid_count
    return SpecBinding(spec=SpecificationV01.model_validate(spec), spec_sha256="b" * 64, spec_file="spec.json")


@pytest.mark.parametrize("verdict", ["UNSUPPORTED", "FAIL"])
@pytest.mark.parametrize("table", ["hole_positions", "hole_diameters"])
def test_reject_empty_local_hole_pass_for_one_required_hole_despite_partial_overall_verdict(verdict, table):
    data = _pass_data()
    if verdict == "FAIL":
        _failing_thickness(data)
    else:
        data.update(verdict="UNSUPPORTED", exit_code=3)
        data["checks"]["dimensions"].update(status="unsupported", items=[])
    positions = data["checks"]["hole_positions"]
    positions.update(expected_count=1, actual_count=0)
    if table == "hole_positions":
        data["checks"]["hole_diameters"]["status"] = "unsupported"
    else:
        positions.update(status="unsupported", expected_count=None, actual_count=None)
    with pytest.raises(ValueError, match=rf"passing {table}"):
        _serialize(data, _one_h1_binding())


@pytest.mark.parametrize("check", ["dimensions", "topology", "solid_validity"])
def test_reject_incomplete_local_non_hole_pass_inside_unsupported_report(check):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["hole_positions"]["status"] = "unsupported"
    data["checks"][check]["items"].pop(0)
    with pytest.raises(ValueError, match="measurement items"):
        _serialize(data, _rect_binding())


def _missing_h1_data(expected_count=None):
    data = _pass_data()
    data.update(verdict="FAIL", exit_code=1)
    checks = data["checks"]
    checks["dimensions"].update(status="unsupported", items=[])
    checks["hole_positions"].update(status="fail", expected_count=expected_count, actual_count=0, holes=[dict(
        hole_id="H1", status="fail", kind="through", expected_xy_mm=[20, 30], expected_axis=[0, 0, 1],
        position_tolerance_mm=0.05, issue_kind="missing", evidence_source="dual-source count deficit",
    )])
    checks["hole_diameters"].update(status="fail", holes=[dict(
        hole_id="H1", status="fail", expected_mm=10, tolerance_mm=0.05, evidence_source="linked missing H1",
    )])
    return data


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("expected_count", [None, 1], ids=["derived_only", "explicit"])
def test_reliable_missing_h1_fails_with_other_unsupported_check_preserved(batch, expected_count):
    data = _missing_h1_data(expected_count)
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, _one_h1_binding(), batch)
    validate_report_strict(target, **kwargs)
    result = json.loads(serialize_report_json(target, **kwargs))
    assert result["exit_code"] == 1
    if batch:
        result = result["reports"][1]
    assert result["checks"]["dimensions"]["status"] == "unsupported"
    missing = result["checks"]["hole_positions"]["holes"][0]
    assert (missing["hole_id"], missing["issue_kind"], missing["actual_xy_mm"]) == ("H1", "missing", None)
    assert result["checks"]["hole_diameters"]["holes"][0]["actual_mm"] is None


def test_reject_reliable_count_deficit_reported_only_as_unsupported_without_missing_fact():
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["hole_positions"].update(status="unsupported", expected_count=1, actual_count=0)
    data["checks"]["hole_diameters"]["status"] = "unsupported"
    with pytest.raises(ValueError, match="reliable count deficit requires missing-hole failure facts"):
        _serialize(data, _one_h1_binding())


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("actual_count", [None, 0], ids=["both_counts_omitted", "actual_count_explicit_zero"])
def test_reject_reliable_missing_hole_reported_as_unsupported_even_when_expected_count_is_omitted(batch, actual_count):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["hole_positions"].update(status="unsupported", expected_count=None, actual_count=actual_count)
    data["checks"]["hole_diameters"]["status"] = "unsupported"
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, _one_h1_binding(), batch)
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="reliable count deficit requires missing-hole failure facts"):
            validate(target, **kwargs)


_INSUFFICIENT_HOLE_OBSERVATIONS = (
    "crash", "timeout", "unsupported", "non_z", "count_disagreement", "multiple_solids",
    "different_digest", "invalid_solid", "missing_step_unit", "inch_step_unit",
)


def _make_hole_observations_insufficient(data, incomplete):
    diagnostics = data["worker_diagnostics"]
    b = _worker_b(data)
    if incomplete in {"crash", "timeout", "unsupported"}:
        diagnostics["worker_a"].update(status=incomplete, timed_out=incomplete == "timeout",
                                       observation=None, observed_hole_count=None, observed_solid_count=None)
    elif incomplete == "non_z":
        b["supplement"]["non_z_cylindrical_face_count"] = 1
    elif incomplete == "count_disagreement":
        b["supplement"]["raw_holes"] = [_raw_hole()]
        diagnostics["worker_b"]["observed_hole_count"] = 1
    elif incomplete == "multiple_solids":
        b["supplement"]["solid_shell_count"] = 2
        b["inspection"].update(solid_count=2, shell_count=2)
        diagnostics["worker_b"]["observed_solid_count"] = 2
    elif incomplete == "different_digest":
        diagnostics["worker_b"]["observed_step_sha256"] = "d" * 64
    elif incomplete == "invalid_solid":
        b["inspection"]["topology_valid"] = False
    elif incomplete == "missing_step_unit":
        data["inputs"]["step_length_unit"] = None
    else:
        data["inputs"]["step_length_unit"] = "inch"


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("incomplete", _INSUFFICIENT_HOLE_OBSERVATIONS)
def test_incomplete_worker_observations_allow_unsupported_without_inferring_missing_hole(batch, incomplete):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    for name, check in data["checks"].items():
        if name == "completeness":
            continue
        check.clear()
        check["status"] = "unsupported"
    _make_hole_observations_insufficient(data, incomplete)
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, _one_h1_binding(), batch)
    validate_report_strict(target, **kwargs)
    assert json.loads(serialize_report_json(target, **kwargs))["exit_code"] == 3


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("incomplete", _INSUFFICIENT_HOLE_OBSERVATIONS)
def test_reject_prefilled_missing_hole_fail_when_observations_are_insufficient(batch, incomplete):
    data = _missing_h1_data()
    for name in ("topology", "solid_validity"):
        data["checks"][name] = {"status": "unsupported"}
    report = VerificationReport.model_validate(data)
    target, kwargs = _bound_target(report, _one_h1_binding(), batch)
    _make_hole_observations_insufficient(data, incomplete)
    message = "Zero-hole missing failure requires complete same-STEP worker evidence"
    with pytest.raises(ValueError, match=message):
        VerificationReport.model_validate(data)
    # Mutate an already-constructed report so the strict validation and serializer each must recheck it.
    report.inputs = InputProvenance.model_validate(data["inputs"])
    report.worker_diagnostics = {
        name: WorkerDiagnostic.model_validate(value) for name, value in data["worker_diagnostics"].items()
    }
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match=message):
            validate(target, **kwargs)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_insufficient_hole_observation_preserves_independent_confirmed_fail_on_other_check(batch):
    data = _failing_thickness(_pass_data())
    _make_hole_observations_insufficient(data, "non_z")
    _set_hole_checks_unsupported(data, "Non-Z cylindrical observation prevents a reliable zero-hole count")
    target, kwargs = _bound_target(VerificationReport.model_validate(data), _one_h1_binding(), batch)
    validate_report_strict(target, **kwargs)
    result = json.loads(serialize_report_json(target, **kwargs))
    child = result["reports"][1] if batch else result
    assert result["exit_code"] == child["exit_code"] == 1
    assert child["checks"]["dimensions"]["status"] == "fail"
    _assert_hole_checks_unsupported(child)


def _set_hole_checks_unsupported(data, reason):
    for name in ("hole_positions", "hole_diameters"):
        data["checks"][name] = {"status": "unsupported", "reason": reason}


def _assert_hole_checks_unsupported(report):
    for name in ("hole_positions", "hole_diameters"):
        check = report["checks"][name]
        assert check["status"] == "unsupported"
        assert check["holes"] == []


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_reject_missing_hole_fail_when_spec_declares_solid_count_gt_1(batch):
    report = VerificationReport.model_validate(_missing_h1_data())
    target, kwargs = _bound_target(report, _one_h1_binding(solid_count=2), batch)
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="solid_count > 1"):
            validate(target, **kwargs)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_reject_passing_hole_checks_when_spec_declares_solid_count_gt_1(batch):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["topology"] = {"status": "unsupported"}
    target, kwargs = _bound_target(VerificationReport.model_validate(data), _one_h1_binding(solid_count=2), batch)
    for validate in (validate_report_strict, serialize_report_json):
        with pytest.raises(ValueError, match="solid_count > 1"):
            validate(target, **kwargs)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_multisolid_spec_allows_independent_topology_fail_exit_1_while_holes_remain_unsupported(batch):
    data = _pass_data()
    data.update(verdict="FAIL", exit_code=1)
    _set_hole_checks_unsupported(data, "v0.1 single-solid hole checks do not support solid_count > 1")
    data["checks"]["dimensions"] = {"status": "unsupported"}
    topology = data["checks"]["topology"]
    topology["status"] = "fail"
    solid_count = next(item for item in topology["items"] if item["name"] == "solid_count")
    solid_count.update(status="fail", expected=2, actual=1, delta=-1)
    target, kwargs = _bound_target(VerificationReport.model_validate(data), _one_h1_binding(solid_count=2), batch)
    validate_report_strict(target, **kwargs)
    result = json.loads(serialize_report_json(target, **kwargs))
    child = result["reports"][1] if batch else result
    assert result["exit_code"] == child["exit_code"] == 1
    assert [name for name, check in child["checks"].items() if check["status"] == "fail"] == ["topology"]
    _assert_hole_checks_unsupported(child)


@pytest.mark.parametrize(("a_index", "b_index"), [(0, 1), (0, 0), (1, 1)],
                         ids=["both_workers", "only_worker_a", "only_worker_b"])
def test_reject_cross_table_hole_source_index_aliasing_between_h2_position_and_h1_diameter(a_index, b_index):
    data, binding = _two_hole_data()
    data.update(verdict="FAIL", exit_code=1)
    positions = data["checks"]["hole_positions"]
    positions.update(status="unsupported", holes=[positions["holes"][0]])
    diameters = data["checks"]["hole_diameters"]
    item = diameters["holes"][1]
    item.update(status="fail", actual_mm=8, delta_mm=-2, worker_a_hole_index=a_index, worker_b_hole_index=b_index)
    diameters.update(status="fail", holes=[item])
    with pytest.raises(ValueError, match="Raw hole indices cannot be reused across tables"):
        _serialize(data, binding)


@pytest.mark.parametrize(("field", "index"), [("worker_a_hole_index", 1), ("worker_b_hole_index", 0)])
def test_reject_same_hole_id_conflicting_source_indices_across_position_and_diameter_tables(field, index):
    data, binding = _two_hole_data()
    data["checks"]["hole_diameters"]["holes"][0][field] = index
    with pytest.raises(ValueError, match="must reference the same raw hole pair"):
        _serialize(data, binding)


@pytest.mark.parametrize("verdict,code", [("PASS", 0), ("FAIL", 1), ("UNSUPPORTED", 3)])
@pytest.mark.parametrize("invariant", ["derived_flags", "local_pass", "shared_indices"])
@pytest.mark.parametrize("tampered", [False, True], ids=["valid", "rejected"])
def test_report_invariants_are_uniform_across_overall_verdicts(verdict, code, invariant, tampered):
    data, binding = _two_hole_data()
    data.update(verdict=verdict, exit_code=code)
    if verdict == "FAIL":
        # A confirmed envelope FAIL can coexist with valid hole evidence;
        # zero-volume geometry cannot, under the shared admission rule.
        dimensions = data["checks"]["dimensions"]
        dimensions["status"] = "fail"
        for item in dimensions["items"]:
            if item["name"] in {"length_x", "bbox_max_x"}:
                item.update(status="fail", actual=80.1, delta=0.1)
        for profile in _worker_a(data)["outline"]["profiles"]:
            for vertex in profile["vertices"]:
                if vertex[0] == 80:
                    vertex[0] = 80.1
        box = _worker_b(data)["inspection"]["bbox_mm"]
        box["max_mm"][0] = box["size_mm"][0] = 80.1
        _worker_b(data)["supplement"]["exact_bbox_max_mm"][0] = 80.1
    elif verdict == "UNSUPPORTED":
        data["checks"]["topology"].update(status="unsupported", items=[])
    if not tampered:
        assert _serialize(data, binding)["exit_code"] == code
        return
    if invariant == "derived_flags":
        _worker_b(data)["supplement"]["solid_shells_closed"] = False
        message = "all_shells_closed contradicts"
    elif invariant == "local_pass":
        data["checks"]["hole_diameters"]["holes"].pop()
        message = "passing hole_diameters check"
    else:
        data["checks"]["hole_diameters"]["holes"][1].update(worker_a_hole_index=0, worker_b_hole_index=1)
        message = "Position and diameter must reference the same raw hole pair"
    with pytest.raises(ValueError, match=message):
        _serialize(data, binding)


@pytest.mark.parametrize(("count", "value"), [("face_count", 6), ("edge_count", 12)])
def test_reject_passing_topology_without_a_declared_count_in_partial_report(count, value):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["dimensions"].update(status="unsupported", items=[])
    items = data["checks"]["topology"]["items"]
    data["checks"]["topology"]["items"] = [item for item in items if item["name"] != count]
    raw_spec = _valid_rect_spec()
    raw_spec.update(holes=[], topology={count: value})
    binding = SpecBinding(spec=SpecificationV01.model_validate(raw_spec), spec_sha256="b" * 64, spec_file="spec.json")
    with pytest.raises(ValueError, match="measurement items"):
        _serialize(data, binding)


def test_reject_extra_hole_reusing_a_matched_worker_b_index():
    data, binding = _two_hole_data()
    data.update(verdict="FAIL", exit_code=1)
    positions = data["checks"]["hole_positions"]
    positions.update(status="fail", extra_holes=[dict(
        actual_xy_mm=[60, 30], axis=[0, 0, 1], diameter_mm=8, kind="blind",
        worker_b_hole_index=1, evidence_source="Worker B",
    )])
    with pytest.raises(ValueError, match="Extra hole contradicts the referenced Worker B observation"):
        _serialize(data, binding)


@pytest.mark.parametrize(("field", "value"), [("solids", 2), ("valid", False)])
def test_local_topology_or_solid_validity_pass_cannot_ignore_contradicting_worker_a(field, value):
    data = _pass_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    data["checks"]["dimensions"].update(status="unsupported", items=[])
    _worker_a(data)[field] = value
    if field == "solids":
        data["worker_diagnostics"]["worker_a"]["observed_solid_count"] = value
    with pytest.raises(ValueError, match="cannot contradict Worker A"):
        _serialize(data, _rect_binding())


def test_unverified_hole_entry_cannot_claim_a_source_index():
    data, binding = _two_hole_data()
    data.update(verdict="UNSUPPORTED", exit_code=3)
    checks = data["checks"]["hole_diameters"]
    checks["status"] = "unsupported"
    item = checks["holes"][1]
    item.update(status="not_verified", actual_mm=None, delta_mm=None,
                worker_a_hole_index=0, worker_b_hole_index=1)
    with pytest.raises(ValueError, match="unmeasured check item"):
        _serialize(data, binding)


def test_pure_v01_report_omits_recessed_defaults_and_stays_bidirectional_compatible():

    data, binding = _two_hole_data()
    # Explicitly populate default recessed keys on dict-backed raw_holes to verify stripping.
    for raw in _worker_b(data)["supplement"]["raw_holes"]:
        raw.update(outer_diameter_mm=None, recess_depth_mm=None, recess_face_count=0, semi_angle_deg=None)

    report = VerificationReport.model_validate(data)
    serialized = json.loads(serialize_report_json(report, spec_binding=binding))

    pos_recess = {"expected_angle_deg", "actual_angle_deg", "delta_angle_deg", "angle_tolerance_deg"}
    dia_recess = {
        "expected_outer_diameter_mm",
        "actual_outer_diameter_mm",
        "delta_outer_diameter_mm",
        "outer_diameter_tolerance_mm",
    }
    raw_recess = {"outer_diameter_mm", "recess_depth_mm", "recess_face_count", "semi_angle_deg"}

    for hole in serialized["checks"]["hole_positions"]["holes"]:
        assert pos_recess.isdisjoint(hole)
    for hole in serialized["checks"]["hole_diameters"]["holes"]:
        assert dia_recess.isdisjoint(hole)
    for raw in serialized["worker_diagnostics"]["worker_b"]["observation"]["supplement"]["raw_holes"]:
        assert raw_recess.isdisjoint(raw)

    jsonschema.validate(serialized, _REPORT_SCHEMA)
    validate_report_strict(VerificationReport.model_validate(serialized), spec_binding=binding)

    # Also verify BatchVerificationReport strips non-recessed defaults identically.
    batch = BatchVerificationReport(
        deterministic=True,
        verdict=Verdict.PASS,
        exit_code=0,
        counts=summarize_batch([report])[1],
        reports=[report],
    )
    batch_serialized = json.loads(serialize_report_json(batch, spec_bindings=[binding]))
    batch_raw = batch_serialized["reports"][0]["worker_diagnostics"]["worker_b"]["observation"]["supplement"][
        "raw_holes"
    ]
    for raw in batch_raw:
        assert raw_recess.isdisjoint(raw)

    assert serialized["schema_version"] == "0.2"
    assert serialized["checks"]["completeness"]["mode"] == "open"
    assert serialized["checks"]["completeness"]["status"] == "not_verified"
