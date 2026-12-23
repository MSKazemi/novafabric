"""ADR-0321: the outcome-equivalence (``fidelity``) verdict of a mocked
replay, and the replay capsule ``nova diff`` compares with the original.

``nova capture`` runs a real agent process (the real ``openai`` SDK over an
``httpx.MockTransport`` that answers only during capture). ``nova replay`` re-runs
it with the network refused. The verdict compares the replay with the run it
replays -- exit code, stdout and stderr digests, model/tool call sequence, the
divergence state, live calls -- and never reads ``faithful`` by default.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff._engine import DiffEngine

pytest.importorskip("openai")

runner = CliRunner()

AGENT = r'''
import json, os, sys
import httpx, openai

CANNED = json.loads(os.environ.get("FID_CANNED") or "null")


def handler(request):
    if CANNED is None:
        raise RuntimeError("network reached during replay")
    return httpx.Response(200, json=CANNED)


client = openai.OpenAI(
    api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
)
resp = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": os.environ.get("FID_PROMPT", "hi")}],
)
print("answer:", resp.choices[0].message.content)
if os.environ.get("FID_FOLLOWUP"):
    # The next turn passes the SDK's own message object back, as tool loops do.
    message = resp.choices[0].message
    history = [{"role": "user", "content": "hi"}, message] + [
        {"role": "tool", "tool_call_id": call.id, "content": "22 C"}
        for call in message.tool_calls or []
    ]
    client.chat.completions.create(model="gpt-4o", messages=history)
extra = os.environ.get("FID_EXTRA")
if extra:
    print(extra)
if os.environ.get("FID_UUID"):
    # An id the workload generates itself, as LangChain prints lc_<uuid4> ids.
    import uuid
    print("message id:", f"lc_{uuid.uuid4()}")
output = os.environ.get("FID_OUTPUT")
if output:
    # An output file the program (re)writes: the same content each run.
    with open(output, "w") as fh:
        fh.write(resp.choices[0].message.content + os.environ.get("FID_OUTPUT_EXTRA", ""))
counter = os.environ.get("FID_COUNTER")
if counter:
    # A file side effect that a replay repeats (probe P6), made visible on stdout.
    with open(counter, "a") as fh:
        fh.write("x\n")
    with open(counter) as fh:
        print("lines:", len(fh.read().splitlines()))
print("done", file=sys.stderr)
sys.exit(int(os.environ.get("FID_EXIT", "0")))
'''


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    for var in ("FORCE_COLOR", "COLORTERM", "FID_CANNED", "FID_EXTRA", "FID_COUNTER", "FID_EXIT",
                "FID_UUID", "FID_OUTPUT", "FID_OUTPUT_EXTRA", "FID_PROMPT",
                "FID_FOLLOWUP"):
        monkeypatch.delenv(var, raising=False)
    return {"agent": agent, "runs": tmp_path / "runs", "replays": tmp_path / "replays"}


def _capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FID_CANNED", json.dumps(openai_body(content="Paris", rid="r1")))
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    monkeypatch.delenv("FID_CANNED")
    capsules = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    assert len(capsules) == 1, result.output
    return capsules[0]


def _replay(
    env: dict[str, Path], capsule: Path, *args: str
) -> tuple[Any, dict[str, Any], Path]:
    before = set(env["replays"].iterdir()) if env["replays"].exists() else set()
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *args])
    (replay_dir,) = set(env["replays"].iterdir()) - before
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    return result, replay, replay_dir


def _failing(replay: dict[str, Any]) -> list[str]:
    return [c["name"] for c in replay["fidelity"]["checks"] if c["equal"] is False]


def _check(replay: dict[str, Any], name: str) -> dict[str, Any]:
    (check,) = [c for c in replay["fidelity"]["checks"] if c["name"] == name]
    return check


def test_a_faithful_replay_is_faithful_and_its_capsule_diffs_clean(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    result, replay, replay_dir = _replay(env, capsule)

    assert result.exit_code == 0, (result.output, replay)
    assert replay["status"] == "success"
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "faithful", fidelity
    assert fidelity["normalization"] == "volatile-ids/1"
    names = [c["name"] for c in fidelity["checks"]]
    for name in ("exit_code", "stdout_normalized_sha256", "stdout_sha256", "stderr_sha256",
                 "file_effects", "model_call_sequence", "tool_call_sequence", "divergence",
                 "live_calls"):
        assert name in names
    assert all(c["equal"] is True for c in fidelity["checks"] if c["name"] != "tool_result_echo")
    assert _check(replay, "exit_code")["recorded"] == 0
    assert _check(replay, "stdout_sha256")["recorded"] == _check(replay, "stdout_sha256")["replayed"]
    assert "fidelity: faithful" in result.output

    # The replay capsule: hard-marked, and `nova diff` finds no behavioural change.
    manifest = yaml.safe_load((replay_dir / "capsule.yaml").read_text())
    assert manifest["replay_mode"] == "mocked"
    assert manifest["replay_of_run_id"] == yaml.safe_load(
        (capsule / "capsule.yaml").read_text()
    )["run_id"]
    assert manifest["exit_code"] == 0
    assert replay["replay_capsule_ref"] == "capsule.yaml"
    assert (replay_dir / "outputs" / "stdout.txt").read_bytes() == (
        capsule / "outputs" / "stdout.txt"
    ).read_bytes()
    report = DiffEngine().compare(capsule, replay_dir)
    assert not report.has_changes, report.as_dict()
    diff = runner.invoke(app, ["diff", "--assert-no-regressions", str(capsule), str(replay_dir)])
    assert diff.exit_code == 0, diff.output

    gate = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert gate.exit_code == 0, gate.output


def test_an_allowed_changed_prompt_is_reported_beside_an_unchanged_verdict(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Responses are served by position, so a replay that sends another
    prompt reproduces every output. Under ``--allow-request-changes`` the advisory
    ``model_request_content`` check and a warning say what differed (without the
    flag the replay fails: ``test_request_change_e2e.py``)."""
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("FID_PROMPT", "a different question")
    result, replay, _dir = _replay(env, capsule, "--allow-request-changes")

    assert result.exit_code == 0, (result.output, replay)
    assert replay["fidelity"]["verdict"] == "faithful"
    check = _check(replay, "model_request_content")
    assert check["equal"] is False
    assert check["advisory"] is True
    assert (check["recorded"], check["replayed"]) == (1, 0)
    assert "messages" in check["note"]
    assert "a different question" not in json.dumps(check)
    output = " ".join(result.output.split())
    assert "model requests differ from the recording" in output
    assert "a different question" not in output


