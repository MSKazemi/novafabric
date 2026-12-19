"""ADR-0332 decision 1: a replay that serves recorded responses reads the seal first.

Real ``nova seal init`` + ``nova capture`` of an agent process (the ``openai`` SDK
over an ``httpx.MockTransport`` that answers only during capture). The agent writes
a marker file each time it runs, so "refused" also means "never started".
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")

runner = CliRunner()

SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "replay-result.schema.json"

AGENT = r'''
import json, os
from pathlib import Path
import httpx, openai

CANNED = json.loads(os.environ.get("SEAL_CANNED") or "null")


def handler(request):
    if CANNED is None:
        raise RuntimeError("network reached during replay")
    return httpx.Response(200, json=CANNED)


client = openai.OpenAI(
    api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
)
Path(os.environ["SEAL_MARKER"]).write_text("ran")
resp = client.chat.completions.create(
    model="gpt-4o", messages=[{"role": "user", "content": "hi"}]
)
print("answer:", resp.choices[0].message.content)
'''


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    for var in ("FORCE_COLOR", "COLORTERM", "SEAL_CANNED", "NOVAFABRIC_SEAL_CONFIG",
                "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(var, raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    marker = tmp_path / "marker"
    monkeypatch.setenv("SEAL_MARKER", str(marker))
    home = tmp_path / "nova-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return {"agent": agent, "marker": marker, "home": home,
            "runs": tmp_path / "runs", "replays": tmp_path / "replays",
            "spec": tmp_path / "intervention.yaml"}


def _capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, *, sealed: bool) -> Path:
    if sealed:
        init = runner.invoke(app, ["seal", "init", "--home", str(env["home"])])
        assert init.exit_code == 0, init.output
    monkeypatch.setenv("SEAL_CANNED", json.dumps(openai_body(content="Paris", rid="r1")))
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    monkeypatch.delenv("SEAL_CANNED")
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    assert (capsule / ".seal").is_dir() is sealed, result.output
    env["marker"].unlink()
    return capsule


def _replay(
    env: dict[str, Path], capsule: Path, *args: str
) -> tuple[Any, dict[str, Any], Path]:
    before = set(env["replays"].iterdir()) if env["replays"].exists() else set()
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"]), *args])
    (replay_dir,) = set(env["replays"].iterdir()) - before
    replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    jsonschema.validate(replay, json.loads(SCHEMA.read_text()))
    return result, replay, replay_dir


def _change_recorded_response(capsule: Path) -> None:
    stream = capsule / "model-calls.jsonl"
    text = stream.read_text()
    assert "Paris" in text
    stream.write_text(text.replace("Paris", "Rome"))


def _mode_args(env: dict[str, Path], mode: str) -> list[str]:
    if mode == "mocked":
        return []
    env["spec"].write_text(yaml.safe_dump({
        "target": {"stream": "model-calls", "match": {"field": "gen_ai.request.model",
                                                      "equals": "gpt-4o"}},
        "mutate_payload": {"gen_ai.request.model": "gpt-4o-mini"},
    }))
    return ["--mode", "intervention", "--intervention-file", str(env["spec"])]


def _assert_refused(
    env: dict[str, Path], result: Any, replay: dict[str, Any], replay_dir: Path, reason: str
) -> None:
    assert result.exit_code == 1, (result.output, replay)
    assert replay["status"] == "aborted"
    assert replay["capsule_seal"] == {"state": "invalid", "reason": reason}
    assert replay["error"]["type"] == "CapsuleSealInvalid"
    assert reason in replay["error"]["message"]
    assert replay["model_calls_mocked"] == replay["tool_calls_mocked"] == 0
    assert not env["marker"].exists(), "the command ran"
    assert not (replay_dir / "model-calls.jsonl").exists()
    assert reason in result.output


def test_a_sealed_capsule_is_replayed_and_labelled_verified(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=True)
    result, replay, _dir = _replay(env, capsule, "--require-faithful")

    assert result.exit_code == 0, (result.output, replay)
    assert replay["capsule_seal"] == {"state": "verified"}
    assert replay["model_calls_mocked"] == 1
    assert env["marker"].exists()
    assert "capsule seal: verified" in result.output


def test_a_capsule_without_a_seal_is_replayed_and_labelled_unsealed(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=False)
    result, replay, _dir = _replay(env, capsule)

    assert result.exit_code == 0, (result.output, replay)
    assert replay["capsule_seal"] == {"state": "unsealed"}
    assert replay["fidelity"]["verdict"] == "faithful"
    assert "capsule seal: unsealed" in result.output


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_seal_that_does_not_verify_refuses_the_replay(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    capsule = _capture(env, monkeypatch, sealed=True)
    _change_recorded_response(capsule)
    result, replay, replay_dir = _replay(env, capsule, *_mode_args(env, mode))

    _assert_refused(env, result, replay, replay_dir, "evidence_modified")
    if mode == "mocked":
        assert replay["fidelity"] == {
            "verdict": "failed", "normalization": "none", "checks": [],
            "reason": "the replay was refused before the command ran",
        }
    else:
        assert "fidelity" not in replay


def test_a_stream_that_no_longer_parses_is_refused_by_name_not_by_a_traceback(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=True)
    stream = capsule / "model-calls.jsonl"
    stream.write_bytes(stream.read_bytes()[:40])
    result, replay, replay_dir = _replay(env, capsule)

    _assert_refused(env, result, replay, replay_dir, "evidence_modified")


def test_a_seal_entry_that_is_not_a_directory_is_refused(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=False)
    (capsule / ".seal").write_text("not a seal")
    result, replay, replay_dir = _replay(env, capsule)

    _assert_refused(env, result, replay, replay_dir, "seal_not_a_directory")


def test_a_dry_run_says_what_the_real_run_would_do(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=True)
    result, replay, _dir = _replay(env, capsule, "--dry-run")
    assert result.exit_code == 0, result.output
    assert replay["capsule_seal"] == {"state": "verified"}

    _change_recorded_response(capsule)
    result, replay, replay_dir = _replay(env, capsule, "--dry-run")
    assert result.exit_code == 1, result.output
    assert replay["status"] == "dry_run"
    assert replay["error"]["type"] == "CapsuleSealInvalid"
    assert "REFUSED:" in (replay_dir / "dry_run_report.txt").read_text()


def test_a_file_the_seal_does_not_name_is_said_beside_the_verified_state(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``nova verify`` reports such a file and does not fail on it (ADR-0251), so
    neither does replay; the result does not claim the seal covers it."""
    capsule = _capture(env, monkeypatch, sealed=True)
    assert not (capsule / "outputs" / "stderr.txt").exists()
    (capsule / "outputs").mkdir(exist_ok=True)
    (capsule / "outputs" / "stderr.txt").write_text("added later\n")
    result, replay, _dir = _replay(env, capsule)

    assert replay["capsule_seal"] == {"state": "verified", "reason": "unbound_files"}
    assert "does not cover every file" in " ".join(result.output.split())


def test_a_mode_that_serves_nothing_reports_the_seal_and_does_not_refuse(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(env, monkeypatch, sealed=True)
    _change_recorded_response(capsule)
    result, replay, _dir = _replay(env, capsule, "--mode", "forensic")

    assert result.exit_code == 0, result.output
    assert replay["capsule_seal"]["state"] == "invalid"
    assert "capsule seal: invalid" in " ".join(result.output.split())


def test_a_replay_refused_on_the_seal_is_not_attested(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.evidence.reperformance import (
        NotAttestableError,
        build_reperformance_attestation,
    )
    from novafabric.replay import ReplayEngine, ReplayFlags

    capsule = _capture(env, monkeypatch, sealed=True)
    _change_recorded_response(capsule)
    result = ReplayEngine(capsule, ReplayFlags(mode="mocked"), base_dir=env["replays"]).run()

    with pytest.raises(NotAttestableError, match="evidence_modified"):
        build_reperformance_attestation(capsule, result)
