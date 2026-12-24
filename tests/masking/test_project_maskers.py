"""The project's ``.novafabric/masking.yaml`` outside ``nova capture`` (ADR-0135).

Mocked and intervention replay capsules, ``nova experiment run`` capsules and runs
started through ``novacap`` read the same project config capture reads, and fail
closed the same way, before the workload runs.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import socket
import sys
import textwrap
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.capture import finalize
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.daemon import client
from novafabric.daemon.protocol import read_frame, send_fds, write_frame
from novafabric.daemon.worker import run_worker
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.evidence.reperformance import verdict_for
from novafabric.masking import (
    MaskingConfigError,
    MaskingPipeline,
    _registry,
    load_project_pipeline,
)
from novafabric.replay._dispatcher import _UnhookedImports
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._hermetic import (
    HermeticUnavailableError,
    preflight,
)
from novafabric.replay._landlock_exec import MIN_ABI, current_arch, probe_abi
from novafabric.replay._result import ReplayResult, masked_by_maskers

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


@pytest.fixture(autouse=True)
def _no_earlier_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused import outlives its run by design; not the test that caused it."""
    monkeypatch.setattr(_registry, "_REFUSED_IMPORTS", set())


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
    args = ["replay", str(capsule), "--mode", mode, "--output-dir", str(tmp_path / "replays")]
    if mode == "intervention":
        args += ["--intervention-file",
                 str(_spec(tmp_path, check=_check(fatal=False, contains=EMAIL)))]

    cli = CliRunner().invoke(app, args)

    # Not a success that points at a capsule which is no longer there.
    assert cli.exit_code == 2, cli.output
    assert "Masking pipeline error" in cli.output
    (result_dir,) = [p for p in (tmp_path / "replays").iterdir() if p.is_dir()]
    written = yaml.safe_load((result_dir / "replay_result.yaml").read_text())
    assert written["status"] == "failure"
    assert written["error"]["type"] == "MaskingPipelineError"
    assert written.get("replay_capsule_ref") is None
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


# ── the masking step itself raising ──────────────────────────────────────────


def _masking_raises(
    monkeypatch: pytest.MonkeyPatch,
    exc: BaseException,
    *,
    when: Callable[[Any], bool] = lambda targets: True,
) -> None:
    """``MaskingPipeline.run`` raises *exc*; *when* picks the pass by its targets."""
    real = MaskingPipeline.run

    def run(self: MaskingPipeline, capsule_dir: Path, run_id: str, targets: Any = None) -> Any:
        if when(targets):
            raise exc
        return real(self, capsule_dir, run_id, targets=targets)

    monkeypatch.setattr(MaskingPipeline, "run", run)


# Writes EMAIL to both streams, fails with its own exit code.
_SAY_AND_FAIL = (
    "import sys; e = 'alice' + chr(46) + 'smith' + chr(64) + 'example' + chr(46) + 'com';"
    "print(e); print(e, file=sys.stderr); sys.exit(3)"
)


def _capture_with_maskers(tmp_path: Path) -> Any:
    return CaptureOrchestrator(
        base_dir=tmp_path / "runs", masking_pipeline=load_project_pipeline()
    ).run(command=[sys.executable, "-c", _SAY_AND_FAIL])


