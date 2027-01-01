"""Check a CAD Witness wheel or smoke-test it from an isolated installation."""

import argparse
import base64
import configparser
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import sysconfig
import tomllib
from email.parser import BytesParser
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZipFile

NAME = "cad-witness"
INSTALL_PRIVACY = re.compile(
    rb"(?i)(?:\b[A-Z]:[\\/]+[A-Z0-9_.-]+[\\/]+[A-Z0-9_.-]+"
    rb"|(?<![A-Za-z0-9:])/(?:tmp|var|mnt|opt|usr|etc|root|home|Users)/[A-Za-z0-9_]"
    rb"|\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_.-]+|[a-z0-9.+_-]+@[a-z0-9.-]+\.[a-z]{2,})"
)
STEP_GENERATOR = """
import sys
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

writer = STEPControl_Writer()
Interface_Static.SetCVal_s("write.step.unit", "MM")
assert writer.Transfer(BRepPrimAPI_MakeBox(50, 40, 10).Shape(), STEPControl_AsIs) == IFSelect_RetDone
assert writer.Write(sys.argv[1]) == IFSelect_RetDone
"""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def requirement_key(requirement: str) -> tuple[str, tuple[str, ...]]:
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*(.*)", requirement)
    assert match is not None
    return match[1].lower(), tuple(sorted(part.strip() for part in match[2].split(",")))


def inspect_wheel(wheel: Path, project: Path) -> None:
    config = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    filename = re.fullmatch(r"cad_witness-(?P<version>[^-]+)-py3-none-any\.whl", wheel.name)
    assert filename is not None, wheel.name
    version = filename["version"]
    dist_info = f"cad_witness-{version}.dist-info"
    expected_code = {
        p.relative_to(project / "src").as_posix()
        for p in (project / "src/cad_witness").rglob("*.py")
    }
    metadata_names = {
        "METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD",
        "licenses/LICENSE", "licenses/THIRD-PARTY-NOTICES",
    }
    expected = expected_code | {f"{dist_info}/{name}" for name in metadata_names}
    record_name = f"{dist_info}/RECORD"
    with ZipFile(wheel) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert len(names) == len(set(names)) and set(names) == expected, sorted(set(names) ^ expected)
        for name in names:
            assert not INSTALL_PRIVACY.search(archive.read(name)), f"Private path or address in {name}"
        for name in expected_code:
            assert archive.read(name) == (project / "src" / name).read_bytes(), name
        for name in ("LICENSE", "THIRD-PARTY-NOTICES"):
            assert archive.read(f"{dist_info}/licenses/{name}") == (project / name).read_bytes()

        rows = list(csv.reader(io.StringIO(archive.read(record_name).decode("utf-8"))))
        assert len(rows) == len(names) and {row[0] for row in rows} == set(names)
        for name, digest, size in rows:
            if name == record_name:
                assert digest == size == ""
            else:
                raw = archive.read(name)
                actual = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")
                assert digest == f"sha256={actual}" and size == str(len(raw)), name

        metadata = BytesParser().parsebytes(archive.read(f"{dist_info}/METADATA"))
        assert metadata["Name"] == config["name"] == NAME
        assert metadata["Version"] == version
        assert metadata["Requires-Python"] == config["requires-python"] == ">=3.12"
        assert set(metadata.get_all("Classifier")) == set(config["classifiers"])
        assert "License :: OSI Approved :: Apache Software License" in metadata.get_all("Classifier")
        assert set(metadata.get_all("License-File")) == {"LICENSE", "THIRD-PARTY-NOTICES"}
        dependencies = [req for req in metadata.get_all("Requires-Dist") if ";" not in req]
        assert sorted(map(requirement_key, dependencies)) == sorted(map(requirement_key, config["dependencies"]))
        tags = BytesParser().parsebytes(archive.read(f"{dist_info}/WHEEL"))
        assert tags["Tag"] == "py3-none-any" and tags["Root-Is-Purelib"] == "true"
        entry_points = configparser.ConfigParser()
        entry_points.read_string(archive.read(f"{dist_info}/entry_points.txt").decode("utf-8"))
        assert dict(entry_points["console_scripts"]) == {
            NAME: "cad_witness.cli:main",
            "cad-witness-mcp": "cad_witness.mcp_server:main",
        }

    print(f"{wheel.name} SHA-256 {sha256(wheel)}")
    print(f"Verified {len(names)} wheel entries, RECORD digests, dependencies, and both license files.")
    print(f"{metadata['Name']} {metadata['Version']}, Python {metadata['Requires-Python']}, {tags['Tag']}")


