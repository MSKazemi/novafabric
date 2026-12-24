"""``nova replay --refuse-undeclared``: a model reply that asks for an undeclared function is
refused before the function runs; without the flag nothing changes; a declared tool is served.

A real agent runs under ``nova capture`` (the real ``openai`` SDK over an ``httpx.MockTransport``)
and is re-run by mocked ``nova replay`` with the network refused. The model asks for one of two
functions: ``get_weather``, undeclared (nothing records it, so replay has no answer for it), or
``lookup``, a ``record.tool`` boundary. Each function appends a line to a side log when its body
runs, so "the body did not run" is observed, not inferred.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")

runner = CliRunner()

AGENT = r'''
import json, os
import httpx
from openai import OpenAI
from novafabric.capture import record

CANNED = json.loads(os.environ.get("AGENT_CANNED") or "null")  # unset during replay
_served = [0]


def _transport(request):
    if CANNED is None:
        raise RuntimeError("network reached during replay")
    body = CANNED[_served[0]]
    _served[0] += 1
    return httpx.Response(200, json=body)


client = OpenAI(api_key="sk-test", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(_transport)))


def side(text):
    with open(os.environ["AGENT_SIDE"], "a") as fh:
        fh.write(text + "\n")


def get_weather(city):
    side("weather ran")  # undeclared: nothing records or intercepts it
    return f"{city}: sunny"


@record.tool(mutation_class="none")
def lookup(city):
    side("lookup ran")
    return {"city": city, "stock": 3}


FUNCTIONS = {"get_weather": get_weather, "lookup": lookup}
messages = [{"role": "user", "content": "check Paris"}]
first = client.chat.completions.create(model="gpt-4o", messages=messages)
call = first.choices[0].message.tool_calls[0]
messages.append({"role": "assistant", "content": None, "tool_calls": [{
    "id": call.id, "type": "function",
    "function": {"name": call.function.name, "arguments": call.function.arguments}}]})
result = FUNCTIONS[call.function.name](**json.loads(call.function.arguments))
messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
final = client.chat.completions.create(model="gpt-4o", messages=messages)
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump({"final": final.choices[0].message.content}, fh)
'''

#: The model asks for ``get_weather`` (undeclared), then answers.
UNDECLARED = [
    openai_body(tool_calls=[("call_W", "get_weather", {"city": "Paris"})], rid="r1"),
    openai_body(content="It is sunny.", rid="r2"),
]
#: The model asks for ``lookup`` (a ``record.tool`` boundary), then answers.
DECLARED = [
    openai_body(tool_calls=[("call_L", "lookup", {"city": "Paris"})], rid="r1"),
    openai_body(content="Three left.", rid="r2"),
]


class Env:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, canned: list[Any]) -> None:
        self.canned = canned
        self.agent = root / "agent.py"
        self.agent.write_text(AGENT)
        self.out = root / "out.json"
        self.side = root / "side.log"
        self.runs = root / "runs"
        self.replays = root / "replays"
        self._mp = monkeypatch
        monkeypatch.setenv("AGENT_OUT", str(self.out))
        monkeypatch.setenv("AGENT_SIDE", str(self.side))
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
        monkeypatch.delenv("NOVAFABRIC_REPLAY_REFUSE_UNDECLARED", raising=False)

    def capture(self) -> dict[str, Any]:
        self._mp.setenv("AGENT_CANNED", json.dumps(self.canned))
        result = runner.invoke(
            app, ["capture", "--output-dir", str(self.runs), sys.executable, str(self.agent)]
        )
        assert result.exit_code == 0, result.output
        self._mp.delenv("AGENT_CANNED")
        captured = json.loads(self.out.read_text())
        self.out.unlink()
        self.side.unlink()  # the replay's side log starts empty
        return captured

    @property
    def capsule(self) -> Path:
        (capsule,) = [p for p in self.runs.iterdir() if (p / "capsule.yaml").exists()]
        return capsule

    def replay(self, *args: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        before = set(self.replays.iterdir()) if self.replays.exists() else set()
        result = runner.invoke(
            app, ["replay", str(self.capsule), "-o", str(self.replays), *args]
        )
        (replay_dir,) = set(self.replays.iterdir()) - before
        replay = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        observed = json.loads(self.out.read_text()) if self.out.exists() else {}
        if self.out.exists():
            self.out.unlink()
        return result, replay, observed

    @property
    def side_effects(self) -> list[str]:
        return self.side.read_text().splitlines() if self.side.exists() else []


@pytest.fixture
def undeclared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch, UNDECLARED)


@pytest.fixture
def declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch, DECLARED)


def test_an_undeclared_function_is_refused_before_it_runs_with_the_flag(
    undeclared: Env,
) -> None:
    captured = undeclared.capture()
    assert undeclared.side_effects == []

    result, replay, observed = undeclared.replay("--refuse-undeclared")

    assert result.exit_code == 2, result.output
    assert replay["status"] == "aborted"
    assert replay["error"]["type"] == "UndeclaredToolRefused"
    assert "get_weather" in replay["error"]["message"]
    assert "get_weather" in result.output
    assert undeclared.side_effects == []  # the body never ran
    assert observed == {}  # the workload never got the reply, so it did not finish
    assert captured == {"final": "It is sunny."}


def test_an_undeclared_function_runs_live_without_the_flag(undeclared: Env) -> None:
    captured = undeclared.capture()

    result, replay, observed = undeclared.replay()

    assert "UndeclaredToolRefused" not in json.dumps(replay)
    assert undeclared.side_effects == ["weather ran"]  # unchanged default: it runs live
    assert observed == captured
    assert result.exit_code == 0, result.output


def _undeclared_check(replay: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in replay["fidelity"]["checks"] if c["name"] == "undeclared_tool_calls"]


def test_a_replay_of_an_undeclared_function_says_so(undeclared: Env) -> None:
    """Without the flag the function still runs live, and the result says so: by name,
    with what to do, and never ``faithful``."""
    undeclared.capture()

    result, replay, _ = undeclared.replay("--require-faithful")

    (check,) = _undeclared_check(replay)
    assert check["equal"] is None  # nothing was seen to differ
    assert "advisory" not in check
    assert check["replayed"] == ["get_weather"]
    said = " ".join(result.output.split())
    assert "[LIVE] tool call (undeclared: get_weather)" in said
    assert "'get_weather' ran live" in said
    assert "record it with record.tool" in said
    assert replay["fidelity"]["verdict"] == "not_compared", replay["fidelity"]
    assert replay["status"] == "success"  # the replay itself is not refused
    assert result.exit_code == 4, result.output


def test_a_refused_function_is_not_reported_as_having_run(undeclared: Env) -> None:
    undeclared.capture()

    _, replay, _ = undeclared.replay("--refuse-undeclared")

    assert _undeclared_check(replay) == []


def test_a_served_tool_adds_no_undeclared_check(declared: Env) -> None:
    declared.capture()

    _, replay, _ = declared.replay()

    assert _undeclared_check(replay) == []
    assert replay["status"] == "success", replay.get("divergence_reason")


def test_a_declared_tool_is_still_served_with_the_flag(declared: Env) -> None:
    captured = declared.capture()  # the capture ran lookup; its side log is cleared

    result, replay, observed = declared.replay("--refuse-undeclared")

    assert result.exit_code == 0, result.output
    assert replay["status"] == "success", replay.get("divergence_reason")
    assert "error" not in replay
    assert declared.side_effects == []  # served from the capsule, body not run
    assert observed == captured
