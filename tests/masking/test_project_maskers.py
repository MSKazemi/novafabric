"""The project's ``.novafabric/masking.yaml`` outside ``nova capture`` (ADR-0135).

Mocked and intervention replay capsules, ``nova experiment run`` capsules and runs
started through ``novacap`` read the same project config capture reads, and fail
closed the same way, before the workload runs.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.daemon import client
from novafabric.daemon.protocol import read_frame, send_fds, write_frame
from novafabric.daemon.worker import run_worker
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.masking import MaskingPipeline
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags

# Only the configured masker knows this value: no built-in rule redacts an address.
EMAIL = "alice.smith@example.com"
MASKED = "[MASKED:email]"
_EXPERIMENT_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "experiment.schema.json"

_GOOD = (
    "masking:\n"
    "  enabled: true\n"
    "  maskers:\n"
    "    - id: novafabric.masking.examples:EmailMasker\n"
    "      timeout_ms: 30000\n"
)
_BROKEN = {
    "invalid-yaml": "masking: [unclosed\n",
    "unloadable-masker": (
        "masking:\n  enabled: true\n  maskers:\n    - id: no_such_package.maskers:Nope\n"
    ),
}


def _configure(project: Path, text: str = _GOOD) -> None:
    (project / ".novafabric").mkdir(parents=True, exist_ok=True)
    (project / ".novafabric" / "masking.yaml").write_text(text)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _files_holding(root: Path, needle: str) -> list[str]:
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and needle.encode() in p.read_bytes()
    )


def _proof(capsule_dir: Path) -> dict[str, Any]:
    proof: dict[str, Any] = json.loads((capsule_dir / "redaction-proof.json").read_text())
    return proof


def _captured(tmp_path: Path, code: str) -> Path:
    """A capsule captured with no masking, so only the replay can mask."""
    result = CaptureOrchestrator(base_dir=tmp_path / "source").run(
        command=[sys.executable, "-c", code]
    )
    assert result.exit_code == 0
    return result.capsule_dir


def _replay(tmp_path: Path, capsule: Path, **flags: Any) -> tuple[Any, Path]:
    base = tmp_path / "replays"
    result = ReplayEngine(capsule_dir=capsule, flags=ReplayFlags(**flags), base_dir=base).run()
    return result, base / result.replay_id


def _stream_checks(result: Any) -> dict[str, Any]:
    return {c["name"]: c for c in result.fidelity["checks"] if c["name"].startswith("std")}


# ── mocked replay ────────────────────────────────────────────────────────────


def test_a_mocked_replay_capsule_is_masked(tmp_path: Path, project: Path) -> None:
    capsule = _captured(tmp_path, f"print('mail {EMAIL}')")
    _configure(project)

    result, result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.replay_capsule_ref == "capsule.yaml"
    assert _files_holding(result_dir, EMAIL) == []
    assert MASKED in (result_dir / "outputs" / "stdout.txt").read_text()
    assert MASKED in (result_dir / "capsule.yaml").read_text()  # the recorded argv
    proof = _proof(result_dir)
    assert proof["masker_errors"] == []
    assert any(f["target_ref"].startswith("outputs/stdout.txt") for f in proof["masker_findings"])
    # A masked stream is not compared with an unmasked one: neither equal nor different.
    assert {c["equal"] for c in _stream_checks(result).values() if c["name"] != "stderr_sha256"} == {
        None
    }
    assert result.fidelity["verdict"] == "not_compared"


# Prints EMAIL without the command holding it: a masked argv is not replayed.
_PRINT_ASSEMBLED = (
    "print('mail alice' + chr(46) + 'smith' + chr(64) + 'example' + chr(46) + 'com')"
)


def test_a_stream_masked_at_capture_is_not_compared(tmp_path: Path, project: Path) -> None:
    _configure(project)
    orch_result = CliRunner().invoke(
        app,
        ["capture", "--output-dir", str(tmp_path / "source"),
         sys.executable, "-c", _PRINT_ASSEMBLED],
    )
    assert orch_result.exit_code == 0, orch_result.output
    (capsule,) = [p for p in (tmp_path / "source").iterdir() if p.is_dir()]

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked")

    stdout = _stream_checks(result)["stdout_sha256"]
    assert stdout["equal"] is None
    assert "masker" in stdout["note"]


def test_without_a_config_a_replay_is_unchanged(tmp_path: Path, project: Path) -> None:
    capsule = _captured(tmp_path, f"print('mail {EMAIL}')")

    result, result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert EMAIL in (result_dir / "outputs" / "stdout.txt").read_text()
    assert "masker_findings" not in _proof(result_dir)
    assert _stream_checks(result)["stdout_sha256"]["equal"] is True


def test_a_config_is_never_taken_from_the_capsule_or_the_work_directory(
    tmp_path: Path, project: Path
) -> None:
    """A server replay passes ``work_dir``: only its own directory's config counts."""
    capsule = _captured(tmp_path, f"print('mail {EMAIL}')")
    work = tmp_path / "work"
    work.mkdir()
    for elsewhere in (capsule, work):
        _configure(elsewhere, _BROKEN["invalid-yaml"])

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="mocked"),
        base_dir=tmp_path / "replays", work_dir=work,
    ).run()

    assert result.status == "success", result.error


