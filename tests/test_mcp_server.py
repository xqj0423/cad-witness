"""Acceptance and edge-case tests for the stdio MCP wrapper using a real MCP client."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp_types.version import LATEST_HANDSHAKE_VERSION
from test_phase2_engine import _hole, _spec, _step

from cad_witness import __version__
from cad_witness.spec_schema import export_spec_json_schema

ROOT = Path(__file__).resolve().parents[1]
FLANGE_STEP = ROOT / "examples" / "flange_100x15_6h" / "flange_100x15_6h.step"
FLANGE_SPEC = ROOT / "examples" / "flange_100x15_6h" / "flange_100x15_6h.spec.json"
DEFECTIVE_STEP = ROOT / "examples" / "motor-flange-closed-loop" / "artifacts" / "01_flange_defective.step"
DEFECTIVE_SPEC = (
    ROOT / "examples" / "motor-flange-closed-loop" / "specs" / "motor_flange_100x15_6x8_pcd80.spec.json"
)
DEFECTIVE_REPORT = ROOT / "examples" / "motor-flange-closed-loop" / "artifacts" / "01_report_defective.json"
CHECK_NAMES = ("dimensions", "hole_positions", "hole_diameters", "topology", "solid_validity", "completeness")
VERDICT_MAPPING = {
    "PASS": 0,
    "FAIL": 1,
    "INPUT_ERROR": 2,
    "UNSUPPORTED": 3,
    "INTERNAL_ERROR": 4,
}


def _server_params(*, args: list[str] | None = None) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=list(args) if args is not None else ["-m", "cad_witness.mcp_server"],
        cwd=str(ROOT),
    )


def _run_with_client(callback, *, params: StdioServerParameters | None = None):
    async def runner():
        async with Client(params or _server_params()) as client:
            return await callback(client)

    return asyncio.run(runner())


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _payload(result: Any) -> dict[str, Any]:
    assert result.is_error is False
    assert result.structured_content is not None
    return result.structured_content


def _text(result: Any) -> str:
    assert result.content
    return result.content[0].text


def _assert_input_error(result: Any, *, code: str | None = None, field: str | None = None) -> dict[str, Any]:
    payload = _payload(result)
    assert payload["verdict"] == "INPUT_ERROR"
    assert payload["exit_code"] == 2
    assert [check["status"] for check in payload["checks"]] == ["not_run"] * 6
    assert payload["errors"]
    if code is not None:
        assert payload["errors"][0]["code"] == code
    if field is not None:
        assert payload["errors"][0].get("field") == field
    assert "INPUT_ERROR" in payload["summary_text"]
    assert "INPUT_ERROR" in _text(result)
    return payload


def _assert_jsonrpc_line(line: str) -> dict[str, Any]:
    assert line.strip(), "stdout must not contain blank lines"
    message = json.loads(line)
    assert isinstance(message, dict)
    assert message.get("jsonrpc") == "2.0"
    if "method" in message:
        assert isinstance(message["method"], str)
    else:
        assert "id" in message
        assert ("result" in message) != ("error" in message)
    return message


def _worker_child_pids(server_pid: int) -> set[int]:
    """Return descendant worker subprocesses of the server, ignoring the interpreter chain."""
    try:
        import psutil
    except ImportError:  # pragma: no cover - fallback for minimal test environments
        if os.name == "nt":
            command = [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={server_pid}' | "
                "ForEach-Object { $_.ProcessId }",
            ]
            completed = subprocess.run(command, capture_output=True, text=True, timeout=30)
            assert completed.returncode == 0, completed.stderr
            return {int(line) for line in completed.stdout.splitlines() if line.strip().isdigit()}
        pids: set[int] = set()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
            except OSError:
                continue
            fields = stat.rsplit(")", 1)[1].split()
            if int(fields[1]) == server_pid:
                pids.add(int(entry.name))
        return pids
    try:
        descendants = psutil.Process(server_pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return set()
    workers: set[int] = set()
    for child in descendants:
        try:
            command = " ".join(child.cmdline())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if "cad_witness.workers." in command:
            workers.add(child.pid)
    return workers


def _wait_without_workers(server_pid: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        workers = _worker_child_pids(server_pid)
        if not workers:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"server process still has worker subprocesses: {sorted(workers)}")
        time.sleep(0.1)


class _RawStdioServer:
    """Minimal newline-delimited JSON-RPC client that reads raw stdout lines."""

    def __init__(self, tmp_path: Path) -> None:
        self._stderr_path = tmp_path / "raw-stderr.log"
        self._stderr_stream = self._stderr_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "cad_witness.mcp_server"],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_stream,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._queue: queue.Queue[str | None] = queue.Queue()
        self.lines: list[str] = []
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.append(line)
            self._queue.put(line)
        self._queue.put(None)

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)

    def request(
        self,
        request_id: int,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"timed out waiting for JSON-RPC response id={request_id}")
            line = self._queue.get(timeout=remaining)
            if line is None:
                raise AssertionError("server stdout closed before the expected response arrived")
            message = _assert_jsonrpc_line(line)
            if message.get("id") == request_id:
                assert "error" not in message, message.get("error")
                return message["result"]

    def close_stdin_and_wait(self, *, timeout: float = 30.0) -> int:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        return self.proc.wait(timeout=timeout)

    def finish(self) -> None:
        self._reader.join(timeout=5)
        assert not self._reader.is_alive()
        for line in self.lines:
            _assert_jsonrpc_line(line)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        self._stderr_stream.close()

    def cleanup(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()
        if not self._stderr_stream.closed:
            self._stderr_stream.close()

    @property
    def stderr_text(self) -> str:
        return self._stderr_path.read_text(encoding="utf-8", errors="replace")


def test_mcp_discovery_schemas_resource_and_capabilities() -> None:
    async def callback(client):
        tools = await client.list_tools()
        resources = await client.list_resources()
        schema_result = await client.read_resource("cad-witness://spec-schema")
        capabilities = await client.call_tool("get_capabilities", {})
        return tools, resources, schema_result, capabilities

    tools, resources, schema_result, capabilities = _run_with_client(callback)
    by_name = {tool.name: tool for tool in tools.tools}
    assert set(by_name) == {"verify_step", "get_capabilities"}

    verify = by_name["verify_step"]
    assert verify.description
    description = verify.description.lower()
    assert "five base checks" in description
    assert "completeness" in description.lower()
    assert "single-source" in description.lower()
    assert "does not edit step" in description
    assert "repair_hints" in description
    assert "current working directory" in description
    assert "unsupported" in description
    input_properties = verify.input_schema["properties"]
    assert set(input_properties) == {
        "step_path",
        "spec_path",
        "spec_json",
        "deterministic",
        "worker_timeout_s",
        "include_full_report",
        "report_output_path",
    }
    assert verify.input_schema["required"] == ["step_path"]
    assert input_properties["spec_json"]["type"] == "object"
    assert input_properties["worker_timeout_s"]["type"] == "number"
    output_properties = verify.output_schema["properties"]
    assert set(output_properties) == {
        "verdict",
        "exit_code",
        "summary_text",
        "checks",
        "failures",
        "unsupported",
        "unverified_items",
        "errors",
        "inputs",
        "repair_hints",
        "full_report",
    }
    assert set(output_properties["verdict"]["enum"]) == set(VERDICT_MAPPING)

    assert by_name["get_capabilities"].output_schema
    assert set(by_name["get_capabilities"].output_schema["properties"]) == {
        "tool_version",
        "spec_schema_version",
        "checks",
        "verdict_to_exit_code",
        "limitations",
    }

    assert [resource.uri for resource in resources.resources] == ["cad-witness://spec-schema"]
    content = schema_result.contents[0]
    assert content.mime_type == "application/json"
    assert json.loads(content.text) == export_spec_json_schema()

    caps = _payload(capabilities)
    assert caps["tool_version"] == __version__
    assert caps["spec_schema_version"]
    assert [check["name"] for check in caps["checks"]] == list(CHECK_NAMES)
    assert all(check["description"] for check in caps["checks"])
    assert caps["verdict_to_exit_code"] == VERDICT_MAPPING
    limitations = " ".join(caps["limitations"]).lower()
    assert len(caps["limitations"]) >= 4
    assert "±z" in limitations
    assert "occt" in limitations
    assert "seconds" in limitations
    assert "unsupported never equals pass" in limitations
    assert "five base checks" in limitations
    assert "completeness=open" in limitations
    assert "single-source" in limitations
    assert "hole_positions" in _text(capabilities)


def test_mcp_flange_pass_inline_spec_json_and_full_report_toggle() -> None:
    spec_obj = json.loads(FLANGE_SPEC.read_text(encoding="utf-8"))

    async def callback(client):
        pass_path = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_path": str(FLANGE_SPEC), "deterministic": True},
        )
        inline_full = await client.call_tool(
            "verify_step",
            {
                "step_path": str(FLANGE_STEP),
                "spec_json": spec_obj,
                "deterministic": True,
                "include_full_report": True,
            },
        )
        both = await client.call_tool(
            "verify_step",
            {
                "step_path": str(FLANGE_STEP),
                "spec_path": str(FLANGE_SPEC),
                "spec_json": spec_obj,
            },
        )
        neither = await client.call_tool("verify_step", {"step_path": str(FLANGE_STEP)})
        return pass_path, inline_full, both, neither

    pass_path, inline_full, both, neither = _run_with_client(callback)

    passed = _payload(pass_path)
    assert passed["verdict"] == "PASS"
    assert passed["exit_code"] == 0
    assert passed["repair_hints"] == []
    assert [check["name"] for check in passed["checks"]] == list(CHECK_NAMES)
    assert all(
        check["status"] == ("not_verified" if check["name"] == "completeness" else "pass")
        for check in passed["checks"]
    )
    assert all(check["summary"] for check in passed["checks"])
    assert passed["inputs"]["step_file"] == FLANGE_STEP.name
    assert passed["inputs"]["spec_file"] == FLANGE_SPEC.name
    assert passed["inputs"]["step_sha256"] == _sha256(FLANGE_STEP)
    assert passed["inputs"]["spec_sha256"] == _sha256(FLANGE_SPEC)
    assert "full_report" not in passed
    assert "PASS" in _text(pass_path)

    inline = _payload(inline_full)
    assert inline["verdict"] == passed["verdict"]
    assert inline["exit_code"] == passed["exit_code"]
    assert [(check["name"], check["status"]) for check in inline["checks"]] == [
        (check["name"], check["status"]) for check in passed["checks"]
    ]
    assert inline["repair_hints"] == []
    assert inline["inputs"]["step_file"] == FLANGE_STEP.name
    assert inline["inputs"]["spec_file"] == "inline-spec.json"
    assert inline["inputs"]["step_sha256"] == _sha256(FLANGE_STEP)
    canonical = (
        json.dumps(spec_obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    assert inline["inputs"]["spec_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert isinstance(inline["full_report"], dict)
    assert inline["full_report"]["verdict"] == "PASS"
    assert inline["full_report"]["exit_code"] == 0
    assert inline["full_report"]["inputs"]["spec_file"] == "inline-spec.json"
    assert inline["full_report"]["inputs"]["spec_sha256"] == inline["inputs"]["spec_sha256"]

    _assert_input_error(both, code="SPEC_INPUT_CONFLICT")
    _assert_input_error(neither, code="SPEC_INPUT_REQUIRED")


def test_mcp_h2_shift_fail_repair_hints_and_report_output(tmp_path: Path) -> None:
    output_report = tmp_path / "defective-report.json"

    async def callback(client):
        return await client.call_tool(
            "verify_step",
            {
                "step_path": str(DEFECTIVE_STEP),
                "spec_path": str(DEFECTIVE_SPEC),
                "deterministic": True,
                "report_output_path": str(output_report),
            },
        )

    fail_result = _run_with_client(callback)
    failed = _payload(fail_result)
    assert failed["verdict"] == "FAIL"
    assert failed["exit_code"] == 1
    assert len(failed["repair_hints"]) == 1
    hint = failed["repair_hints"][0]
    assert hint["check"] == "hole_positions"
    assert hint["item_id"] == "H2"
    assert hint["delta_x_mm"] == pytest.approx(1.0)
    assert hint["delta_y_mm"] == pytest.approx(math.sqrt(3.0))
    assert hint["radial_delta_mm"] == pytest.approx(2.0)
    assert hint["tolerance"] == pytest.approx(0.1)
    assert hint["hint"]

    cli_report = json.loads(DEFECTIVE_REPORT.read_text(encoding="utf-8"))
    cli_h2 = next(hole for hole in cli_report["checks"]["hole_positions"]["holes"] if hole["hole_id"] == "H2")
    assert hint["delta_x_mm"] == cli_h2["delta_x_mm"]
    assert hint["delta_y_mm"] == cli_h2["delta_y_mm"]
    assert hint["radial_delta_mm"] == cli_h2["radial_delta_mm"]
    assert hint["tolerance"] == cli_h2["position_tolerance_mm"]
    assert failed["failures"] and failed["failures"][0]["item_id"] == "H2"
    assert any(check["name"] == "hole_positions" and check["status"] == "fail" for check in failed["checks"])
    assert "FAIL" in _text(fail_result)

    assert output_report.is_file()
    written = json.loads(output_report.read_text(encoding="utf-8"))
    assert written["verdict"] == "FAIL"
    assert written["exit_code"] == 1
    assert written["inputs"]["step_file"] == DEFECTIVE_STEP.name
    assert written["inputs"]["spec_file"] == DEFECTIVE_SPEC.name
    assert written["inputs"]["step_sha256"] == _sha256(DEFECTIVE_STEP)
    assert written["inputs"]["spec_sha256"] == _sha256(DEFECTIVE_SPEC)
    written_h2 = next(hole for hole in written["checks"]["hole_positions"]["holes"] if hole["hole_id"] == "H2")
    assert written_h2["delta_x_mm"] == hint["delta_x_mm"]
    assert written_h2["delta_y_mm"] == hint["delta_y_mm"]
    assert written_h2["radial_delta_mm"] == hint["radial_delta_mm"]


def test_mcp_report_output_alias_and_missing_parent_errors(tmp_path: Path) -> None:
    step_copy = tmp_path / "step.step"
    spec_copy = tmp_path / "spec.json"
    step_copy.write_bytes(DEFECTIVE_STEP.read_bytes())
    spec_copy.write_bytes(DEFECTIVE_SPEC.read_bytes())
    step_hash_before = _sha256(step_copy)
    spec_hash_before = _sha256(spec_copy)

    async def callback(client):
        alias_step = await client.call_tool(
            "verify_step",
            {
                "step_path": str(step_copy),
                "spec_path": str(spec_copy),
                "report_output_path": str(step_copy),
            },
        )
        alias_spec = await client.call_tool(
            "verify_step",
            {
                "step_path": str(step_copy),
                "spec_path": str(spec_copy),
                "report_output_path": str(spec_copy),
            },
        )
        missing_parent = await client.call_tool(
            "verify_step",
            {
                "step_path": str(step_copy),
                "spec_path": str(spec_copy),
                "report_output_path": str(tmp_path / "missing-parent" / "report.json"),
            },
        )
        return alias_step, alias_spec, missing_parent

    alias_step, alias_spec, missing_parent = _run_with_client(callback)

    for result in (alias_step, alias_spec):
        payload = _assert_input_error(result, code="OUTPUT_INPUT_COLLISION", field="report_output_path")
        assert "report was not written" in payload["summary_text"].lower()
        assert "report was not written" in payload["errors"][0]["message"].lower()
    assert _sha256(step_copy) == step_hash_before
    assert _sha256(spec_copy) == spec_hash_before

    payload = _assert_input_error(missing_parent, code="OUTPUT_WRITE_ERROR", field="report_output_path")
    assert "report was not written" in payload["summary_text"].lower()
    assert "report was not written" in payload["errors"][0]["message"].lower()
    assert payload["verdict"] == "INPUT_ERROR"
    assert not (tmp_path / "missing-parent").exists()


def test_mcp_invalid_inputs_and_validation_edges(tmp_path: Path) -> None:
    spec_obj = json.loads(FLANGE_SPEC.read_text(encoding="utf-8"))
    bad_spec = tmp_path / "bad.spec.json"
    bad_spec.write_text("{not json", encoding="utf-8")
    non_mm_spec = json.loads(FLANGE_SPEC.read_text(encoding="utf-8"))
    non_mm_spec["units"] = "inch"
    non_mm_path = tmp_path / "non-mm.spec.json"
    non_mm_path.write_text(json.dumps(non_mm_spec), encoding="utf-8")

    async def callback(client):
        results = {}
        results["missing_step"] = await client.call_tool(
            "verify_step",
            {"step_path": str(tmp_path / "absent.step"), "spec_path": str(FLANGE_SPEC)},
        )
        results["bad_spec"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_path": str(bad_spec)},
        )
        results["non_mm"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_path": str(non_mm_path)},
        )
        results["step_dir"] = await client.call_tool(
            "verify_step",
            {"step_path": str(tmp_path), "spec_path": str(FLANGE_SPEC)},
        )
        results["spec_dir"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_path": str(tmp_path)},
        )
        results["spec_json_string"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_json": json.dumps(spec_obj)},
        )
        results["spec_json_plain_string"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_json": "not a JSON object"},
        )
        results["spec_json_missing_fields"] = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_json": {"schema_version": "0.1"}},
        )
        for label, timeout in (
            ("timeout_zero", 0),
            ("timeout_negative", -5),
            ("timeout_huge", 1e300),
            ("timeout_overflow_int", 10**400),
        ):
            results[label] = await client.call_tool(
                "verify_step",
                {
                    "step_path": str(FLANGE_STEP),
                    "spec_path": str(FLANGE_SPEC),
                    "worker_timeout_s": timeout,
                },
            )
        return results

    results = _run_with_client(callback)

    _assert_input_error(results["missing_step"], code="STEP_NOT_FOUND", field="step_file")
    _assert_input_error(results["bad_spec"], code="SPEC_PARSE_ERROR")
    _assert_input_error(results["non_mm"], code="SPEC_UNSUPPORTED_UNITS", field="units")
    _assert_input_error(results["step_dir"], code="STEP_NOT_FILE", field="step_file")
    _assert_input_error(results["spec_dir"], code="SPEC_NOT_FILE")

    for label in ("spec_json_string", "spec_json_plain_string"):
        payload = _assert_input_error(results[label], code="INVALID_SPEC_JSON", field="spec_json")
        assert "spec_json" in payload["errors"][0]["message"]
        assert "str" in payload["errors"][0]["message"]

    missing_fields = _assert_input_error(results["spec_json_missing_fields"], code="SPEC_SCHEMA_ERROR")
    assert missing_fields["errors"][0]["field"]
    assert "part_id" in json.dumps(missing_fields["errors"][0])

    for label in ("timeout_zero", "timeout_negative", "timeout_huge", "timeout_overflow_int"):
        payload = _assert_input_error(results[label], code="INVALID_WORKER_TIMEOUT", field="worker_timeout_s")
        assert "worker_timeout_s" in payload["errors"][0]["message"]


def test_mcp_unsupported_side_hole_is_structured_not_is_error(tmp_path: Path) -> None:
    step = tmp_path / "side-hole.step"
    spec_path = tmp_path / "side-hole.spec.json"
    _step(step, holes=[(20, 20, 4, None, None)], axis=(1, 0, 0))
    _spec(spec_path, [_hole("H1", 20, 20, 4)])

    async def callback(client):
        return await client.call_tool(
            "verify_step",
            {"step_path": str(step), "spec_path": str(spec_path), "deterministic": True},
        )

    result = _run_with_client(callback)
    payload = _payload(result)
    assert payload["verdict"] == "UNSUPPORTED"
    assert payload["exit_code"] == 3
    assert payload["unsupported"]
    assert all(item["reason"] for item in payload["unsupported"])
    assert any(
        item["check"] == "hole_positions" and item["reason"] for item in payload["unsupported"]
    )
    assert any(check["name"] == "hole_positions" and check["status"] == "unsupported" for check in payload["checks"])
    assert "UNSUPPORTED" in payload["summary_text"]
    assert "UNSUPPORTED" in _text(result)


def test_mcp_concurrent_verify_calls_are_serialized_without_crosstalk() -> None:
    async def callback(client):
        pass_task = asyncio.create_task(
            client.call_tool(
                "verify_step",
                {"step_path": str(FLANGE_STEP), "spec_path": str(FLANGE_SPEC), "deterministic": True},
            )
        )
        fail_task = asyncio.create_task(
            client.call_tool(
                "verify_step",
                {"step_path": str(DEFECTIVE_STEP), "spec_path": str(DEFECTIVE_SPEC), "deterministic": True},
            )
        )
        return await asyncio.gather(pass_task, fail_task)

    pass_result, fail_result = _run_with_client(callback)
    passed = _payload(pass_result)
    failed = _payload(fail_result)
    assert passed["verdict"] == "PASS"
    assert passed["exit_code"] == 0
    assert passed["repair_hints"] == []
    assert passed["inputs"]["step_file"] == FLANGE_STEP.name
    assert passed["inputs"]["spec_file"] == FLANGE_SPEC.name
    assert failed["verdict"] == "FAIL"
    assert failed["exit_code"] == 1
    assert len(failed["repair_hints"]) == 1
    assert failed["repair_hints"][0]["item_id"] == "H2"
    assert failed["inputs"]["step_file"] == DEFECTIVE_STEP.name
    assert failed["inputs"]["spec_file"] == DEFECTIVE_SPEC.name


def test_mcp_internal_error_is_structured_and_does_not_write_report(tmp_path: Path) -> None:
    script = tmp_path / "faulty_server.py"
    report_path = tmp_path / "internal-report.json"
    secret_path = tmp_path / "private" / "engine-detail"
    script.write_text(
        textwrap.dedent(
            f"""\
            import cad_witness.mcp_server as mcp_server

            def _raise_engine(*args, **kwargs):
                raise RuntimeError("synthetic engine failure at " + {str(secret_path)!r})

            mcp_server.engine_verify_step = _raise_engine
            raise SystemExit(mcp_server.main())
            """
        ),
        encoding="utf-8",
    )

    async def callback(client):
        with_output = await client.call_tool(
            "verify_step",
            {
                "step_path": str(FLANGE_STEP),
                "spec_path": str(FLANGE_SPEC),
                "report_output_path": str(report_path),
            },
        )
        without_output = await client.call_tool(
            "verify_step",
            {"step_path": str(FLANGE_STEP), "spec_path": str(FLANGE_SPEC)},
        )
        return with_output, without_output

    with_output, without_output = _run_with_client(callback, params=_server_params(args=[str(script)]))

    for result in (with_output, without_output):
        payload = _payload(result)
        assert payload["verdict"] == "INTERNAL_ERROR"
        assert payload["exit_code"] == 4
        assert [check["status"] for check in payload["checks"]] == ["not_run"] * 6
        assert payload["failures"] == []
        assert payload["unsupported"] == []
        assert payload["repair_hints"] == []
        assert payload["errors"][0]["code"] == "RuntimeError"
        assert payload["inputs"]["step_file"] == FLANGE_STEP.name
        assert payload["inputs"]["spec_file"] == FLANGE_SPEC.name
        assert payload["inputs"]["step_sha256"] == _sha256(FLANGE_STEP)
        assert payload["inputs"]["spec_sha256"] == _sha256(FLANGE_SPEC)
        serialized = json.dumps(payload)
        assert "Traceback" not in serialized
        assert str(secret_path) not in serialized
        assert str(secret_path) not in payload["summary_text"]
        assert "INTERNAL_ERROR" in payload["summary_text"]
        assert "INTERNAL_ERROR" in _text(result)
        assert "full_report" not in payload

    with_payload = _payload(with_output)
    assert "report was not written" in with_payload["summary_text"].lower()
    assert not report_path.exists()


def test_mcp_raw_stdio_stdout_purity_sequential_calls_and_stdin_close(tmp_path: Path) -> None:
    server = _RawStdioServer(tmp_path)
    try:
        init = server.request(
            1,
            "initialize",
            {
                "protocolVersion": LATEST_HANDSHAKE_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "cad-witness-raw-test", "version": "0.1"},
            },
        )
        assert init["serverInfo"]["name"] == "cad-witness"
        server.notify("notifications/initialized")

        pass_result = server.request(
            2,
            "tools/call",
            {
                "name": "verify_step",
                "arguments": {
                    "step_path": str(FLANGE_STEP),
                    "spec_path": str(FLANGE_SPEC),
                    "deterministic": True,
                },
            },
        )
        pass_payload = pass_result["structuredContent"]
        assert pass_payload["verdict"] == "PASS"
        assert pass_payload["exit_code"] == 0
        _wait_without_workers(server.proc.pid)

        fail_result = server.request(
            3,
            "tools/call",
            {
                "name": "verify_step",
                "arguments": {
                    "step_path": str(DEFECTIVE_STEP),
                    "spec_path": str(DEFECTIVE_SPEC),
                    "deterministic": True,
                },
            },
        )
        fail_payload = fail_result["structuredContent"]
        assert fail_payload["verdict"] == "FAIL"
        assert fail_payload["exit_code"] == 1
        assert fail_payload["repair_hints"][0]["item_id"] == "H2"
        _wait_without_workers(server.proc.pid)

        returncode = server.close_stdin_and_wait(timeout=30)
        assert returncode == 0
        server.finish()
        assert len(server.lines) >= 3
        for line in server.lines:
            message = _assert_jsonrpc_line(line)
            assert message["jsonrpc"] == "2.0"
        assert "Traceback" not in server.stderr_text
    finally:
        server.cleanup()


def test_mcp_missing_extra_entrypoint_prints_hint_without_traceback(tmp_path: Path) -> None:
    """Run the installed console script with mcp shadowed to raise ModuleNotFoundError."""
    scripts_dir = Path(sys.executable).parent
    executable = scripts_dir / ("cad-witness-mcp.exe" if os.name == "nt" else "cad-witness-mcp")
    assert executable.is_file(), f"missing console entry point: {executable}"
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    (blocker / "mcp.py").write_text("raise ModuleNotFoundError(\"No module named 'mcp'\")\n", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(blocker) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [str(executable)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "pip install" in completed.stderr
    assert "cad-witness[mcp]" in completed.stderr
    assert "mcp>=2.4.1,<2.5" in completed.stderr
    assert "Traceback" not in completed.stderr
