"""A reply still unread when an in-process capture ends is recorded, not dropped.

``@agent`` closed the capsule to writes before the unread replies were written, so
a function that returned a streamed reply lost its call. The record now written
holds no text unless the run opted in: none was stored for that call before.
"""
from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.sdk import agent

PROMPT = "CANARY-PROMPT-unread"
REPLY = "CANARY-REPLY-unread"


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = json.dumps({
            "id": "c1", "object": "chat.completion", "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": REPLY}}],
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{server.server_address[1]}"
    registry = tmp_path / "registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        f'  - match: "{host}"\n    gen_ai_system: openai\n    transport: http\n'
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    try:
        yield f"http://{host}/v1/chat/completions"
    finally:
        server.shutdown()
        server.server_close()


def _body() -> dict[str, Any]:
    return {"model": "m", "messages": [{"role": "user", "content": PROMPT}]}


def _requests(url: str) -> Any:
    requests = pytest.importorskip("requests")
    return requests.post(url, json=_body(), timeout=10, stream=True)


def _urllib(url: str) -> Any:
    return urllib.request.urlopen(
        urllib.request.Request(url, json.dumps(_body()).encode()), timeout=10)


CLIENTS: list[Callable[[str], Any]] = [_requests, _urllib]


def _run(url: str, store: Path, client: Callable[[str], Any]) -> tuple[Path, Any]:
    kept = agent("probe", "1", capsule_dir=store)(lambda: client(url))()
    [capsule] = store.iterdir()
    return capsule, kept  # held: dropping it would record it during the test


def _stored(capsule: Path) -> bytes:
    return b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())


@pytest.mark.parametrize("client", CLIENTS)
def test_the_unread_reply_is_recorded_without_text(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], Any],
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)

    capsule, kept = _run(url, tmp_path / "store", client)

    [record] = [json.loads(line) for line in
                (capsule / "model-calls.jsonl").read_text().splitlines()]
    assert record["status"] == "partial"
    assert record["gen_ai.request.messages"] == []
    assert PROMPT.encode() not in _stored(capsule)
    assert not (capsule / "capture-health.json").exists()
    kept.close()


@pytest.mark.parametrize("client", CLIENTS)
def test_an_opted_in_run_keeps_the_request(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    client: Callable[[str], Any],
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    capsule, kept = _run(url, tmp_path / "store", client)

    [record] = [json.loads(line) for line in
                (capsule / "model-calls.jsonl").read_text().splitlines()]
    assert record["gen_ai.request.messages"] == _body()["messages"]
    kept.close()
