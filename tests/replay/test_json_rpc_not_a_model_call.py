"""A JSON-RPC message is not a model request.

MCP's SSE transport posts its messages to ``/messages/``, a model-API path. Refusing
the ``initialize`` POST left the client waiting for a reply that never came, so the
path rule, and the recorded-host rule, leave a bare JSON-RPC 2.0 message alone.
Loopback only.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.cli.main import app
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import ReplayUnrecordedModelCallError
from novafabric.replay._unrecorded_model_call import is_json_rpc_message, model_api_path

runner = CliRunner()

INITIALIZE = b'{"jsonrpc":"2.0","id":0,"method":"initialize","params":{}}'
MODEL_REQUEST = b'{"model":"m","messages":[]}'

# A real MCP handshake over SSE. The alarm and the waits keep a hung handshake short.
SSE_AGENT = """\
import asyncio, signal, socket, threading, time

import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.server.fastmcp import FastMCP

signal.alarm(60)
with socket.socket() as probe:
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
mcp = FastMCP('probe')


@mcp.tool()
def ping() -> str:
    return 'pong'


server = uvicorn.Server(
    uvicorn.Config(mcp.sse_app(), host='127.0.0.1', port=port, log_level='error'))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)


async def main() -> None:
    async with sse_client(f'http://127.0.0.1:{port}/sse') as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), 15)
            tools = await asyncio.wait_for(session.list_tools(), 15)
            print('tools', [t.name for t in tools.tools], flush=True)


asyncio.run(main())
server.should_exit = True
"""

# The same kind of message through the two other seams.
CLIENTS_AGENT = """\
import asyncio, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import aiohttp, requests


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.send_response(202)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{server.server_port}/messages/'
message = {'jsonrpc': '2.0', 'method': 'notifications/initialized'}
print(requests.post(url, json=message, timeout=10).status_code)


async def main() -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=message) as response:
            print(response.status)


asyncio.run(main())
server.shutdown()
"""


@pytest.mark.parametrize(
    ("body", "bare"),
    [
        (INITIALIZE, True),
        (b'{"jsonrpc":"2.0","method":"notifications/initialized"}', True),
        (b'{"jsonrpc":"2.0","id":1,"result":{}}', True),
        (b'{"jsonrpc":"2.0","id":1,"error":{"code":-1,"message":"no"}}', True),
        (b'{"jsonrpc":"2.0","id":1,"method":"x","model":"m"}', False),
        (b'{"jsonrpc":"2.0","method":"x","messages":[]}', False),
        (b'{"jsonrpc":"1.0","method":"x"}', False),
        (b'{"jsonrpc":"2.0","id":1}', False),
        (b'[{"jsonrpc":"2.0","method":"x"}]', False),
        (MODEL_REQUEST, False),
        (b"not json", False),
        (None, False),
    ],
)
def test_only_a_bare_json_rpc_message_counts_as_one(body: bytes | None, bare: bool) -> None:
    assert is_json_rpc_message(body) is bare


def test_a_path_parameter_does_not_hide_a_model_path() -> None:
    assert model_api_path("http://127.0.0.1:9/v1/chat/completions;v=1") == "/chat/completions"


def _strict(tmp_path: Path, records: list[dict[str, Any]]) -> tuple[Any, Path]:
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(records, divergence_policy="fail", events=ReplayEventLog(log))
    dispatcher._registry = load_url_registry()
    return dispatcher, log


def _unreadable() -> bytes:
    raise RuntimeError("streaming request body")


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/messages", lambda: MODEL_REQUEST),
        ("/v1/chat/completions", lambda: INITIALIZE),  # the exemption is /messages only
        ("/messages/", _unreadable),
    ],
)
def test_a_post_that_could_ask_a_model_is_still_refused(
    tmp_path: Path, path: str, body: Any
) -> None:
    dispatcher, _log = _strict(tmp_path, [])
    with pytest.raises(ReplayUnrecordedModelCallError):
        dispatcher._count_unrecorded_live("POST", f"http://127.0.0.1:9{path}", body)


def test_a_json_rpc_message_to_messages_or_a_recorded_host_is_left_alone(
    tmp_path: Path,
) -> None:
    record = {
        "model_call_id": "m-1",
        "gen_ai.system": "openai",
        "endpoint": "http://gateway.test:4000/v1/chat/completions",
    }
    dispatcher, log = _strict(tmp_path, [record])
    for url in (
        "http://127.0.0.1:9/messages/?session_id=1",
        "http://gateway.test:4000/mcp",
        "http://gateway.test:4000/messages",
    ):
        assert not dispatcher._count_unrecorded_live("POST", url, lambda: INITIALIZE)
    assert not log.exists() or read_events(log) == []
    with pytest.raises(ReplayUnrecordedModelCallError):
        dispatcher._count_unrecorded_live(
            "POST", "http://gateway.test:4000/mcp", lambda: MODEL_REQUEST
        )


def _capture_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str, *flags: str
) -> dict[str, Any]:
    work = tmp_path / "work"
    work.mkdir()
    (work / "agent.py").write_text(agent)
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    captured = runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    assert captured.exit_code == 0, captured.output
    capsule = next((tmp_path / "capsules").iterdir())
    replayed = runner.invoke(
        app, ["replay", *flags, "--output-dir", str(tmp_path / "replays"), str(capsule)])
    result = yaml.safe_load(
        next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text())
    assert replayed.exit_code == 0, (replayed.output, result.get("replay_contract"))
    return result


@pytest.mark.parametrize("flags", [(), ("--permissive",)], ids=["strict", "permissive"])
def test_an_mcp_sse_handshake_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    result = _capture_and_replay(tmp_path, monkeypatch, SSE_AGENT, *flags)

    contract = result["replay_contract"]
    assert result["status"] == "success"
    assert contract["model_calls_live"] == 0
    assert [d["kind"] for d in contract.get("divergences", [])
            if d["kind"] == "unrecorded_model_call"] == []


def test_a_json_rpc_message_through_requests_and_aiohttp_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _capture_and_replay(tmp_path, monkeypatch, CLIENTS_AGENT)

    assert result["status"] == "success"
    assert result["replay_contract"]["model_calls_live"] == 0
