"""A model call made with ``urllib.request`` to a registry host is recorded.

The hook copies the reply as the workload reads it, so every way of reading an
``HTTPResponse`` must give one record with the whole reply, and mocked replay,
which does not intercept ``urllib``, must not claim to serve it. The text is
stored only for a run that opted in, so most tests run at ``forensic``.
"""
from __future__ import annotations

import gc
import gzip
import io
import json
import shutil
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._tool_codec import CONTENT_EXT
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.capture.hooks._wire_body import (
    RESPONSE_NOT_RECORDED_EXT,
    WIRE_RESPONSE_EXT,
)
from novafabric.replay._contract import model_queue_key, refused_surface

REPLY = json.dumps({
    "id": "chatcmpl-1", "object": "chat.completion", "model": "m",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"},
                 "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18},
}).encode() + b"\n"
BODY = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: bytes, *extra: tuple[str, str]) -> None:
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("connection", "close")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        self._send(200, REPLY)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        if self.path.startswith("/fail"):
            self._send(429, b'{"error": "slow down"}')
        elif self.path.startswith("/redirect"):
            self._send(303, b"moved", ("location", "/after?token=t"))
        elif self.path.startswith("/gzip"):
            self._send(200, gzip.compress(REPLY), ("content-encoding", "gzip"))
        elif self.path.startswith("/chunked"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.send_header("connection", "close")
            self.end_headers()
            for part in (b"data: one\n\n", b"data: two\n\n"):
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.close_connection = True
        else:
            self._send(200, REPLY)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def base() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def level() -> str | None:
    """The capture level of the run: ``forensic`` is the content opt-in."""
    return "forensic"


@pytest.fixture
def writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> CapsuleWriter:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    writer = CapsuleWriter(run_id="run1", base_dir=tmp_path)
    writer.open()
    return writer


@pytest.fixture
def recorder(writer: CapsuleWriter) -> Iterator[EventRecorder]:
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    set_current_recorder(recorder)
    try:
        yield recorder
    finally:
        set_current_recorder(None)


@pytest.fixture
def hooked(base: str, writer: CapsuleWriter, recorder: EventRecorder) -> Iterator[None]:
    registry = UrlRegistry(patterns=[UrlRegistryEntry(
        match=base.split("//")[1], gen_ai_system="openai", transport="http")])
    hook = UrllibHook(writer, "0" * 16, registry=registry)
    hook.install()
    try:
        yield
    finally:
        hook.uninstall()


def _post(url: str) -> Any:
    return urllib.request.urlopen(urllib.request.Request(url, BODY), timeout=10)


def _rows(writer: CapsuleWriter, name: str = "model-calls.jsonl") -> list[dict[str, Any]]:
    path = writer.capsule_dir / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _reply_text(record: dict[str, Any]) -> str:
    return "".join(record["extensions"][WIRE_RESPONSE_EXT]["chunks"])


def _read(response: Any) -> bytes:
    return response.read()


def _read_small(response: Any) -> bytes:
    return b"".join(iter(lambda: response.read(7), b""))


def _read1(response: Any) -> bytes:
    return b"".join(iter(lambda: response.read1(11), b""))


def _readinto(response: Any) -> bytes:
    buffer, got = bytearray(16), b""
    while count := response.readinto(buffer):
        got += bytes(buffer[:count])
    return got


def _readline(response: Any) -> bytes:
    return b"".join(iter(response.readline, b""))


def _iterate(response: Any) -> bytes:
    return b"".join(response)


def _copyfileobj(response: Any) -> bytes:
    out = io.BytesIO()
    shutil.copyfileobj(response, out)
    return out.getvalue()


def _text(response: Any) -> bytes:
    return io.TextIOWrapper(response, encoding="utf-8").read().encode()


READS: list[Callable[[Any], bytes]] = [
    _read, _read_small, _read1, _readinto, _readline, _iterate, _copyfileobj, _text,
]


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("path", ["/v1/chat/completions", "/chunked"])
def test_every_way_of_reading_the_reply_records_it_once(
    base: str, writer: CapsuleWriter, hooked: None, path: str,
    read: Callable[[Any], bytes],
) -> None:
    with _post(base + path) as response:
        got = read(response)
    [record] = _rows(writer)
    assert _reply_text(record).encode() == got
    assert record["extensions"][WIRE_RESPONSE_EXT]["complete"] is True
    assert record["status"] == "success"
    assert record["gen_ai.request.model"] == "m"


def test_the_record_has_usage_and_a_network_event_and_is_not_served(
    base: str, writer: CapsuleWriter, recorder: EventRecorder, hooked: None
) -> None:
    assert _post(base + "/v1/chat/completions").read() == REPLY
    [record] = _rows(writer)
    assert record["gen_ai.usage.input_tokens"] == 13
    assert model_queue_key(record) is None
    assert refused_surface(record) == "urllib.request"
    [event] = _rows(writer, "network_events.jsonl")
    assert (event["method"], event["status_code"], event["library"]) == ("POST", 200, "urllib")
    assert recorder.drop_counts == {}


def test_a_compressed_reply_is_recorded_as_text_and_returned_unchanged(
    base: str, writer: CapsuleWriter, hooked: None
) -> None:
    assert gzip.decompress(_post(base + "/gzip").read()) == REPLY
    assert _reply_text(_rows(writer)[0]).encode() == REPLY


def test_an_http_error_is_an_error_record(
    base: str, writer: CapsuleWriter, hooked: None
) -> None:
    with pytest.raises(urllib.error.HTTPError) as raised:
        _post(base + "/fail")
    assert raised.value.read() == b'{"error": "slow down"}'
    [record] = _rows(writer)
    assert record["status"] == "error"
    assert _reply_text(record) == '{"error": "slow down"}'


def test_a_followed_redirect_is_one_record_with_the_final_reply(
    base: str, writer: CapsuleWriter, hooked: None
) -> None:
    assert _post(base + "/redirect").read() == REPLY
    [record] = _rows(writer)
    assert record["status"] == "success"
    assert record["endpoint"] == base + "/redirect"
    events = _rows(writer, "network_events.jsonl")
    assert [(e["method"], e["status_code"]) for e in events] == [("POST", 303), ("GET", 200)]
    assert events[1]["url"] == base + "/after"


def test_a_reply_that_is_never_read_is_still_a_record(
    base: str, writer: CapsuleWriter, hooked: None
) -> None:
    _post(base + "/v1/chat/completions")
    gc.collect()
    [record] = _rows(writer)
    assert record["status"] == "partial"
    assert WIRE_RESPONSE_EXT not in record["extensions"]
    assert RESPONSE_NOT_RECORDED_EXT in record["extensions"]


def test_a_request_that_gets_no_reply_is_an_error_record(
    writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    address = f"127.0.0.1:{server.server_address[1]}"
    server.server_close()  # nothing listens there now
    registry = UrlRegistry(patterns=[UrlRegistryEntry(
        match=address, gen_ai_system="openai", transport="http")])
    hook = UrllibHook(writer, "0" * 16, registry=registry)
    hook.install()
    try:
        with pytest.raises(urllib.error.URLError):
            _post(f"http://{address}/v1/chat/completions")
    finally:
        hook.uninstall()
    [record] = _rows(writer)
    assert record["status"] == "error"


def test_recording_off_keeps_the_request_and_no_reply(
    base: str, writer: CapsuleWriter, hooked: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "novafabric.capture.hooks._urllib.recording_off_reason", lambda: "off")
    monkeypatch.setattr(
        "novafabric.capture.hooks._wire_body.recording_off_reason", lambda: "off")
    assert _post(base + "/v1/chat/completions").read() == REPLY
    [record] = _rows(writer)
    assert WIRE_RESPONSE_EXT not in record["extensions"]
    assert record["extensions"][RESPONSE_NOT_RECORDED_EXT] == "off"


@pytest.mark.parametrize("level", [None, "standard", "minimal", "air_gapped", "nonsense"])
def test_a_run_that_did_not_opt_in_stores_no_text(
    base: str, writer: CapsuleWriter, recorder: EventRecorder, hooked: None
) -> None:
    body = json.dumps({"model": "m", "messages": [
        {"role": "user", "content": "SECRET-PROMPT"}]}).encode()
    url = base + "/v1/chat/completions?note=SECRET-QUERY"
    assert urllib.request.urlopen(urllib.request.Request(url, body), timeout=10).read() == REPLY
    stored = b"".join(p.read_bytes() for p in writer.capsule_dir.rglob("*") if p.is_file())
    for text in (b"SECRET-PROMPT", b"SECRET-QUERY", b"hello"):
        assert text not in stored
    [record] = _rows(writer)
    assert record["gen_ai.request.model"] == "m"
    assert record["status"] == "success"
    assert record["gen_ai.usage.input_tokens"] == 13
    assert record["gen_ai.usage.output_tokens"] == 5
    assert record["gen_ai.request.messages"] == record["gen_ai.response.choices"] == []
    assert record["extensions"][CONTENT_EXT]["content_stored"] is False
    assert WIRE_RESPONSE_EXT not in record["extensions"]
    assert refused_surface(record) == "urllib.request"
    assert model_queue_key(record) is None


def test_an_opted_in_run_stores_the_text(
    base: str, writer: CapsuleWriter, hooked: None
) -> None:
    assert _post(base + "/v1/chat/completions").read() == REPLY
    [record] = _rows(writer)
    assert record["gen_ai.request.messages"] == [{"role": "user", "content": "hi"}]
    assert _reply_text(record).encode() == REPLY
    assert CONTENT_EXT not in record["extensions"]