def checked(*argv: str, cwd: Path) -> str:
    result = subprocess.run(argv, cwd=cwd, encoding="utf-8", errors="replace", capture_output=True, timeout=120)
    print(f"{Path(argv[0]).name} {argv[1]} exit={result.returncode}")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    if result.returncode:
        print(result.stdout, end="")
        result.check_returncode()
    return result.stdout


def smoke(project: Path, out: Path) -> None:
    from jsonschema import Draft202012Validator

    import cad_witness
    from cad_witness.constants import REPORT_SCHEMA_VERSION
    from cad_witness.engine import load_spec_binding
    from cad_witness.report_schema import VerificationReport, validate_report_strict

    assert not out.is_relative_to(project)
    assert not Path.cwd().is_relative_to(project)
    out.mkdir(parents=True, exist_ok=True)
    installed = distribution(NAME)
    site_packages = Path(sysconfig.get_path("purelib")).resolve(strict=True)
    module = Path(cad_witness.__file__).resolve(strict=True)
    assert module.is_relative_to(site_packages) and not module.is_relative_to(project)
    assert installed.version == cad_witness.__version__
    assert installed.locate_file("cad_witness/__init__.py").resolve(strict=True) == module
    print(f"Python {sys.version.split()[0]} loaded {module} from the wheel installation.")

    cli = Path(sys.executable).with_name("cad-witness.exe" if sys.platform == "win32" else "cad-witness")
    version = checked(str(cli), "--version", cwd=out)
    assert version.strip() == f"{NAME} {installed.version}"
    print(version.strip())
    help_text = checked(str(cli), "--help", cwd=out)
    assert "verify" in help_text
    print(help_text, end="")
    mcp_cli = Path(sys.executable).with_name("cad-witness-mcp.exe" if sys.platform == "win32" else "cad-witness-mcp")
    missing_extra = subprocess.run(
        [str(mcp_cli)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert missing_extra.returncode != 0
    assert missing_extra.stdout == ""
    assert "pip install" in missing_extra.stderr and "cad-witness[mcp]" in missing_extra.stderr
    assert "Traceback" not in missing_extra.stderr
    print(f"cad-witness-mcp without extra exited {missing_extra.returncode}: {missing_extra.stderr.strip()}")
    step, spec = out / "box.step", out / "box.json"
    checked(sys.executable, "-BIc", STEP_GENERATOR, str(step), cwd=out)
    spec.write_text(json.dumps({
        "schema_version": "0.1",
        "part_id": "WHEEL-SMOKE-BOX",
        "units": "mm",
        "coordinate_system": {
            "handedness": "right_handed",
            "datum_name": "plate_min_corner_bottom_z",
            "origin_mm": [0, 0, 0],
            "x_axis": [1, 0, 0], "y_axis": [0, 1, 0], "z_axis": [0, 0, 1],
        },
        "part_type": "rectangular_plate",
        "dimensions": {
            "length_x_mm": 50, "width_y_mm": 40, "thickness_mm": 10,
            "bbox_min_mm": [0, 0, 0], "tolerances": {"envelope_mm": 0.05, "thickness_mm": 0.05},
        },
        "holes": [],
    }, indent=2) + "\n", encoding="utf-8")

    report_raw = checked(
        str(cli), "verify", step.name, "--spec", spec.name, "--json", "--deterministic", cwd=out,
    )
    (out / "report.json").write_bytes(report_raw.encode("utf-8"))
    report = json.loads(report_raw)
    assert report["schema_version"] == REPORT_SCHEMA_VERSION
    schema_path = project / "schemas" / f"report.v{REPORT_SCHEMA_VERSION}.schema.json"
    schema = json.loads(schema_path.read_bytes())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(report)
    validate_report_strict(VerificationReport.model_validate(report), spec_binding=load_spec_binding(spec))
    assert report["exit_code"] == 0 and report["verdict"] == "PASS"
    assert report["tool_version"] == installed.version
    inputs = report["inputs"]
    assert inputs["part_id"] == "WHEEL-SMOKE-BOX" and inputs["step_length_unit"] == "mm"
    assert inputs["step_file"] == step.name and inputs["step_sha256"] == sha256(step)
    assert inputs["spec_file"] == spec.name and inputs["spec_sha256"] == sha256(spec)
    print(f"Bound PASS report. STEP SHA-256 {inputs['step_sha256']}, spec SHA-256 {inputs['spec_sha256']}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_parser = sub.add_parser("inspect")
    inspect_parser.add_argument("wheel", type=Path)
    smoke_parser = sub.add_parser("smoke")
    smoke_parser.add_argument("out", type=Path)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[2]
    if args.command == "inspect":
        inspect_wheel(args.wheel.resolve(strict=True), project)
    else:
        smoke(project, args.out.resolve())


if __name__ == "__main__":
    main()