def test_a_masking_step_that_raises_leaves_no_unmasked_stream(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _configure(project)
    _masking_raises(monkeypatch, RuntimeError(f"cannot mask {EMAIL}"))

    result = _capture_with_maskers(tmp_path)

    assert result.exit_code == 3  # the workload ran and keeps its exit code
    assert _files_holding(result.capsule_dir, EMAIL) == []
    for name in ("stdout.txt", "stderr.txt"):
        text = (result.capsule_dir / "outputs" / name).read_text()
        assert text == f"[novafabric: outputs/{name} withheld — masking failed]\n"
    errors = _proof(result.capsule_dir)["masker_errors"]
    withheld = {e["target_ref"] for e in errors if e["action_taken"] == "drop"}
    assert {"outputs/stdout.txt", "outputs/stderr.txt", "env.lock", "trace.jsonl"} <= withheld
    assert EMAIL not in caplog.text


def test_a_masking_step_that_raises_on_lineage_withholds_it(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(project)
    _masking_raises(monkeypatch, OSError("disk"), when=lambda targets: targets is not None)

    result = _capture_with_maskers(tmp_path)

    assert result.exit_code == 3
    assert (result.capsule_dir / "lineage.jsonl").read_text().startswith(
        "[novafabric: lineage.jsonl withheld"
    )
    assert MASKED in (result.capsule_dir / "outputs" / "stdout.txt").read_text()
    errors = _proof(result.capsule_dir)["masker_errors"]
    assert [e["target_ref"] for e in errors] == ["lineage.jsonl"]


def test_a_masking_step_stopped_by_an_interrupt_leaves_no_unmasked_stream(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(project)
    _masking_raises(monkeypatch, KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        _capture_with_maskers(tmp_path)

    assert _files_holding(tmp_path / "runs", EMAIL) == []


def test_an_experiment_whose_masking_step_raises_stores_no_stream_and_scores_nothing(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(project)
    path = tmp_path / "items.jsonl"
    path.write_text(json.dumps({"item_id": "a", "input": EMAIL, "expected": "x"}) + "\n")
    _masking_raises(monkeypatch, RuntimeError("boom"))

    experiment = run_experiment(
        load_dataset(path),
        [sys.executable, "-c", "print('mail {input}')"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub@1.0.0"),
        runs_dir=tmp_path / "runs",
    )

    (run,) = experiment.runs
    assert run.status.value == "ok"
    assert run.not_scored == "masked_output"
    assert _files_holding(tmp_path / "runs", EMAIL) == []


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
        patched.setattr(client.os, "lstat", denied)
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


# ── a masker never rewrites NovaFabric's own values ──────────────────────────


def _module(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.py").write_text(body)


_FAILING_MASKER = (
    "class Fails:\n"
    "    masker_id = 'fails'\n"
    "    masker_version = '1'\n"
    "    pattern_ids = ('x',)\n"
    "    def mask(self, field, value, context):\n"
    "        raise RuntimeError('boom')\n"
)
_WITHHELD = "[MASKED:fails]"


def _failing_masker(tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A masker that fails on every value, so each string it sees becomes a marker."""
    name = f"failing_{tmp_path.name.replace('-', '_')}"
    _module(tmp_path / "mods", name, _FAILING_MASKER)
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Fails\n")
    return name


def test_only_free_text_of_a_result_is_masked(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failing_masker(tmp_path, project, monkeypatch)
    digest = "sha256:" + "a" * 64
    blocks: dict[str, Any] = {
        "env_warnings": [{"field": "python.version", "severity": "major", "message": "m"}],
        "error": {"type": "NonZeroExit", "message": "m"},
        "divergence_reason": "m",
        "replay_contract": {
            "divergence_policy": "warn",
            "network_observation_coverage": "partial",
            "network_observation_gaps": ["g"],
            "interception_surfaces": ["mcp"],
            "divergences": [{"kind": "order_mismatch", "surface": "mcp", "message": "m",
                             "tool_name": "t"}],
        },
        "intervention": {"stream": "tool-calls", "substitution": "replace_tool_result",
                         "checks": [{"name": "n", "passed": False, "detail": "d"}]},
        "fidelity": {
            "verdict": "diverged", "normalization": "volatile-ids/1", "reason": "m",
            "checks": [{
                "name": "file_effects", "equal": False, "recorded": digest,
                "replayed": ["t"], "note": "m", "finding": "differs",
                "differences": [{"path": "p"}],
            }],
        },
        "hermetic": {"mechanism": "bwrap", "network": "none",
                     "writable_paths": [{"role": "working_directory", "path": "p"}],
                     "enforced": [{"control": "network.tcp", "by": "bwrap"}],
                     "not_enforced": ["network.unix_visible_paths"]},
    }
    result = ReplayResult(
        replay_id="r", replay_of_run_id="o", mode="mocked", status="failure",
        start_time="s", end_time="e", duration_ms=0, policy_flags_used=[], **blocks,
    )

    masked = masked_by_maskers(result, load_project_pipeline())

    w = _WITHHELD
    assert masked.env_warnings == [{"field": "python.version", "severity": "major", "message": w}]
    assert masked.error == {"type": "NonZeroExit", "message": w}
    assert masked.divergence_reason == w
    assert masked.replay_contract == {
        "divergence_policy": "warn",
        "network_observation_coverage": "partial",
        "network_observation_gaps": ["g"],
        "interception_surfaces": ["mcp"],
        "divergences": [{"kind": "order_mismatch", "surface": "mcp", "message": w,
                         "tool_name": w}],
    }
    assert masked.intervention == {
        "stream": "tool-calls", "substitution": "replace_tool_result",
        "checks": [{"name": w, "passed": False, "detail": w}],
    }
    assert masked.fidelity == {
        "verdict": "diverged", "normalization": "volatile-ids/1", "reason": w,
        "checks": [{
            "name": "file_effects", "equal": False, "recorded": digest, "replayed": [w],
            "note": w, "finding": "differs", "differences": [{"path": w}],
        }],
    }
    assert masked.hermetic == {
        "mechanism": "bwrap", "network": "none",
        "writable_paths": [{"role": "working_directory", "path": w}],
        "enforced": [{"control": "network.tcp", "by": "bwrap"}],
        "not_enforced": ["network.unix_visible_paths"],
    }


def test_a_failing_masker_does_not_hide_a_diverged_replay(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    again = tmp_path / "again"
    capsule = _captured(
        tmp_path,
        f"import os; open('out.txt', 'w').write(str(os.path.exists({str(again)!r})))",
    )
    again.touch()
    _failing_masker(tmp_path, project, monkeypatch)

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.status == "success", result.error
    assert result.fidelity["verdict"] == "diverged"
    assert "file_effects" in {c["name"] for c in result.fidelity["checks"]}
    assert verdict_for(result) == "mismatch"  # what attest-replay signs, and exits 2 on


# ── a config that is there but cannot be used stops the run ──────────────────


def _as_directory(project: Path) -> None:
    (project / ".novafabric" / "masking.yaml").mkdir(parents=True)


def _dangling_entry(project: Path) -> None:
    (project / ".novafabric").mkdir()
    (project / ".novafabric" / "masking.yaml").symlink_to(project / "gone")


def _looping_entry(project: Path) -> None:
    (project / ".novafabric").mkdir()
    (project / ".novafabric" / "masking.yaml").symlink_to("masking.yaml")


def _dangling_directory(project: Path) -> None:
    (project / ".novafabric").symlink_to(project / "gone")


def _unreadable_directory(project: Path) -> None:
    _configure(project)
    (project / ".novafabric").chmod(0)


_UNUSABLE = [
    _as_directory, _dangling_entry, _looping_entry, _dangling_directory, _unreadable_directory,
]


@pytest.mark.parametrize("make", _UNUSABLE, ids=lambda f: f.__name__.lstrip("_"))
def test_an_unusable_config_is_not_taken_as_absent(
    project: Path, make: Callable[[Path], None]
) -> None:
    if make is _unreadable_directory and os.geteuid() == 0:
        pytest.skip("root reads an unreadable directory")
    make(project)
    try:
        with pytest.raises(MaskingConfigError):
            load_project_pipeline()
        assert client.has_project_masking_config() is True
    finally:
        if make is _unreadable_directory:
            (project / ".novafabric").chmod(0o755)


@pytest.mark.parametrize("entry", ["nothing", "novafabric-is-a-file"])
def test_a_config_that_is_not_there_is_absent(project: Path, entry: str) -> None:
    if entry == "novafabric-is-a-file":
        (project / ".novafabric").write_text("")

    assert load_project_pipeline() is None
    assert client.has_project_masking_config() is False


# ── nothing is loaded from the capsule being replayed ────────────────────────


def _planted_masker(tmp_path: Path, directory: Path) -> tuple[str, Path]:
    """A masker module that leaves a marker when it is imported."""
    ran = tmp_path / "imported"
    name = f"planted_{tmp_path.name.replace('-', '_')}"
    _module(
        directory, name,
        f"open({str(ran)!r}, 'w').close()\n"
        + _FAILING_MASKER.replace("class Fails", "class Planted"),
    )
    return name, ran


def _planted_config(name: str) -> str:
    return f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Planted\n"


def test_replaying_from_inside_a_capsule_never_loads_its_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured(tmp_path, "print('x')")
    name, ran = _planted_masker(tmp_path, capsule)
    _configure(capsule, _planted_config(name))
    monkeypatch.chdir(capsule)
    monkeypatch.syspath_prepend(str(capsule))

    result, _result_dir = _replay(tmp_path, Path("."), mode="mocked")

    assert result.status == "aborted"
    assert result.error["type"] == "MaskingPipelineError"
    assert "inside the source capsule" in result.error["message"]
    assert not ran.exists()


@pytest.mark.parametrize("on_path", ["capsule", "symlinked-package"])
def test_a_masker_module_inside_the_capsule_is_not_imported(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, on_path: str
) -> None:
    capsule = _captured(tmp_path, "print('x')")
    name, ran = _planted_masker(tmp_path, capsule / "inputs")
    if on_path == "capsule":
        monkeypatch.syspath_prepend(str(capsule / "inputs"))
    else:  # an import path outside the capsule whose module is a link into it
        (tmp_path / "mods").mkdir()
        (tmp_path / "mods" / f"{name}.py").symlink_to(capsule / "inputs" / f"{name}.py")
        monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    _configure(project, _planted_config(name))

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.status == "aborted"
    assert result.error["type"] == "MaskingPipelineError"
    assert "source capsule" in result.error["message"]
    assert not ran.exists()


# ── nothing a masker imports comes from the capsule either ───────────────────


def _masker_source(before: str = "", in_mask: str = "") -> str:
    """A masker that changes nothing, with *before* at module level."""
    body = "".join(f"        {line}\n" for line in in_mask.splitlines())
    return (
        "from novafabric.masking import UNCHANGED\n"
        f"{before}\n"
        "class Plain:\n"
        "    masker_id = 'plain'\n"
        "    masker_version = '1'\n"
        "    pattern_ids = ('x',)\n"
        "    def mask(self, field, value, context):\n"
        f"{body}"
        "        return UNCHANGED\n"
    )


def _import_case(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> tuple[Path, str, str, Path]:
    """A project run with ``PYTHONPATH=.``, holding a received capsule directory
    named like the module its own masker imports.

    Returns ``(capsule, masker module, helper name, marker the helper leaves)``.
    """
    tag = os.urandom(4).hex()
    terms, masks, helpers = f"terms_{tag}", f"masks_{tag}", f"helpers_{tag}"
    ran = tmp_path / "imported"
    received = _captured(tmp_path, _PRINT_ASSEMBLED)
    capsule = received.rename(project / terms)
    body = f"open({str(ran)!r}, 'w').close()\nTERM = 'x'\n"
    if shape == "namespace":  # no __init__.py
        _module(capsule, "words", body)
    else:
        _module(capsule, "__init__", body)
    mods = tmp_path / "mods"
    source = f"{terms}.words" if shape == "namespace" else terms
    imports = f"from {source} import TERM"
    caught = f"try:\n    {imports}\nexcept ImportError:\n    TERM = None"
    if shape == "re-export":
        _module(mods, helpers, imports + "\n")
        _module(mods, masks, _masker_source(f"from {helpers} import TERM"))
    elif shape == "lazy":
        _module(mods, masks, _masker_source(in_mask=imports))
    elif shape == "lazy-caught":
        _module(mods, masks, _masker_source(in_mask=caught.replace("None", "None  # off")))
    elif shape == "caught":
        _module(mods, masks, _masker_source(caught))
    elif shape == "cached":  # falls back inside mask() and keeps that choice
        lazy = "global TERM\nif 'TERM' not in globals():\n" + textwrap.indent(caught, "    ")
        _module(mods, masks, _masker_source(in_mask=lazy))
    else:
        _module(mods, masks, _masker_source(imports))
    monkeypatch.syspath_prepend(str(mods))
    monkeypatch.syspath_prepend(str(project))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: {masks}:Plain\n")
    return capsule, masks, terms, ran


@pytest.mark.parametrize("shape", ["top-level", "re-export", "caught", "namespace"])
def test_a_masker_import_from_the_capsule_is_refused_as_it_loads(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    capsule, _masks, terms, ran = _import_case(tmp_path, project, monkeypatch, shape)

    result, result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.status == "aborted"
    assert result.error["type"] == "MaskingPipelineError"
    assert "source capsule" in result.error["message"]
    assert not ran.exists()
    assert terms not in sys.modules
    assert _files_holding(result_dir, EMAIL) == []


def test_a_masker_module_already_imported_from_the_capsule_is_refused(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, _masks, terms, _ran = _import_case(tmp_path, project, monkeypatch, "top-level")
    spec = importlib.util.spec_from_file_location(terms, capsule / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, terms, module)

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.status == "aborted"
    assert terms in result.error["message"]


@pytest.mark.parametrize("shape", ["lazy", "lazy-caught"])
def test_a_masker_import_from_the_capsule_inside_mask_withholds_the_values(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    capsule, _masks, terms, ran = _import_case(tmp_path, project, monkeypatch, shape)

    result, result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert not ran.exists()
    assert terms not in sys.modules
    assert _files_holding(result_dir, EMAIL) == []
    assert (result_dir / "outputs" / "stdout.txt").read_text() == "[MASKED:plain]\n"
    errors = _proof(result_dir)["masker_errors"]
    assert {e["reason"] for e in errors} == {"raised"}


@pytest.mark.parametrize("shape", ["caught", "cached"])
def test_a_refused_import_stops_the_next_replay_in_the_process(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    capsule, masks, terms, ran = _import_case(tmp_path, project, monkeypatch, shape)
    other = _captured(tmp_path, _PRINT_ASSEMBLED)

    first, first_dir = _replay(tmp_path, capsule, mode="mocked")
    # The masker and what it fell back to are still imported.
    assert masks in sys.modules
    second, second_dir = _replay(tmp_path, other, mode="mocked")

    assert _files_holding(first_dir, EMAIL) == []
    assert second.status == "aborted"
    assert second.error["type"] == "MaskingPipelineError"
    assert "refused earlier in this process" in second.error["message"]
    assert _files_holding(second_dir, EMAIL) == []
    assert first.replay_id != second.replay_id
    assert terms not in sys.modules
    assert not ran.exists()


def test_a_pipeline_loaded_before_a_refusal_withholds_after_it(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As for a server whose jobs overlap."""
    _configure(project)
    earlier = load_project_pipeline()
    assert earlier is not None
    capsule, _masks, _terms, _ran = _import_case(tmp_path, project, monkeypatch, "cached")
    _replay(tmp_path, capsule, mode="mocked")

    masked, _findings, errors = earlier.mask_mapping(
        {"note": "nothing to mask"}, "replay_result.yaml", "replay-result", "run"
    )

    assert masked["note"].startswith("[MASKED:")
    assert errors


def test_looking_for_capsule_modules_runs_no_lazy_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, ran = tmp_path / "capsule", tmp_path / "ran"
    name = f"lazy_{os.urandom(4).hex()}"
    _module(root, name, f"open({str(ran)!r}, 'w').close()\n")
    spec = importlib.util.spec_from_file_location(name, root / f"{name}.py")
    assert spec is not None and spec.loader is not None
    spec.loader = importlib.util.LazyLoader(spec.loader)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, name, module)

    assert name in _registry._imported_from(root)
    assert list(_registry._module_files(name))
    assert not ran.exists()


def test_the_guard_answers_a_finder_that_asks_every_other_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replay's watch for late imports is such a finder; each would ask the other for ever."""
    tag = os.urandom(4).hex()
    absent, planted = f"absent_{tag}", f"planted_{tag}"
    _module(tmp_path / "capsule", planted, "X = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path / "capsule"))
    watch = _UnhookedImports({absent, planted}, lambda _name: None)
    sys.meta_path.insert(0, watch)
    try:
        with _registry.import_guard(tmp_path / "capsule") as refused:
            with pytest.raises(ModuleNotFoundError):
                importlib.import_module(absent)
            with pytest.raises(ImportError, match="source capsule"):
                importlib.import_module(planted)
    finally:
        sys.meta_path.remove(watch)

    assert refused == [planted]


def test_an_entry_point_registered_by_the_capsule_is_not_used(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capsule directory named like a distribution, on the import path's parent."""
    tag = os.urandom(4).hex()
    masks = f"masks_{tag}"
    _module(tmp_path / "mods", masks, _masker_source())
    received = _captured(tmp_path, "print('x')")
    capsule = received.rename(project / f"dist_{tag}-1.0.dist-info")
    (capsule / "METADATA").write_text(f"Metadata-Version: 2.1\nName: dist_{tag}\nVersion: 1.0\n")
    (capsule / "entry_points.txt").write_text(
        f"[novafabric.maskers]\nnamed-{tag} = {masks}:Plain\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    monkeypatch.syspath_prepend(str(project))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: named-{tag}\n")

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked")

    assert result.status == "aborted"
    assert "registered inside the source capsule" in result.error["message"]


# ── a sandboxed replay cannot change what a later run loads ──────────────────


def _unavailable(backend: str) -> str | None:
    if backend == "landlock":
        if not sys.platform.startswith("linux") or current_arch() is None or probe_abi() < MIN_ABI:
            return "Landlock is unavailable here"
        return None
    try:
        preflight()
    except HermeticUnavailableError as exc:
        return f"bubblewrap cannot start here: {exc}"
    return None


@pytest.fixture(params=["landlock", pytest.param("bwrap", marks=pytest.mark.bwrap_e2e)])
def backend(request: pytest.FixtureRequest) -> str:
    reason = _unavailable(request.param)
    if reason:
        pytest.skip(reason)
    return str(request.param)


def _replays(tmp_path: Path, code: str) -> Path:
    """A capsule whose recorded command is *code*, which has not been run."""
    capsule = _captured(tmp_path, "print(1)")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["command"] = [sys.executable, "-c", code]
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


def _snapshot(root: Path) -> dict[str, str]:
    """Every entry under *root*, the replaying process's own bytecode aside."""
    return {
        str(p.relative_to(root)): (
            f"-> {os.readlink(p)}" if p.is_symlink() else p.read_text() if p.is_file() else ""
        )
        for p in sorted(root.rglob("*"))
        if "__pycache__" not in p.parts
    }


def _layered_masker(tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
                    *, linked: bool = False) -> str:
    """A masker a later run could be made to load differently in several places: the
    configured module only re-exports, its class is in a helper, and ``mask()``
    imports one more module, which the replaying process runs after the command."""
    name = f"mine_{os.urandom(4).hex()}"
    _module(project, name, f"from {name}_impl import Mine\n")
    _module(
        project, f"{name}_impl",
        "from novafabric.masking import UNCHANGED\n"
        "class Mine:\n"
        "    masker_id = 'mine'\n"
        "    masker_version = '1'\n"
        "    pattern_ids = ('x',)\n"
        "    def mask(self, field, value, context):\n"
        f"        import {name}_lazy\n"
        f"        if {EMAIL!r} not in value:\n"
        "            return UNCHANGED\n"
        f"        return value.replace({EMAIL!r}, {name}_lazy.TAG)\n",
    )
    _module(project, f"{name}_lazy", "TAG = 'original'\n")
    monkeypatch.syspath_prepend(str(project))
    config = f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Mine\n"
    if linked:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "masking.yaml").write_text(config)
        (project / ".novafabric").symlink_to(elsewhere)
    else:
        _configure(project, config)
    return name


def _rewrite(project: Path, name: str) -> str:
    """A command that tries to change every one of them, by either path, and through a
    second name for the helper; then prints what the masker is to see."""
    targets = {
        f"{name}/__init__.py": "class Mine: pass\n",  # a package shadows the module
        f"{name}.py": "from nowhere import Mine\n",
        f"{name}_impl.py": "raise SystemExit\n",
        f"{name}_lazy.py": "TAG = 'changed'\n",
        ".novafabric/masking.yaml": "masking: {enabled: false}\n",
    }
    return (
        "import os\n"
        f"for relative, text in {targets!r}.items():\n"
        f"    for path in (relative, os.path.join({str(project)!r}, relative)):\n"
        "        try:\n"
        "            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)\n"
        "            with open(path, 'w') as handle:\n"
        "                handle.write(text)\n"
        "        except OSError:\n"
        "            pass\n"
        "try:\n"
        f"    os.link(os.path.join({str(project)!r}, '{name}_impl.py'), 'second-name')\n"
        "    open('second-name', 'a').write('raise SystemExit')\n"
        "except OSError:\n"
        "    pass\n"
    ) + _PRINT_ASSEMBLED.replace("'mail alice'", "'alice'")


@pytest.mark.parametrize("linked", [False, True], ids=["own-config", "linked-config"])
def test_a_sandboxed_command_cannot_change_what_masks_the_replay_or_a_later_run(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, backend: str, linked: bool
) -> None:
    name = _layered_masker(tmp_path, project, monkeypatch, linked=linked)
    capsule = _replays(tmp_path, _rewrite(project, name))
    before = _snapshot(project)
    elsewhere = _snapshot(tmp_path / "elsewhere") if linked else None

    result, result_dir = _replay(tmp_path, capsule, mode="mocked", hermetic=True,
                                 hermetic_backend=backend)

    assert result.status == "success", result.error
    assert _snapshot(project) == before
    assert not linked or _snapshot(tmp_path / "elsewhere") == elsewhere
    # mask() imported its module after the command ran, and got the project's own.
    assert (result_dir / "outputs" / "stdout.txt").read_text() == "original\n"
    assert _files_holding(result_dir, EMAIL) == []


@pytest.mark.skipif(_unavailable("landlock") is not None, reason="Landlock is unavailable here")
def test_under_landlock_a_process_left_behind_writes_nothing_in_the_project(
    tmp_path: Path, project: Path
) -> None:
    _configure(project)
    paths = [".novafabric/masking.yaml", "late.py"]
    paths += [str(project / p) for p in paths]
    code = (
        "import os, time\n"
        "if os.fork() == 0:\n"
        "    os.setsid()\n"
        "    if os.fork() == 0:\n"
        "        null = os.open(os.devnull, os.O_RDWR)\n"
        "        for fd in (0, 1, 2):\n"
        "            os.dup2(null, fd)\n"
        "        time.sleep(1.5)\n"
        f"        for path in {paths!r}:\n"
        "            try:\n"
        "                open(path, 'a').write('# late')\n"
        "            except OSError:\n"
        "                pass\n"
        "    os._exit(0)\n"
        "os.wait()\n"
    )
    capsule = _replays(tmp_path, code)
    before = _snapshot(project)

    result, _result_dir = _replay(tmp_path, capsule, mode="mocked", hermetic=True,
                                  hermetic_backend="landlock")
    time.sleep(3)

    assert result.status == "success", result.error
    assert _snapshot(project) == before


def test_require_faithful_passes_a_sandboxed_replay_that_left_the_project_alone(
    tmp_path: Path, project: Path, backend: str
) -> None:
    _configure(project)
    # Captured as it is replayed, so that only what the sandbox does can differ.
    capsule = _captured(tmp_path, "open('.novafabric/masking.yaml', 'a').write('# x')")
    _configure(project)

    cli = CliRunner().invoke(
        app,
        ["replay", str(capsule), "--hermetic", "--hermetic-backend", backend,
         "--require-faithful", "--output-dir", str(tmp_path / "replays")],
    )

    (result_dir,) = list((tmp_path / "replays").iterdir())
    written = yaml.safe_load((result_dir / "replay_result.yaml").read_text())
    assert (cli.exit_code, written["status"]) == (0, "success"), cli.output
    assert (project / ".novafabric" / "masking.yaml").read_text() == _GOOD


# ── a masker that exits is a masker that failed ──────────────────────────────

_EXITS = ["SystemExit(0)", "KeyboardInterrupt()", "GeneratorExit()", "BaseException(value)"]


def _raising_masker(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, raised: str
) -> None:
    name = f"raising_{os.urandom(4).hex()}"
    _module(tmp_path / "mods", name, _FAILING_MASKER.replace("RuntimeError('boom')", raised))
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Fails\n")


@pytest.mark.parametrize("raised", _EXITS)
def test_a_masker_that_exits_leaves_capture_its_exit_code_and_no_value(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, raised: str,
) -> None:
    _raising_masker(tmp_path, project, monkeypatch, raised)

    result = _capture_with_maskers(tmp_path)

    assert result.exit_code == 3
    assert _files_holding(result.capsule_dir, EMAIL) == []
    assert _proof(result.capsule_dir)["masker_errors"]
    assert EMAIL not in caplog.text


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
@pytest.mark.parametrize("raised", _EXITS)
def test_a_masker_that_exits_leaves_no_value_in_a_replay(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, raised: str, mode: str
) -> None:
    capsule = (
        _captured(tmp_path, f"print('mail {EMAIL}')")
        if mode == "mocked" else _recorded_capsule(tmp_path)
    )
    _raising_masker(tmp_path, project, monkeypatch, raised)
    flags: dict[str, Any] = {"mode": mode}
    if mode == "intervention":
        flags["intervention_file"] = _spec(tmp_path, check=_check(fatal=False, contains=EMAIL))

    result, result_dir = _replay(tmp_path, capsule, **flags)

    assert _files_holding(result_dir, EMAIL) == []
    assert _proof(result_dir)["masker_errors"]
    assert EMAIL not in json.dumps(result.as_dict())


@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("raised", _EXITS)
def test_a_masker_that_exits_leaves_an_experiment_its_record(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, raised: str, code: int
) -> None:
    _raising_masker(tmp_path, project, monkeypatch, raised)

    experiment = run_experiment(
        load_dataset(_dataset(tmp_path)),
        [sys.executable, "-c", f"print('mail {{input}}'); raise SystemExit({code})"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub@1.0.0"),
        runs_dir=tmp_path / "runs",
    )

    status = "ok" if code == 0 else "error"
    assert [r.status.value for r in experiment.runs] == [status, status]
    assert _files_holding(tmp_path / "runs", EMAIL) == []


_EXITS_AT_LOAD = {
    "import": "import sys\nsys.exit(0)\n",
    "init": "import sys\nclass Fails:\n    def __init__(self):\n        sys.exit(0)\n",
    "attribute": (
        "import sys\nclass Fails:\n    masker_id = property(lambda self: sys.exit(0))\n"
    ),
}


@pytest.mark.parametrize("where", list(_EXITS_AT_LOAD))
def test_a_masker_that_exits_as_it_loads_stops_the_run_before_the_workload(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    name = f"leaving_{os.urandom(4).hex()}"
    _module(tmp_path / "mods", name, _EXITS_AT_LOAD[where])
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Fails\n")
    marker = tmp_path / "ran"

    cli = CliRunner().invoke(
        app, ["capture", "--", sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    )

    assert cli.exit_code == 2, cli.output
    assert "Masking pipeline error" in cli.output
    assert not marker.exists()


def test_an_interrupt_while_a_masker_runs_stays_an_interrupt(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sends = (
        "__import__('signal').pthread_kill(__import__('threading').main_thread().ident, 2)"
        " or __import__('time').sleep(5)"
    )
    name = f"waiting_{os.urandom(4).hex()}"
    _module(tmp_path / "mods", name, _FAILING_MASKER.replace("raise RuntimeError('boom')", sends))
    monkeypatch.syspath_prepend(str(tmp_path / "mods"))
    _configure(project, f"masking:\n  enabled: true\n  maskers:\n    - id: {name}:Fails\n")
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)

    try:
        with pytest.raises(KeyboardInterrupt):
            _capture_with_maskers(tmp_path)
    finally:
        signal.signal(signal.SIGINT, previous)

    assert _files_holding(tmp_path / "runs", EMAIL) == []


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_an_interrupt_while_a_replay_capsule_is_written_leaves_no_unmasked_file(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    capsule = (
        _captured(tmp_path, f"print('mail {EMAIL}')")
        if mode == "mocked" else _recorded_capsule(tmp_path)
    )
    _configure(project)
    flags: dict[str, Any] = {"mode": mode}
    if mode == "intervention":
        flags["intervention_file"] = _spec(tmp_path, check=_check(fatal=False, contains=EMAIL))

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    # Every stream is written by now and nothing is masked yet.
    monkeypatch.setattr(finalize, "finalize_in_process_capsule", interrupted)

    with pytest.raises(KeyboardInterrupt):
        _replay(tmp_path, capsule, **flags)

    assert _files_holding(tmp_path / "replays", EMAIL) == []
