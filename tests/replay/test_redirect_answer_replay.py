"""A redirect answer the program did not follow is a failed call, and mocked replay
gives it back at its place: the next recorded answer is never served instead of it."""

from __future__ import annotations

import asyncio
import gc
import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import aiohttp
import httpx
import pytest
import requests

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.replay._contract import ReplayEventLog
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import ReplayRecordedErrorUnreconstructableError

RUN_ID = "01K0000000000000000000000A"
BODY = {"model": "m", "messages": [{"role": "user", "content": "q"}], "stream": False}
ANSWER = {
    "model": "m", "done": True, "done_reason": "stop",
    "message": {"role": "assistant", "content": "recorded"},
}


class _Provider(BaseHTTPRequestHandler):
    """The first request is answered with a 307, every later one with an answer."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.server.hits += 1  # type: ignore[attr-defined]
        first = self.server.hits == 1  # type: ignore[attr-defined]
        body = b"" if first else json.dumps(ANSWER).encode()
        self.send_response(307 if first else 200)
        if first:
            self.send_header("location", "/elsewhere")
        else:
            self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    registry = tmp_path / "url_registry.yaml"
    registry.write_text(
        'schema_version: "0.1.0"\npatterns:\n'
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/mistral/'\n"
        "    match_kind: regex\n    gen_ai_system: mistral\n"
        "  - match: '^http://127\\.0\\.0\\.1:[0-9]+/api/'\n"
        "    match_kind: regex\n    gen_ai_system: ollama\n"
    )
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    for var in ("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "HTTP_PROXY", "HTTPS_PROXY",
                "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    server.hits = 0  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _httpx(url: str) -> int:
    with httpx.Client(trust_env=False) as client:
        return client.post(url, json=BODY).status_code


def _requests(url: str) -> int:
    session = requests.Session()
    session.trust_env = False
    return session.post(url, json=BODY, allow_redirects=False).status_code


def _aiohttp(url: str) -> int:
    async def send() -> int:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=BODY, allow_redirects=False) as reply:
                await reply.read()
                return reply.status

    return asyncio.run(send())


def _capture(
    tmp_path: Path, hook_class: type, workload: Callable[[], None]
) -> list[dict[str, Any]]:
    writer = CapsuleWriter(RUN_ID, tmp_path / "capsule")
    writer.open()
    hook = hook_class(writer=writer, parent_span_id="0" * 16)
    hook.install()
    try:
        workload()
        gc.collect()
    finally:
        hook.uninstall()
    lines = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line]


def _replay(tmp_path: Path, records: list[dict[str, Any]], workload: Callable[[], None]) -> None:
    dispatcher = MockModelDispatcher(
        records, divergence_policy="fail",
        events=ReplayEventLog(str(tmp_path / "events.jsonl")),
    )
    dispatcher.install()
    try:
        workload()
    finally:
        dispatcher.uninstall()


@pytest.mark.parametrize(
    "hook_class,post",
    [(HttpxHook, _httpx), (RequestsHook, _requests), (AiohttpHook, _aiohttp)],
)
def test_a_recorded_redirect_answer_is_served_as_the_redirect(
    tmp_path: Path, base: str, hook_class: type, post: Callable[[str], int]
) -> None:
    seen: list[int] = []

    def workload() -> None:
        for _ in range(2):
            seen.append(post(base + "/mistral/v1/chat"))

    records = _capture(tmp_path, hook_class, workload)
    assert [r["status"] for r in records] == ["error", "success"]

    _replay(tmp_path, records, workload)

    assert seen == [307, 200, 307, 200]


def test_a_recorded_ollama_redirect_answer_holds_its_place(tmp_path: Path, base: str) -> None:
    """Recorded Ollama failures are refused, not answered (ADR-0320)."""
    seen: list[int] = []

    def workload() -> None:
        for _ in range(2):
            seen.append(_httpx(base + "/api/chat"))

    records = _capture(tmp_path, HttpxHook, workload)
    assert [r["status"] for r in records] == ["error", "success"]
    assert records[0]["error"]["message"] == "HTTP 307"

    with pytest.raises(ReplayRecordedErrorUnreconstructableError, match="ADR-0320"):
        _replay(tmp_path, records, workload)

    assert seen == [307, 200]
