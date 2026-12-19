"""What ``nova replay --permissive`` says about a recorded model call it cannot serve.

A streamed OpenAI Chat call is captured, then its logical record loses its reply
(``gen_ai.response.choices: []``), the shape of a record whose response was never
recorded or whose content was not stored. Mocked replay cannot serve it. The SDK
method is still intercepted, so the call does not reach the network: there is no
recorded response left (``model_queue_exhausted``) and the workload gets none. The
report must say the call was not served and how many calls were counted live --
never that it "ran live" when nothing did. An unintercepted call that does run live
(an Ollama ``/api/embed``) is counted, and the text says so.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from replay import test_stream_fragments_replay as _streams
from replay import test_unservable_model_surfaces_e2e as _surfaces
from replay.test_stream_fragments_replay import _chat_events, _Server

pytest.importorskip("openai")

#: The streamed-replay tests' fake model server and capture environment, and the
#: unservable-surface tests' Ollama workload.
server = _streams.server
env = _streams.env
work = _surfaces.work

runner = CliRunner()
ARGUMENTS = ['{"city":"Paris",', '"days":2}']
OLD_TEXT = ("ran live if the workload made them", "not intercepted, live")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _unservable_capsule(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server
) -> Path:
    monkeypatch.setenv("AGENT_KIND", "chat")
    monkeypatch.setenv("COLUMNS", "400")
    server.events = _chat_events(ARGUMENTS)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    stream = capsule / "model-calls.jsonl"
    records = [json.loads(line) for line in stream.read_text().splitlines() if line.strip()]
    for record in records:
        record["gen_ai.response.choices"] = []
    stream.write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def _result(env: dict[str, Path]) -> dict[str, Any]:
    (replay_dir,) = list(env["replays"].iterdir())
    doc: dict[str, Any] = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    return doc


def _surface_message(doc: dict[str, Any]) -> str:
    (message,) = [
        d["message"] for d in doc["replay_contract"]["divergences"]
        if d["kind"] == "model_surface_not_servable"
    ]
    return str(message)


def test_permissive_replay_of_an_intercepted_unservable_call_runs_nothing_live(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    capsule = _unservable_capsule(env, monkeypatch, server)
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--permissive"]
    )
    doc = _result(env)
    # What happens: intercepted, nothing left to serve, the workload gets no reply.
    assert server.hits == 1, "only the capture reached the server"
    assert result.exit_code != 0 and doc["status"] == "failure"
    kinds = [d["kind"] for d in doc["replay_contract"]["divergences"]]
    assert "model_queue_exhausted" in kinds and "model_surface_not_servable" in kinds
    assert doc["replay_contract"]["model_calls_live"] == 0
    assert doc["model_calls_not_servable"] == 1
    # What is said about it.
    message = _surface_message(doc)
    assert "not served from the capsule" in message
    assert "no model call was counted live in this replay" in message
    shown = _flat(result.output)
    assert "not served from the capsule; 0 model calls counted live" in shown
    for old in OLD_TEXT:
        assert old not in message and old not in shown


def test_strict_replay_does_not_predict_that_an_intercepted_call_runs_live(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    capsule = _unservable_capsule(env, monkeypatch, server)
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(env["replays"])])
    assert result.exit_code == 1, result.output
    message = _result(env)["error"]["message"]
    assert "would run live" not in message
    assert "would not be served from the capsule" in message


def test_permissive_replay_of_a_call_that_runs_live_says_it_was_counted(
    work: Any,
) -> None:
    capsule = work.capture("ollama")
    result, doc = work.replay(capsule, "--permissive")
    assert work.server_hits == 1, "the live server answered"
    message = _surface_message(doc)
    assert "1 model call was counted live in this replay (model_calls_live)" in message
    shown = _flat(result.output)
    assert "not served from the capsule; 1 model call counted live" in shown
    for old in OLD_TEXT:
        assert old not in message and old not in shown
