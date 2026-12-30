"""Batch worker lifecycle through the CLI and actual child processes."""

import hashlib
import json
from pathlib import Path

import pytest
from test_cli_skeleton import _make_minimal_step, _write_valid_spec

from cad_witness import cli, engine
from cad_witness.workers import reuse


def _cases(tmp_path):
    first, second = tmp_path / "first.step", tmp_path / "second.step"
    _make_minimal_step(first)
    second.write_bytes(first.read_bytes().replace(b"HEADER;", b"HEADER;\n/* second input */", 1))
    paths = []
    for i, step in enumerate((first, second, first)):
        spec = tmp_path / f"spec{i}.json"
        _write_valid_spec(spec)
        data = json.loads(spec.read_bytes())
        data["part_id"] = f"CASE-{i}"
        if i == 1:
            data["dimensions"]["thickness_mm"] = 11
        spec.write_text(json.dumps(data), encoding="utf-8")
        paths.append((step, spec))
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([{"step": s.name, "spec": p.name} for s, p in paths]), encoding="utf-8")
    return paths, manifest


def _track_launches(monkeypatch):
    original = reuse._WorkerChannel.__init__
    launches = []

    def observe(channel, module, env):
        original(channel, module, env)
        launches.append((module, channel.process))

    monkeypatch.setattr(reuse._WorkerChannel, "__init__", observe)
    return launches


def test_deterministic_batch_reuses_two_isolated_workers_without_cross_case_leaks(tmp_path, monkeypatch, capsys):
    paths, manifest = _cases(tmp_path)
    launches = _track_launches(monkeypatch)
    command = ["verify", "--batch", str(manifest), "--deterministic", "--json"]
    assert cli.main(command) == 1
    first = capsys.readouterr().out
    assert len(launches) == 2
    assert {module.rsplit(".", 1)[-1] for module, _ in launches} == {"worker_a", "worker_b"}
    assert len({p.pid for _, p in launches}) == 2
    assert all(p.poll() == 0 for _, p in launches)

    assert cli.main(command) == 1
    assert capsys.readouterr().out == first
    reports = json.loads(first)["reports"]
    for i, (step, spec) in enumerate(paths):
        expected = (0, 1, 0)[i]
        assert reports[i]["inputs"]["step_sha256"] == hashlib.sha256(step.read_bytes()).hexdigest()
        assert reports[i]["inputs"]["spec_sha256"] == hashlib.sha256(spec.read_bytes()).hexdigest()
        assert cli.main(["verify", str(step), "--spec", str(spec), "--deterministic", "--json"]) == expected
        assert json.loads(capsys.readouterr().out) == reports[i]


@pytest.mark.parametrize(("fault", "status"), [("crash", "crash"), ("timeout", "timeout")])
def test_batch_recovers_after_actual_worker_failure_without_retrying_failed_case(
    tmp_path, monkeypatch, capsys, fault, status,
):
    paths, manifest = _cases(tmp_path)
    launches = _track_launches(monkeypatch)
    original = cli.verify_step
    worker_a = engine.run_worker_a

    def fail_worker_a(*args, **kwargs):
        return worker_a(*args, **kwargs, extra_env={"CAD_WITNESS_TEST_FAULT_A": fault})

    def verify_with_fault(step: Path, spec: Path, **kwargs):
        if spec == paths[1][1]:
            # Change only the A channel's environment for this request in a real child.
            with monkeypatch.context() as scoped:
                scoped.setattr(engine, "run_worker_a", fail_worker_a)
                if fault == "timeout":
                    kwargs["worker_timeout_s"] = 9.0
                return original(step, spec, **kwargs)
        return original(step, spec, **kwargs)

    monkeypatch.setattr(cli, "verify_step", verify_with_fault)
    assert cli.main(["verify", "--batch", str(manifest), "--deterministic", "--json"]) == 3
    reports = json.loads(capsys.readouterr().out)["reports"]
    assert [r["exit_code"] for r in reports] == [0, 3, 0]
    diagnosis = reports[1]["worker_diagnostics"]["worker_a"]
    assert diagnosis["status"] == status
    assert diagnosis["timed_out"] is (fault == "timeout")
    assert reports[1]["worker_diagnostics"]["worker_b"]["status"] == "ok"
    assert sum(module.endswith("worker_a") for module, _ in launches) == 3
    assert sum(module.endswith("worker_b") for module, _ in launches) == 1
    assert all(process.poll() is not None for _, process in launches)


@pytest.mark.parametrize("failure", ["hang", "exit"])
def test_transport_discards_a_failed_process_when_the_environment_does_not_change(tmp_path, failure):
    import os
    import subprocess

    (tmp_path / "worker_lifecycle_fixture.py").write_text(
        "import os, sys, time\n"
        "for line in sys.stdin.buffer:\n"
        "    if line.strip() == b'hang':\n"
        "        time.sleep(60)\n"
        "    if line.strip() == b'exit':\n"
        "        sys.exit(29)\n"
        "    print(os.getpid(), flush=True)\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONPATH=str(tmp_path))
    module = "worker_lifecycle_fixture"
    with reuse.BatchWorkers() as workers:
        healthy = workers.request(module, b"one", 20, env)
        if failure == "hang":
            with pytest.raises(subprocess.TimeoutExpired):
                workers.request(module, b"hang", 0.25, env)
        else:
            failed = workers.request(module, b"exit", 20, env)
            assert failed.returncode == 29
        next_case = workers.request(module, b"three", 20, env)
    assert healthy.returncode == next_case.returncode == 0
    assert healthy.stdout.strip().isdigit() and next_case.stdout.strip().isdigit()
    assert next_case.stdout != healthy.stdout
