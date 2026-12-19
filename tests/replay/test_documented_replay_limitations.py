"""Documented replay limitations, each as a strict xfail that states what is wanted.

Every case captures a real process, replays it and asserts the behaviour a replay without the
limitation would have. Today it does not: the case is ``xfail(strict=True)`` and names the
sentence of ``docs/architecture/replay-modes.md`` that says so. When a limitation is fixed the
case XPASSes, which fails the run until the mark and the sentence are removed.

Only the limitation may produce an ``AssertionError``. A capture or replay that did not happen
ends in ``pytest.fail``, which ``raises=AssertionError`` does not absorb, so a broken harness is
never counted as a known limitation.

A case whose limitation turned out not to exist is a plain regression test, and the page is
corrected instead.

These are not golden oracles: the ``golden-capsule`` job allows no xfail, so they live outside
``tests/replay/fidelity``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import write_fake_anthropic
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("openai")

DOC = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "replay-modes.md"
_runner = CliRunner()

#: One workload per limitation, chosen by ``LIMIT``. ``PHASE`` changes what the outside world
#: answers, so a replay that reproduces the capture did not ask it. ``SIDE`` logs what ran live.
_AGENT = r'''
import asyncio, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LIMIT, PHASE = os.environ["LIMIT"], os.environ["PHASE"]


def side(line):
    with open(os.environ["SIDE"], "a") as fh:
        fh.write(line + "\n")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        side("server " + self.path)
        data = json.dumps(
            {"model": "m", "message": {"role": "assistant", "content": PHASE}, "done": True,
             "choices": [{"message": {"content": PHASE}}]}
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def undeclared_function():
    def send_mail():
        side("body send_mail")
        return "sent"

    return send_mail()


def aiohttp_model_call():
    import aiohttp

    async def run():
        url = serve() + "/mistral/v1/chat/completions"
        async with aiohttp.ClientSession() as session:
            body = {"model": "m", "messages": [{"role": "user", "content": "q"}]}
            async with session.post(url, json=body) as reply:
                return (await reply.json())["choices"][0]["message"]["content"]

    return asyncio.run(run())


def ollama_over_requests():
    import requests

    base = serve()
    os.environ["OLLAMA_HOST"] = base
    body = {"model": "m", "messages": [{"role": "user", "content": "q"}], "stream": False}
    return requests.post(base + "/api/chat", json=body, timeout=10).json()["message"]["content"]


def changed_prompt():
    import httpx, openai

    def handler(request):
        side("model")
        return httpx.Response(200, json={
            "id": "c", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": PHASE}}]})

    client = openai.OpenAI(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1",
                           http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    prompt = "delete nothing" if PHASE == "capture" else "delete everything"
    reply = client.chat.completions.create(
        model="m", messages=[{"role": "user", "content": prompt}])
    return reply.choices[0].message.content


def responses_event_sequence():
    import httpx, openai

    def event(i, kind, **over):
        return {"type": kind, "sequence_number": i, **over}

    def handler(request):
        body = {"id": "r", "object": "response", "created_at": 0, "model": "m", "output": [],
                "status": "in_progress", "parallel_tool_calls": True, "tool_choice": "auto",
                "tools": [], "error": None, "incomplete_details": None, "usage": None}
        events = [
            event(0, "response.created", response=body),
            event(1, "response.output_text.delta", item_id="m", output_index=0,
                  content_index=0, delta="hi", logprobs=[]),
            event(2, "error", code="server_error", message="x", param=None),
        ]
        payload = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx.Response(200, content=payload.encode(),
                              headers={"content-type": "text/event-stream"})

    client = openai.OpenAI(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1",
                           http_client=httpx.Client(transport=httpx.MockTransport(handler)),
                           max_retries=0)
    return [e.type for e in client.responses.create(model="m", input="q", stream=True)]


def anthropic_thinking():
    import anthropic

    reply = anthropic.Anthropic().messages.create(
        model="claude-x", max_tokens=5, messages=[{"role": "user", "content": "q"}])
    return [block.type for block in reply.content]


def mcp_structured_content():
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session

    server = FastMCP("limits")

    @server.tool()
    def lookup(x: int) -> dict[str, int]:
        side("body lookup")
        return {"value": x * 2}

    async def run():
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            result = await session.call_tool("lookup", {"x": 21})
            return result.structuredContent

    return asyncio.run(run())


out = globals()[LIMIT]()
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump(out, fh)
'''


@dataclass
class Outcome:
    captured: Any
    replayed: Any
    report: dict[str, Any]
    ran_live: list[str]


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, level: str | None = None
) -> Outcome:
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT)
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/mistral/'\n"
        "    match_kind: regex\n    gen_ai_system: mistral\n"
    )
    out, side = tmp_path / "out.json", tmp_path / "side.log"
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    for var in ("FORCE_COLOR", "COLORTERM", "OLLAMA_BASE_URL", "OLLAMA_HOST",
                "NOVA_CAPTURE_LEVEL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    env = {"LIMIT": limit, "AGENT_OUT": str(out), "SIDE": str(side), "NO_PROXY": "127.0.0.1",
           "NOVAFABRIC_URL_REGISTRY": str(registry)}
    if limit == "anthropic_thinking":
        sdk = write_fake_anthropic(tmp_path / "fake_sdk")
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [str(sdk), os.environ.get("PYTHONPATH")])
        )
        env["FAKE_ANTHROPIC_CANNED"] = json.dumps([{
            "id": "msg_1", "model": "claude-x", "stop_reason": "end_turn",
            "content": [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "ok"}],
        }])
    if level is not None:
        env["NOVA_CAPTURE_LEVEL"] = level
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    monkeypatch.setenv("PHASE", "capture")
    result = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    if result.exit_code != 0 or not out.exists():
        pytest.fail(f"capture did not run:\n{result.output}")
    captured = json.loads(out.read_text())
    out.unlink()
    side.unlink(missing_ok=True)
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]

    monkeypatch.setenv("PHASE", "replay")
    monkeypatch.delenv("FAKE_ANTHROPIC_CANNED", raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)  # the level is a capture setting
    result = _runner.invoke(app, ["replay", str(capsule), "-o", str(replays)])
    made = list(replays.iterdir()) if replays.exists() else []
    if len(made) != 1:
        pytest.fail(f"no replay result:\n{result.output}")
    return Outcome(
        captured=captured,
        replayed=json.loads(out.read_text()) if out.exists() else None,
        report=yaml.safe_load((made[0] / "replay_result.yaml").read_text()),
        ran_live=side.read_text().splitlines() if side.exists() else [],
    )


def _limitation(issue: int, says: str) -> pytest.MarkDecorator:
    """Strict xfail for one documented limitation.

    *says* is quoted from the replay docs; *issue* is the public issue that tracks it.
    """
    return pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason=f"documented limitation, see #{issue} (docs/architecture/replay-modes.md): {says}",
    )


@_limitation(695, "HTTP, shell, filesystem, framework-native tools")
def test_an_undeclared_function_does_not_run_during_replay(tmp_path, monkeypatch) -> None:
    outcome = _run(tmp_path, monkeypatch, "undeclared_function")
    assert outcome.ran_live == []


@_limitation(696, "By default an `aiohttp` response body is stored only when captured with")
def test_a_model_call_over_aiohttp_is_served(tmp_path, monkeypatch) -> None:
    outcome = _run(tmp_path, monkeypatch, "aiohttp_model_call")
    assert outcome.replayed == outcome.captured


def test_a_model_call_over_aiohttp_is_served_when_opted_in(tmp_path, monkeypatch) -> None:
    """The limitation above is the default; this is the opt-in that removes it."""
    outcome = _run(tmp_path, monkeypatch, "aiohttp_model_call", level="forensic")
    assert outcome.replayed == outcome.captured
    assert outcome.ran_live == []
    assert outcome.report["status"] == "success"


def test_an_ollama_call_over_requests_is_served_by_the_generic_wire_layer(
    tmp_path, monkeypatch
) -> None:
    """Not a limitation: the docs said it was, and the strict xfail for it XPASSed."""
    outcome = _run(tmp_path, monkeypatch, "ollama_over_requests")
    assert outcome.replayed == outcome.captured
    assert outcome.ran_live == []
    assert outcome.report["status"] == "success"


def test_a_changed_prompt_is_not_reported_as_success(tmp_path, monkeypatch) -> None:
    outcome = _run(tmp_path, monkeypatch, "changed_prompt")
    assert outcome.report["status"] != "success"


def test_a_replayed_responses_stream_has_the_delivered_event_sequence(
    tmp_path, monkeypatch
) -> None:
    outcome = _run(tmp_path, monkeypatch, "responses_event_sequence")
    assert outcome.replayed == outcome.captured


@_limitation(699, "only the type and count of such a block are kept")
def test_an_anthropic_thinking_block_is_served_back(tmp_path, monkeypatch) -> None:
    outcome = _run(tmp_path, monkeypatch, "anthropic_thinking")
    assert outcome.replayed == outcome.captured


def test_an_anthropic_thinking_block_is_served_back_at_forensic(tmp_path, monkeypatch) -> None:
    """The limitation above is the default; a capture at this level does not have it."""
    outcome = _run(tmp_path, monkeypatch, "anthropic_thinking", level="forensic")
    assert outcome.replayed == outcome.captured


def test_mcp_structured_content_is_served_back(tmp_path, monkeypatch) -> None:
    pytest.importorskip("mcp")
    outcome = _run(tmp_path, monkeypatch, "mcp_structured_content")
    assert outcome.replayed == outcome.captured


def test_every_limitation_quotes_a_sentence_the_docs_still_hold() -> None:
    """An xfail that outlives its sentence would hide a gap the docs no longer admit."""
    page = " ".join(DOC.read_text().split())
    quoted = [
        mark.kwargs["reason"].split("): ", 1)[1]
        for name, case in list(globals().items())
        if name.startswith("test_")
        for mark in getattr(case, "pytestmark", [])
        if mark.name == "xfail"
    ]
    assert len(quoted) == 3
    reasons = [
        mark.kwargs["reason"]
        for name, case in list(globals().items())
        if name.startswith("test_")
        for mark in getattr(case, "pytestmark", [])
        if mark.name == "xfail"
    ]
    assert sorted(re.findall(r"see #(\d+) ", " ".join(reasons))) == [
        "695", "696", "699"
    ]
    missing = [says for says in quoted if not re.search(re.escape(says), page)]
    assert missing == []