# ── intervention replay ──────────────────────────────────────────────────────


def _recorded_capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-int"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": "run-int"}))
    (capsule / "model-calls.jsonl").write_text(json.dumps({
        "model_call_id": "m1",
        "gen_ai.request.messages": [{"role": "user", "content": "hello"}],
        "gen_ai.response.choices": [
            {"index": 0, "message": {"role": "assistant", "content": "hi"}}
        ],
    }) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps(
        {"tool_call_id": "t1", "tool_name": "db", "arguments": {}, "result": {"rows": 3}}
    ) + "\n")
    return capsule


def _spec(tmp_path: Path, *, check: dict[str, Any]) -> Path:
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.dump({
        "target": {"stream": "tool-calls", "event_index": 0},
        "replace_tool_result": {"owner": EMAIL},
        "checks": [check],
    }))
    return spec


def _check(*, fatal: bool, contains: str) -> dict[str, Any]:
    return {
        "name": f"owner is {EMAIL}", "event_index": 0, "field": "result.owner",
        "contains": contains, "fatal": fatal,
    }


def test_an_intervention_capsule_and_its_result_are_masked(
    tmp_path: Path, project: Path
) -> None:
    capsule = _recorded_capsule(tmp_path)
    _configure(project)

    result, result_dir = _replay(
        tmp_path, capsule, mode="intervention",
        intervention_file=_spec(tmp_path, check=_check(fatal=False, contains=EMAIL)),
    )

    assert result.status == "success"
    assert _files_holding(result_dir, EMAIL) == []
    assert MASKED in (result_dir / "tool-calls.jsonl").read_text()
    assert MASKED in (result_dir / "replay_result.yaml").read_text()
    assert _proof(result_dir)["masker_findings"]
    assert EMAIL not in json.dumps(result.as_dict())


def test_a_result_with_no_capsule_is_masked(tmp_path: Path, project: Path) -> None:
    capsule = _recorded_capsule(tmp_path)
    _configure(project)

    result, result_dir = _replay(
        tmp_path, capsule, mode="intervention",
        intervention_file=_spec(tmp_path, check=_check(fatal=True, contains="someone else")),
    )

    assert result.error is not None and result.error["type"] == "FatalCheckFailed"
    assert _files_holding(result_dir, EMAIL) == []
    assert EMAIL not in json.dumps(result.as_dict())