def test_a_served_message_passed_back_is_not_a_changed_request(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = openai_body(tool_calls=[("call_A", "get_weather", {"city": "Paris"})], rid="r1")
    # Fields a provider sends as null/empty, which a served message does not set.
    body["choices"][0]["message"].update(refusal=None, annotations=[], audio=None)
    monkeypatch.setenv("FID_FOLLOWUP", "1")
    monkeypatch.setenv("FID_CANNED", json.dumps(body))
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    monkeypatch.delenv("FID_CANNED")
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    _result, replay, _dir = _replay(env, capsule)

    check = _check(replay, "model_request_content")
    assert check["equal"] is True, (check, result.output)
    assert (check["recorded"], check["replayed"]) == (2, 2)


def test_changed_stdout_is_diverged_and_names_the_stdout_check(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("FID_EXTRA", "something else happened")
    result, replay, replay_dir = _replay(env, capsule)

    # The process outcome is unchanged: status keeps its meaning.
    assert result.exit_code == 0, (result.output, replay)
    assert replay["status"] == "success"
    assert replay["fidelity"]["verdict"] == "diverged"
    assert _failing(replay) == ["stdout_normalized_sha256", "stdout_sha256"]
    assert _check(replay, "stdout_sha256")["advisory"] is True
    assert "fidelity: diverged" in result.output
    assert "stdout_normalized_sha256" in result.output

    report = DiffEngine().compare(capsule, replay_dir)
    assert report.has_changes
    assert [c["path"] for c in report.output_changes] == ["outputs/stdout.txt"]
    diff = runner.invoke(app, ["diff", "--assert-no-regressions", str(capsule), str(replay_dir)])
    assert diff.exit_code == 1, diff.output

    gate = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert gate.exit_code == 4, gate.output
    assert "--require-faithful" in gate.output


@pytest.mark.usefixtures("result_values_kept")
def test_a_repeated_file_side_effect_is_diverged_and_names_the_file(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Probe P6 / corpus S6: the replay appends to the same file again. The
    ``file_effects`` check sees it whether or not the workload prints about it."""
    counter = tmp_path / "counter.txt"
    monkeypatch.setenv("FID_COUNTER", str(counter))
    capsule = _capture(env, monkeypatch)
    result, replay, _dir = _replay(env, capsule)

    assert replay["status"] == "success"
    assert replay["fidelity"]["verdict"] == "diverged"
    assert _failing(replay) == ["stdout_normalized_sha256", "stdout_sha256", "file_effects"]
    files = _check(replay, "file_effects")
    assert files["differences"] == [{
        "path": str(counter),
        "recorded": "sha256:" + hashlib.sha256(b"x\n").hexdigest(),
        "replayed": "sha256:" + hashlib.sha256(b"x\nx\n").hexdigest(),
    }]
    printed = " ".join(result.output.split())
    assert "differs: stdout_normalized_sha256, file_effects" in printed
    assert "differ from the recording" in printed  # the path is named (may wrap)


def test_a_file_written_to_the_same_content_again_is_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Re-writing an output to what the recording left is no divergence; writing
    something else is, even when stdout does not show it."""
    output = tmp_path / "answer.txt"
    monkeypatch.setenv("FID_OUTPUT", str(output))
    capsule = _capture(env, monkeypatch)
    output.unlink()  # the replay must produce it again
    _result, replay, _dir = _replay(env, capsule)
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    files = _check(replay, "file_effects")
    assert (files["equal"], files["recorded"], files["replayed"]) == (True, 1, 1)

    monkeypatch.setenv("FID_OUTPUT_EXTRA", " (edited)")
    _result, replay, _dir = _replay(env, capsule)
    assert replay["fidelity"]["verdict"] == "diverged"
    assert _failing(replay) == ["file_effects"]


def test_stdout_that_differs_only_in_a_generated_uuid_is_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gap A (AWS log_mcp): the bytes differ, the normalised stream does not."""
    monkeypatch.setenv("FID_UUID", "1")
    capsule = _capture(env, monkeypatch)
    result, replay, replay_dir = _replay(env, capsule)

    assert (replay_dir / "outputs" / "stdout.txt").read_bytes() != (
        capsule / "outputs" / "stdout.txt"
    ).read_bytes()
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "faithful", fidelity
    assert fidelity["normalization"] == "volatile-ids/1"
    assert _check(replay, "stdout_normalized_sha256")["equal"] is True
    raw = _check(replay, "stdout_sha256")
    assert (raw["equal"], raw["advisory"]) == (False, True)
    printed = " ".join(result.output.split())  # independent of console wrapping
    assert "fidelity: faithful — also differs (advisory, not in the verdict): stdout_sha256" in (
        printed
    )


def test_a_faithful_replay_of_a_failed_run_is_failure_and_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FID_EXIT", "1")
    capsule = _capture(env, monkeypatch)
    assert yaml.safe_load((capsule / "capsule.yaml").read_text())["exit_code"] == 1
    result, replay, replay_dir = _replay(env, capsule)

    assert result.exit_code == 1
    assert replay["status"] == "failure"
    assert replay["exit_code"] == 1
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    exit_check = _check(replay, "exit_code")
    assert (exit_check["recorded"], exit_check["replayed"], exit_check["equal"]) == (1, 1, True)
    assert not DiffEngine().compare(capsule, replay_dir).has_changes

    # --require-faithful gates on the verdict, not on the process outcome.
    gate = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert gate.exit_code == 0, gate.output


def test_a_changed_exit_code_is_diverged(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    monkeypatch.setenv("FID_EXIT", "3")
    result, replay, _dir = _replay(env, capsule)

    assert result.exit_code == 3
    assert replay["status"] == "failure"
    assert replay["fidelity"]["verdict"] == "diverged"
    assert _failing(replay) == ["exit_code"]


def _strip_outputs_record(capsule: Path) -> None:
    """A capsule from before ADR-0251's evidence digests, with no stored output:
    an absent stdout.txt cannot be told apart from an unrecorded one."""
    import shutil

    shutil.rmtree(capsule / "outputs")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest.pop("evidence_digests", None)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))


def test_a_capsule_without_recorded_outputs_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    _strip_outputs_record(capsule)
    result, replay, _dir = _replay(env, capsule)

    assert result.exit_code == 0, (result.output, replay)
    assert replay["status"] == "success"
    assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
    assert _check(replay, "stdout_normalized_sha256")["equal"] is None
    assert _check(replay, "stdout_sha256")["equal"] is None
    assert _check(replay, "stderr_sha256")["equal"] is None
    assert _check(replay, "stdout_sha256")["note"]
    assert "not compared" in result.output

    gate = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert gate.exit_code == 4, gate.output


def test_an_old_capsule_without_recorded_file_effects_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capsule captured before file effects were recorded still replays; its verdict
    is not_compared and the CLI says why. Only --require-faithful changes the exit."""
    capsule = _capture(env, monkeypatch)
    (capsule / "file-effects.json").unlink()
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    del manifest["evidence_digests"]["file-effects.json"]
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    result, replay, _dir = _replay(env, capsule)

    assert result.exit_code == 0, result.output
    assert replay["status"] == "success"
    assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
    assert "unchecked" not in replay["fidelity"]
    check = _check(replay, "file_effects")
    assert (check["equal"], check["finding"]) == (None, "not_observed")
    printed = " ".join(result.output.split())
    assert "not compared: file_effects" in printed
    assert "file effects were not recorded for this capsule" in printed
    gate = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert gate.exit_code == 4, gate.output


def test_an_incomplete_file_effects_record_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that is present but unusable is an inconsistency: fail closed."""
    capsule = _capture(env, monkeypatch)
    doc = json.loads((capsule / "file-effects.json").read_text())
    doc["complete"], doc["reason"] = False, "1 observed process(es) ended without handing off"
    (capsule / "file-effects.json").write_text(json.dumps(doc))
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    del manifest["evidence_digests"]["file-effects.json"]
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    result, replay, _dir = _replay(env, capsule)

    assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
    assert "unchecked" not in replay["fidelity"]
    assert "not compared: file_effects" in " ".join(result.output.split())


def test_a_capsule_that_recorded_no_exit_code_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    del manifest["exit_code"]
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    _result, replay, _dir = _replay(env, capsule)

    assert replay["fidelity"]["verdict"] == "not_compared"
    assert _check(replay, "exit_code")["equal"] is None


def test_require_faithful_only_applies_to_mocked_mode(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch)
    result = runner.invoke(
        app, ["replay", str(capsule), "--mode", "forensic", "--require-faithful",
              "-o", str(env["replays"])]
    )
    assert result.exit_code == 1
    assert "--require-faithful only applies to --mode mocked" in result.output
