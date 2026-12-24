"""A model request on a path replay does not know is recognised by its body.

``POST http://127.0.0.1:PORT/v1/chat`` with a chat body was sent live, and the strict
replay ended ``status: success``, exit 0, over a ``diverged`` verdict. An ordinary local
API that only has a ``model`` field is still reached. Loopback only.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import _model_request
from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.cli.main import app
from novafabric.replay import _unrecorded_model_call as rule
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import ReplayUnrecordedModelCallError

runner = CliRunner()

MODEL_BODIES: dict[str, dict[str, Any]] = {
    "chat": {"model": "m", "messages": [{"role": "user", "content": "q"}]},
    "prompt": {"model": "m", "prompt": "q"},
    "embed": {"model": "m", "input": ["q"]},
    "inputs": {"model": "m", "inputs": "q"},
    "contents": {"model": "m", "contents": [{"parts": []}]},
    "nested-input": {"model": "m", "input": {"messages": []}},
    "cohere-v1-chat": {"model": "m", "message": "q", "stream": False},
    "cohere-v2-embed": {"model": "m", "texts": ["q"], "input_type": "search_query"},
    "rerank": {"model": "m", "query": "q", "documents": ["d"]},
    "bedrock-async": {"modelId": "m", "modelInput": {"text": "q"}},
}

ORDINARY_BODIES: dict[str, Any] = {
    "model-only": {"model": "thermostat-3"},
    "device": {"model": "thermostat-3", "room": "kitchen", "temperature": 21},
    "device-message": {"model": "thermostat-3", "message": "battery low"},
    "structured-input": {"model": "thermostat-3", "input": {"celsius": 21}},
    "numeric-input": {"model": "thermostat-3", "input": 21},
    "message-count": {"model": "thermostat-3", "messages": 4},
    "query-only": {"model": "car", "query": "red"},
    "messages-only": {"messages": ["a"]},
    "prompt-only": {"prompt": "continue?"},
    "model-not-a-name": {"model": {"id": 1}, "input": "x"},
    "empty-model": {"model": " ", "input": "x"},
    "a-list": [{"model": "m", "messages": []}],
    "json-rpc": {
        "jsonrpc": "2.0", "id": 1, "method": "x", "params": {"model": "m", "messages": []},
    },
}


@pytest.mark.parametrize("name", sorted(MODEL_BODIES))
def test_a_model_request_body_is_recognised(name: str) -> None:
    text = json.dumps(MODEL_BODIES[name])
    for body in (text, text.encode(), bytearray(text.encode()), memoryview(text.encode())):
        assert rule.is_model_request_body(body)


@pytest.mark.parametrize("name", sorted(ORDINARY_BODIES))
def test_an_ordinary_body_is_not_a_model_request(name: str) -> None:
    assert not rule.is_model_request_body(json.dumps(ORDINARY_BODIES[name]))


@pytest.mark.parametrize("body", [None, b"", b"not json", b"\xff\xfe", 7, "[" * 100_000])
def test_a_body_that_is_not_json_is_not_a_model_request(body: Any) -> None:
    assert not rule.is_model_request_body(body)


def test_a_body_over_the_limit_is_not_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps(MODEL_BODIES["chat"])
    monkeypatch.setattr(_model_request, "MAX_JUDGED_BODY", len(body))
    assert rule.is_model_request_body(body)
    monkeypatch.setattr(_model_request, "MAX_JUDGED_BODY", len(body) - 1)
    assert not rule.is_model_request_body(body)


def _dispatcher(log: Path, policy: str) -> Any:
    dispatcher = MockModelDispatcher([], divergence_policy=policy, events=ReplayEventLog(log))
    dispatcher._registry = load_url_registry()
    return dispatcher


def test_a_streamed_body_is_not_consumed_to_judge_it(tmp_path: Path) -> None:
    pulled: list[int] = []

    def chunks() -> Iterator[bytes]:
        pulled.append(1)
        yield json.dumps(MODEL_BODIES["chat"]).encode()

    request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat", content=chunks())
    assert _dispatcher(tmp_path / "log", "fail").transport_target(request) is None
    assert pulled == []


def test_the_divergence_quotes_nothing_of_the_body_or_path(tmp_path: Path) -> None:
    url = "http://127.0.0.1:9/private-path"
    body = json.dumps({"model": "private-name", "prompt": "private-text"}).encode()
    with pytest.raises(ReplayUnrecordedModelCallError) as refused:
        _dispatcher(tmp_path / "a", "fail")._count_unrecorded_live("POST", url, lambda: body)
    assert "private" not in str(refused.value)
    assert "127.0.0.1:9" in str(refused.value)

    log = tmp_path / "b"
    assert _dispatcher(log, "warn")._count_unrecorded_live("POST", url, lambda: body)
    (live,) = [e for e in read_events(log) if e["event"] == "model_live"]
    assert live["surface"] == rule.MODEL_BODY_SURFACE
    assert "private" not in log.read_text()


# ── end to end ───────────────────────────────────────────────────────────────

CLIENTS = ["httpx", "httpx-async", "requests", "urllib3", "aiohttp"]

AGENT = r'''
import asyncio, json, sys

url, clients, body = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])


def send(client):
    if client == "httpx":
        import httpx
        return httpx.post(url, json=body, timeout=30).status_code
    if client == "httpx-async":
        import httpx

        async def go():
            async with httpx.AsyncClient(timeout=30) as c:
                return (await c.post(url, json=body)).status_code

        return asyncio.run(go())
    if client == "requests":
        import requests
        return requests.post(url, json=body, timeout=30).status_code
    if client == "urllib3":
        import urllib3
        return urllib3.PoolManager().request("POST", url, body=json.dumps(body)).status
    import aiohttp

    async def go():
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=body) as response:
                return response.status

    return asyncio.run(go())


for client in clients:
    try:
        send(client)
    except Exception:
        pass  # a workload that swallows the refusal does not hide it
'''


@pytest.fixture
def server() -> Iterator[tuple[str, list[bytes]]]:
    """``(URL of an unlisted path, bodies that reached it)``."""
    got: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            got.append(self.rfile.read(int(self.headers.get("content-length", 0))))
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/v1/chat", got
    finally:
        httpd.shutdown()
        httpd.server_close()


def _capture_then_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: tuple[str, list[bytes]],
    body: dict[str, Any], *flags: str,
) -> tuple[int, dict[str, Any]]:
    url, got = server
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NOVAFABRIC_URL_REGISTRY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    captured = runner.invoke(app, [
        "capture", "--output-dir", str(tmp_path / "runs"),
        sys.executable, "agent.py", url, json.dumps(CLIENTS), json.dumps(body),
    ])
    assert captured.exit_code == 0, captured.output
    assert len(got) == len(CLIENTS)  # positive control: every client really sends
    got.clear()
    (capsule,) = [p for p in (tmp_path / "runs").iterdir() if (p / "capsule.yaml").exists()]
    replayed = runner.invoke(
        app, ["replay", str(capsule), "-o", str(tmp_path / "replays"), *flags])
    (result,) = (tmp_path / "replays").glob("*/replay_result.yaml")
    return replayed.exit_code, yaml.safe_load(result.read_text())


def test_a_strict_replay_does_not_send_a_model_request_to_an_unlisted_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: tuple[str, list[bytes]]
) -> None:
    code, doc = _capture_then_replay(tmp_path, monkeypatch, server, MODEL_BODIES["chat"])

    assert server[1] == [], "a model request left a strict replay"
    assert (code, doc["status"]) == (1, "failure")
    contract = doc["replay_contract"]
    assert contract["model_calls_live"] == 0
    assert {d["kind"] for d in contract["divergences"]} == {"unrecorded_model_call"}


def test_permissive_sends_and_counts_a_model_request_to_an_unlisted_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: tuple[str, list[bytes]]
) -> None:
    code, doc = _capture_then_replay(
        tmp_path, monkeypatch, server, MODEL_BODIES["chat"], "--permissive")

    assert len(server[1]) == len(CLIENTS)
    assert (code, doc["status"]) == (0, "success")
    assert doc["replay_contract"]["model_calls_live"] == len(CLIENTS)


def test_an_ordinary_local_api_with_a_model_field_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: tuple[str, list[bytes]]
) -> None:
    code, doc = _capture_then_replay(tmp_path, monkeypatch, server, ORDINARY_BODIES["device"])

    assert [json.loads(b) for b in server[1]] == [ORDINARY_BODIES["device"]] * len(CLIENTS)
    assert (code, doc["status"]) == (0, "success")
    assert not doc["replay_contract"].get("divergences")


@pytest.mark.parametrize(
    ("path", "action"),
    [
        ("/model/m/converse", "converse"),
        ("/proxy/model/m/invoke/", "invoke"),
        ("/model/arn:aws:bedrock:r:1:inference-profile%2Fm/converse-stream", "converse-stream"),
        ("/model/arn:x/model/arn:y/invoke", "invoke"),
        ("/model/m/converse%0A", "converse"),
        ("/model/converse", None),
        ("/model/a/b/invoke", None),
        ("/model/arn:/x", None),
        ("/models/m/invoke", None),
        ("/model/m/invoke-later", None),
        ("/invoke", None),
    ],
)
def test_a_bedrock_route_is_recognised(path: str, action: str | None) -> None:
    expected = f"/model/{{modelId}}/{action}" if action else None
    assert _model_request.model_api_path(f"https://h{path}") == expected


def test_a_long_path_does_not_stall_the_workload() -> None:
    """The workload may have been given the URL by someone else. A search quadratic in the
    path took over 40 s for this one; the limit is far above what a linear one needs."""
    url = "https://h" + "/model/arn:x" * 16_000
    started = time.monotonic()
    assert _model_request.model_api_path(url) is None
    assert _model_request.model_api_path(f"{url}/invoke") == "/model/{modelId}/invoke"
    assert time.monotonic() - started < 5
