"""Wire capture leaves the client working, records every call, and keeps no
credential from a URL."""

from __future__ import annotations

import asyncio
import gc
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.events import _url_for_record
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.secrets import redact_record_line

_RUN_ID = "01HXWIRECLIENT000000000000"
_BODY = b'{"ok": true}'
_NOT_RECORDED = "io.novafabric.response_not_recorded"
_RESPONSE = "io.novafabric.wire.response"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        if self.headers.get("transfer-encoding") == "chunked":
            while size := int(self.rfile.readline().strip(), 16):
                self.rfile.read(size + 2)
            self.rfile.readline()
        else:
            self.rfile.read(int(self.headers.get("content-length") or 0))
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(_BODY)))
        self.end_headers()
        self.wfile.write(_BODY)


def _start() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def server() -> Iterator[str]:
    running = _start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()
    running.server_close()


def _capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hook_type: Any) -> Any:
    registry = tmp_path / "registry.yaml"
    registry.write_text("patterns:\n- match: 127.0.0.1\n  gen_ai_system: openai\n")
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    writer = CapsuleWriter(run_id=_RUN_ID, base_dir=tmp_path)
    writer.open()
    return hook_type(writer=writer, parent_span_id="aabbccddeeff0011")


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / _RUN_ID / "model-calls.jsonl"
    text = path.read_text() if path.exists() else ""
    return [json.loads(line) for line in text.splitlines() if line]


@pytest.mark.parametrize("client", ["urllib3", "requests"])
def test_a_body_read_from_a_temporary_response_still_works(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch, client: str
) -> None:
    """``...().read()`` keeps no reference to the response but the method's own."""
    import requests
    import urllib3

    hook = _capture(
        tmp_path, monkeypatch, Urllib3Hook if client == "urllib3" else RequestsHook)
    url = server + "/v1/chat/completions"
    pool = urllib3.PoolManager()

    def send() -> Any:
        if client == "urllib3":
            return pool.request("POST", url, body=b"{}", preload_content=False)
        return requests.post(url, data=b"{}", stream=True).raw

    hook.install()
    try:
        assert send().read() == _BODY
        assert b"".join(send().stream()) == _BODY
        send()  # dropped unread: recorded as such, not as a success
        gc.collect()
    finally:
        hook.uninstall()
    assert [r["status"] for r in _records(tmp_path)] == ["success", "success", "partial"]


@pytest.mark.parametrize("upload", ["multipart", "generator"])
def test_a_streamed_httpx_request_body_is_still_recorded(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch, upload: str
) -> None:
    import httpx

    hook = _capture(tmp_path, monkeypatch, HttpxHook)
    url = server + "/v1/files"
    hook.install()
    try:
        if upload == "multipart":
            reply = httpx.post(url, files={"file": ("a.txt", b"hello")})
        else:
            reply = httpx.post(url, content=iter([b'{"a":', b"1}"]))
        assert reply.content == _BODY
        assert httpx.post(url, json={"a": 1}).content == _BODY
    finally:
        hook.uninstall()
    streamed, buffered = _records(tmp_path)
    assert streamed["status"] == "success"
    assert "cannot be read without consuming" in streamed["extensions"][_NOT_RECORDED]
    assert _RESPONSE not in streamed["extensions"]
    assert _RESPONSE in buffered["extensions"]


def test_an_aiohttp_call_of_a_base_url_session_is_recorded(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    aiohttp = pytest.importorskip("aiohttp")
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    hook = _capture(tmp_path, monkeypatch, AiohttpHook)

    async def workload() -> None:
        async with aiohttp.ClientSession(base_url=server) as session:
            async with session.post(
                "/v1/chat/completions", json={}, params={"user": "someone"}
            ) as reply:
                assert await reply.read() == _BODY
        # A base_url that is no model host is still not recorded.
        other = server.replace("127.0.0.1", "localhost")
        async with aiohttp.ClientSession(base_url=other) as session:
            async with session.post("/v1/chat/completions", json={}) as reply:
                assert await reply.read() == _BODY

    hook.install()
    try:
        asyncio.run(workload())
    finally:
        hook.uninstall()
    # ``params`` stay out below the content opt-in.
    assert [r["endpoint"] for r in _records(tmp_path)] == [server + "/v1/chat/completions"]


def test_a_query_credential_is_not_recorded(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import requests

    hook = _capture(tmp_path, monkeypatch, RequestsHook)
    secret = "0123456789abcdef" + "0123456789abcdef"  # no scanner rule matches it
    url = f"{server}/v1/chat?api-version=2&api-key={secret}&sig={secret}"
    hook.install()
    try:
        assert requests.post(url, data=b"{}").content == _BODY
    finally:
        hook.uninstall()
    (record,) = _records(tmp_path)
    assert secret not in redact_record_line(json.dumps(record))
    assert record["endpoint"] == (
        f"{server}/v1/chat?api-version=2"
        "&api-key=[REDACTED:url-credential]&sig=[REDACTED:url-credential]"
    )


def test_a_url_keeps_what_is_no_credential_and_what_the_scan_names() -> None:
    google = "AIza" + "B" * 35
    for url in (
        "https://h.example/v1?max_tokens=5&monkey=banana&flag#key=x",
        f"https://h.example/v1?key={google}",  # left for the scan's google-api-key
        "https://h.example/v1?key=",
        "https://h.example/v1",
    ):
        assert _url_for_record(url) == url
    masked = _url_for_record("https://u:pw@h.example/v1?API%5FKEY=abc#frag")
    assert masked == "https://h.example/v1?API%5FKEY=[REDACTED:url-credential]#frag"