# ── fail closed ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("broken", list(_BROKEN))
@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_broken_config_stops_a_replay_before_the_workload(
    tmp_path: Path, project: Path, mode: str, broken: str
) -> None:
    marker = tmp_path / "ran"
    capsule = _captured(tmp_path, f"open({str(marker)!r}, 'w').close()")
    marker.unlink()
    with (capsule / "tool-calls.jsonl").open("a") as fh:
        fh.write(json.dumps({"tool_call_id": "t1", "tool_name": "db", "result": {}}) + "\n")
    _configure(project, _BROKEN[broken])
    args = ["replay", str(capsule), "--mode", mode, "--output-dir", str(tmp_path / "replays")]
    if mode == "intervention":
        spec = tmp_path / "spec.yaml"
        spec.write_text(yaml.dump({
            "target": {"stream": "tool-calls", "event_index": 0},
            "replace_tool_result": {"rows": 0},
        }))
        args += ["--intervention-file", str(spec)]

    cli = CliRunner().invoke(app, args)

    assert cli.exit_code == 2, cli.output
    assert "Masking pipeline error" in cli.output
    assert not marker.exists()
    (result_dir,) = list((tmp_path / "replays").iterdir())
    assert [p.name for p in result_dir.iterdir()] == ["replay_result.yaml"]


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_failed_masking_step_leaves_no_unmasked_replay_file(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    capsule = (
        _captured(tmp_path, f"print('mail {EMAIL}')")
        if mode == "mocked" else _recorded_capsule(tmp_path)
    )
    _configure(project)

    def boom(self: MaskingPipeline, *args: Any, **kwargs: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(MaskingPipeline, "run", boom)
    flags: dict[str, Any] = {"mode": mode}
    if mode == "intervention":
        flags["intervention_file"] = _spec(tmp_path, check=_check(fatal=False, contains=EMAIL))

    _result, result_dir = _replay(tmp_path, capsule, **flags)

    left = sorted(p.name for p in result_dir.rglob("*") if p.is_file())
    assert [n for n in left if not n.startswith(".")] == ["replay_result.yaml"]
    assert _files_holding(result_dir, EMAIL) == []


# ── nova experiment run ──────────────────────────────────────────────────────


def _dataset(tmp_path: Path) -> Path:
    path = tmp_path / "items.jsonl"
    rows = [{"item_id": "a", "input": EMAIL}, {"item_id": "b", "input": EMAIL}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_experiment_capsules_are_masked(tmp_path: Path, project: Path) -> None:
    _configure(project)

    experiment = run_experiment(
        load_dataset(_dataset(tmp_path)),
        [sys.executable, "-c", "print('mail {input}')"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub@1.0.0"),
        runs_dir=tmp_path / "runs",
    )

    assert [r.status.value for r in experiment.runs] == ["ok", "ok"]
    assert _files_holding(tmp_path / "runs", EMAIL) == []
    proofs = [_proof(Path(r.capsule_ref)) for r in experiment.runs]
    assert all(p["masker_findings"] and not p["masker_errors"] for p in proofs)
    # One pipeline per capsule: equal values must not link two capsules by hash.
    hashes = [{f["match_hash"] for f in p["masker_findings"]} for p in proofs]
    assert hashes[0].isdisjoint(hashes[1])


def test_an_item_whose_output_was_masked_is_not_scored(tmp_path: Path, project: Path) -> None:
    _configure(project)
    path = tmp_path / "items.jsonl"
    rows = [
        {"item_id": "would-fail", "input": EMAIL, "expected": f"mail {EMAIL}"},
        {"item_id": "would-pass", "input": EMAIL, "expected": f"mail {MASKED}"},
        {"item_id": "untouched", "input": "plain", "expected": "mail plain"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    cli = CliRunner().invoke(
        app,
        ["experiment", "run", "--dataset", str(path), "--target", "stub@1.0.0",
         "--runs-dir", str(tmp_path / "runs"), "--experiments-dir", str(tmp_path / "exp"),
         "--", sys.executable, "-c", "print('mail {input}')"],
    )

    assert cli.exit_code == 0, cli.output
    assert "not scored: 2" in cli.output
    (record_path,) = list((tmp_path / "exp").glob("*.json"))
    record = json.loads(record_path.read_text())
    schema = json.loads(_EXPERIMENT_SCHEMA.read_text())
    assert list(Draft202012Validator(schema).iter_errors(record)) == []
    runs = {r["item_id"]: r for r in record["runs"]}
    for item_id in ("would-fail", "would-pass"):
        assert runs[item_id]["status"] == "ok"
        assert runs[item_id]["score_ids"] == []
        assert runs[item_id]["not_scored"] == "masked_output"
        assert not (Path(runs[item_id]["capsule_ref"]) / "scores.jsonl").exists()
    assert "not_scored" not in runs["untouched"]
    (aggregate,) = record["aggregate"]
    assert (aggregate["n"], aggregate["value"]) == (1, 1.0)

    shown = CliRunner().invoke(
        app,
        ["experiment", "show", record["experiment_id"], "--experiments-dir",
         str(tmp_path / "exp")],
    )
    assert shown.exit_code == 0, shown.output
    assert shown.output.count("not scored: masked_output") == 2


@pytest.mark.parametrize("broken", list(_BROKEN))
def test_a_broken_config_stops_an_experiment_before_the_workload(
    tmp_path: Path, project: Path, broken: str
) -> None:
    marker = tmp_path / "ran"
    _configure(project, _BROKEN[broken])

    cli = CliRunner().invoke(
        app,
        ["experiment", "run", "--dataset", str(_dataset(tmp_path)), "--target", "stub@1.0.0",
         "--runs-dir", str(tmp_path / "runs"), "--experiments-dir", str(tmp_path / "exp"),
         "--", sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
    )

    assert cli.exit_code == 2, cli.output
    assert "Masking pipeline error" in cli.output
    assert not marker.exists()


# ── novacap ──────────────────────────────────────────────────────────────────


class _Exec(Exception):
    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        self.argv = argv


def _client_argv(monkeypatch: pytest.MonkeyPatch, command: list[str]) -> list[str]:
    """What ``novacap`` execs, with a daemon that must not be asked."""

    def no_daemon() -> None:
        raise AssertionError("the daemon does not run maskers")

    def execvp(file: str, argv: list[str]) -> None:
        raise _Exec(argv)

    monkeypatch.setattr(client, "try_connect", no_daemon)
    monkeypatch.setattr(client.os, "execvp", execvp)
    with pytest.raises(_Exec) as exec_:
        client.main(command)
    return exec_.value.argv


def test_novacap_runs_a_masked_project_through_nova_capture(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(project)
    command = [sys.executable, "-c", f"print('mail {EMAIL}')"]

    argv = _client_argv(monkeypatch, command)

    assert argv == ["nova", "capture", "--no-daemon", *command]
    cli = CliRunner().invoke(app, [*argv[1:2], "--output-dir", str(tmp_path / "runs"), *argv[2:]])
    assert cli.exit_code == 0, cli.output
    assert _files_holding(tmp_path / "runs", EMAIL) == []


def test_a_config_that_cannot_be_looked_up_is_not_taken_as_absent(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(path: Any, *args: Any, **kwargs: Any) -> Any:
        raise PermissionError(13, "denied")

    with monkeypatch.context() as patched:
        patched.setattr(client.os, "stat", denied)
        assert client.has_project_masking_config() is True
    assert client.has_project_masking_config() is False


def _worker_reply(tmp_path: Path, cwd: Path, marker: Path) -> dict[str, Any]:
    parent_sock, child_sock = socket.socketpair()
    write_frame(parent_sock, {
        "op": "capture", "proto": 1, "cwd": str(cwd), "env": dict(os.environ),
        "argv": [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
    })
    devnull = os.open(os.devnull, os.O_RDWR)
    send_fds(parent_sock, [devnull, devnull, devnull])
    pid = os.fork()
    if pid == 0:  # the daemon's forked worker
        code = 1
        try:
            parent_sock.close()
            request = read_frame(child_sock)
            assert request is not None
            code = run_worker(child_sock, request)
        except BaseException:
            code = 1
        os._exit(code)
    child_sock.close()
    os.close(devnull)
    os.waitpid(pid, 0)
    reply = read_frame(parent_sock)
    parent_sock.close()
    assert reply is not None
    return reply


@pytest.mark.parametrize("case", ["masking-config", "unenterable-cwd"])
def test_the_daemon_worker_refuses_a_run_it_cannot_mask(
    tmp_path: Path, project: Path, case: str
) -> None:
    """An older client, or a directory the worker cannot enter: nothing runs here."""
    _configure(project)
    cwd = project if case == "masking-config" else tmp_path / "gone"
    marker = tmp_path / "ran"

    reply = _worker_reply(tmp_path, cwd, marker)

    assert reply["event"] == "error"
    assert not marker.exists()
