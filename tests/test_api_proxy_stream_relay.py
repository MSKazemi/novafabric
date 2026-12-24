"""The API proxy relays a streamed (SSE) answer as it arrives.

It used to buffer the whole upstream body before the client saw a byte, so a
streaming client got no early tokens. These tests run the real listener
(``ApiProxy.run``) between a real upstream server and a real client.

The upstream sends the first event, then waits for the test to say the client
has read it before sending the rest. A buffering proxy never lets the client
read it, so the wait times out and the test fails; nothing depends on timing.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01TESTAPIPROXYSTREAM00000000"
STREAM_REQUEST = b'{"model":"gpt-4o","messages":[],"stream":true}'
PLAIN_REQUEST = b'{"model":"gpt-4o","messages":[]}'


def _event(delta: str, finish: str | None = None) -> bytes:
    choice: dict[str, Any] = {"index": 0, "delta": {"content": delta}}
    if finish:
        choice["finish_reason"] = finish
    payload = {"id": "chatcmpl-s", "model": "gpt-4o-2024-08-06", "choices": [choice]}
    return b"data: " + json.dumps(payload).encode() + b"\n\n"


EVENTS = [_event("Hel"), _event("lo"), _event("!", "stop"), b"data: [DONE]\n\n"]
STREAM_BODY = b"".join(EVENTS)


@dataclass
class Upstream:
    """What the fake upstream does and what it saw."""

    mode: str = "sse"  # sse | json400 | plain | sse-broken | sse-endless
    client_has_first: threading.Event = field(default_factory=threading.Event)
    released_by_client: bool | None = None
    sent_events: int = 0
    finished: threading.Event = field(default_factory=threading.Event)
    base: str = ""


def _upstream_handler(state: Upstream) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
            return

        def do_POST(self) -> None:  # noqa: N802 - stdlib API
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                self._answer()
            except OSError:
                pass  # the proxy closed the connection
            finally:
                self.close_connection = True
                state.finished.set()

        def _chunk(self, data: bytes) -> None:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()

        def _answer(self) -> None:
            if state.mode in ("json400", "plain"):
                body = (
                    b'{"error":{"message":"bad"}}' if state.mode == "json400"
                    else b'{"id":"chatcmpl-p","model":"gpt-4o","choices":[]}'
                )
                self.send_response(400 if state.mode == "json400" else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if state.mode == "slow-headers":
                state.released_by_client = state.client_has_first.wait(timeout=5)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("x-request-id", "req-stream-1")
            self.end_headers()
            state.sent_events = 1  # before the write: the client may read it at once
            self._chunk(EVENTS[0])
            if state.mode != "slow-headers":
                state.released_by_client = state.client_has_first.wait(timeout=5)
            if state.mode == "sse-broken":
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)  # no terminating chunk
                return
            if state.mode in ("sse-endless", "slow-headers"):
                for _ in range(2000):
                    self._chunk(_event("x"))
                    state.sent_events += 1
                    time.sleep(0.002)
                return
            for event in EVENTS[1:]:
                self._chunk(event)
                state.sent_events += 1
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    return Handler


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    state = Upstream()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _upstream_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _start_proxy(tmp_path: Path, upstream_url: str) -> tuple[ApiProxy, int]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url=upstream_url,
        writer=writer, parent_span_id="0" * 16, upstream_timeout_s=10.0,
    )
    threading.Thread(target=proxy.run, daemon=True).start()
    deadline = time.monotonic() + 5
    while proxy._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert proxy._server is not None, "proxy did not start"
    return proxy, int(proxy._server.server_address[1])


@pytest.fixture
def proxy_for(tmp_path: Path) -> Iterator[Any]:
    started: list[ApiProxy] = []

    def start(upstream_url: str) -> int:
        proxy, port = _start_proxy(tmp_path, upstream_url)
        started.append(proxy)
        return port

    yield start
    for proxy in started:
        proxy._server.shutdown()


def _records(tmp_path: Path, timeout: float = 5.0) -> list[dict[str, Any]]:
    path = tmp_path / RUN_ID / "model-calls.jsonl"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            break
        time.sleep(0.02)
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _post(port: int, body: bytes, version: str = "HTTP/1.1") -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"content-type": "application/json"}
    if version == "HTTP/1.0":
        conn._http_vsn, conn._http_vsn_str = 10, "HTTP/1.0"  # type: ignore[attr-defined]
        headers["host"] = f"127.0.0.1:{port}"  # http.client adds it for 1.1 only
    conn.request("POST", "/v1/chat/completions", body, headers)
    return conn.getresponse()


def _read_first_event(response: http.client.HTTPResponse) -> bytes:
    got = b""
    while b"\n\n" not in got:
        piece = response.read1(65536)
        assert piece, "stream ended before the first event"
        got += piece
    return got


# ── The relay ────────────────────────────────────────────────────────────────


def test_the_client_reads_the_first_event_before_upstream_sends_the_rest(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    response = _post(proxy_for(upstream.base), STREAM_REQUEST)
    assert response.status == 200
    assert response.getheader("content-type") == "text/event-stream"
    assert response.getheader("content-length") is None
    assert response.getheader("transfer-encoding") == "chunked"
    assert response.getheader("x-request-id") == "req-stream-1"
    first = _read_first_event(response)
    assert upstream.sent_events == 1  # upstream is still holding the rest
    upstream.client_has_first.set()
    body = first + response.read()
    assert upstream.released_by_client is True
    assert body == STREAM_BODY

    (record,) = _records(tmp_path)
    assert record["status"] == "success"
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hello!"
    assert record["gen_ai.response.finish_reasons"] == ["stop"]
    assert record["extensions"]["io.novafabric.streaming"] == {"streamed": True, "chunk_count": 4}
    assert "io.novafabric.stream_complete" not in record["extensions"]


def test_the_relayed_record_equals_the_buffered_record_for_the_same_stream(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.client_has_first.set()
    _post(proxy_for(upstream.base), STREAM_REQUEST).read()
    (relayed,) = _records(tmp_path)

    buffered_dir = tmp_path / "buffered"
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=buffered_dir)
    writer.open()
    seam = ApiProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url=upstream.base,
        writer=writer, parent_span_id="0" * 16,
    )
    mock = MagicMock(status_code=200, content=STREAM_BODY,
                     headers={"content-type": "text/event-stream"})
    with patch("httpx.Client.post", return_value=mock):
        seam.serve_one_request_for_test(
            method="POST", path="/v1/chat/completions", headers={}, body=STREAM_REQUEST,
        )
    (buffered,) = _records(buffered_dir)
    varying = {"model_call_id", "started_at", "finished_at", "duration_ms"}
    assert {k: v for k, v in relayed.items() if k not in varying} == {
        k: v for k, v in buffered.items() if k not in varying
    }


def test_an_http_1_0_client_gets_the_stream_delimited_by_the_close(
    upstream: Upstream, proxy_for: Any,
) -> None:
    response = _post(proxy_for(upstream.base), STREAM_REQUEST, version="HTTP/1.0")
    assert response.getheader("transfer-encoding") is None
    first = _read_first_event(response)
    upstream.client_has_first.set()
    assert first + response.read() == STREAM_BODY
    assert upstream.released_by_client is True


# ── What stays buffered ──────────────────────────────────────────────────────


def test_a_request_that_does_not_ask_for_a_stream_is_buffered_as_before(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "plain"
    response = _post(proxy_for(upstream.base), PLAIN_REQUEST)
    body = response.read()
    assert response.status == 200
    assert response.getheader("content-length") == str(len(body))
    assert json.loads(body)["id"] == "chatcmpl-p"
    assert _records(tmp_path)[0]["gen_ai.response.id"] == "chatcmpl-p"


def test_a_stream_request_answered_with_a_json_error_is_relayed_whole(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "json400"
    response = _post(proxy_for(upstream.base), STREAM_REQUEST)
    body = response.read()
    assert response.status == 400
    assert response.getheader("content-length") == str(len(body))
    assert body == b'{"error":{"message":"bad"}}'
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert "io.novafabric.streaming" not in record["extensions"]


def test_an_unreachable_upstream_gives_a_502_and_an_error_record(
    proxy_for: Any, tmp_path: Path,
) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()
    response = _post(proxy_for(f"http://127.0.0.1:{closed_port}"), STREAM_REQUEST)
    body = json.loads(response.read())
    assert response.status == 502
    assert "upstream unreachable" in body["error"]["message"]
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "UpstreamError"


# ── Streams that do not run to their end ─────────────────────────────────────


def test_an_upstream_that_breaks_mid_stream_breaks_the_client_stream_too(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-broken"
    response = _post(proxy_for(upstream.base), STREAM_REQUEST)
    first = _read_first_event(response)
    upstream.client_has_first.set()
    # The proxy never sends the terminating chunk, so the client can tell the
    # stream was cut short rather than finished.
    with pytest.raises(http.client.IncompleteRead):
        response.read()
    assert first == EVENTS[0]

    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "UpstreamError"
    assert record["extensions"]["io.novafabric.stream_complete"] is False
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] == 1
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hel"


def test_a_client_that_hangs_up_mid_stream_stops_the_upstream_read(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-endless"
    response = _post(proxy_for(upstream.base), STREAM_REQUEST)
    _read_first_event(response)
    response.close()
    upstream.client_has_first.set()
    assert upstream.finished.wait(timeout=10)
    assert upstream.sent_events < 2000  # the proxy closed the upstream stream

    (record,) = _records(tmp_path)
    assert record["extensions"]["io.novafabric.stream_complete"] is False
    assert record["status"] == "success"  # the upstream did not fail
    assert "error" not in record
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] >= 1


# ── Units ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("path", "body", "expected"), [
    ("/v1/chat/completions", b'{"stream": true}', True),
    ("/v1/messages", b'{"model": "m", "stream": true, "messages": []}', True),
    ("/v1/chat/completions", b'{"stream": false}', False),
    ("/v1/chat/completions", b'{"stream": "true"}', False),
    ("/v1/chat/completions", b'{"model": "m"}', False),
    ("/v1/chat/completions", b"[true]", False),
    ("/v1/chat/completions", b"not json", False),
    ("/v1/chat/completions", b"\xff\xfe", False),
    ("/v1/chat/completions", b"", False),
    ("/v1beta/models/g:streamGenerateContent?alt=sse", b'{"contents": []}', True),
    ("/v1beta/models/g:streamGenerateContent?key=k&alt=sse", b"", True),
    ("/v1beta/models/g:generateContent?alt=json", b'{"contents": []}', False),
    ("/v1/x?salt=sse", b"{}", False),
])
def test_which_requests_ask_for_a_stream(path: str, body: bytes, expected: bool) -> None:
    from novafabric.proxy.api_proxy import _asks_for_stream

    assert _asks_for_stream(path, body) is expected


class _FakeHandler:
    def __init__(self, request_version: str = "HTTP/1.1") -> None:
        import io

        self.request_version = request_version
        self.protocol_version = "HTTP/1.0"
        self.wfile = io.BytesIO()
        self.sent: list[tuple[str, str]] = []
        self.status: int | None = None

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.sent.append((name, value))

    def end_headers(self) -> None:
        return


def test_the_sink_never_writes_an_empty_chunk_that_would_end_the_body() -> None:
    from novafabric.proxy.api_proxy import _HandlerSink

    handler = _FakeHandler()
    sink = _HandlerSink(handler)
    sink.start(200, "text/event-stream", [], None)
    sink.write(b"ab")
    sink.write(b"")
    sink.write(b"c")
    sink.end()
    assert handler.protocol_version == "HTTP/1.1"
    assert ("Transfer-Encoding", "chunked") in handler.sent
    assert handler.wfile.getvalue() == b"2\r\nab\r\n1\r\nc\r\n0\r\n\r\n"


def test_the_sink_writes_a_known_length_body_as_is() -> None:
    from novafabric.proxy.api_proxy import _HandlerSink

    handler = _FakeHandler()
    sink = _HandlerSink(handler)
    sink.start(400, "application/json", [("x-request-id", "r")], 2)
    sink.write(b"{}")
    assert handler.protocol_version == "HTTP/1.0"
    assert ("Content-Length", "2") in handler.sent
    assert ("x-request-id", "r") in handler.sent
    assert not any(name == "Transfer-Encoding" for name, _ in handler.sent)
    assert handler.wfile.getvalue() == b"{}"


# ── Review follow-ups: the record is never lost, the client never hurt ───────


def test_a_client_reset_before_the_headers_still_leaves_one_record(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    import struct

    upstream.mode = "slow-headers"
    port = proxy_for(upstream.base)
    client = socket.create_connection(("127.0.0.1", port), timeout=5)
    client.sendall(
        b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
        b"Content-Length: %d\r\n\r\n%s" % (len(STREAM_REQUEST), STREAM_REQUEST)
    )
    time.sleep(0.2)  # let the proxy forward the request upstream
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    client.close()  # RST: the proxy's next write fails
    upstream.client_has_first.set()
    assert upstream.finished.wait(timeout=10)
    assert upstream.sent_events < 2000

    (record,) = _records(tmp_path)
    assert record["extensions"]["io.novafabric.stream_complete"] is False
    assert record["status"] == "success"


class _Sink:
    def __init__(self) -> None:
        self.started: tuple[int, str | None, int | None] | None = None
        self.body = b""
        self.ended = False

    def start(self, status: int, content_type: str | None,
              headers: list[tuple[str, str]], length: int | None) -> None:
        self.started = (status, content_type, length)

    def write(self, data: bytes) -> None:
        self.body += data

    def end(self) -> None:
        self.ended = True


class _FakeStream:
    """``httpx.stream(...)``: an SSE answer whose body yields *pieces*, then raises *exc*."""

    def __init__(self, pieces: list[bytes], exc: BaseException | None) -> None:
        self.status_code = 200
        self.headers = {"content-type": "text/event-stream"}
        self._pieces, self._exc = pieces, exc

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def iter_bytes(self) -> Iterator[bytes]:
        yield from self._pieces
        if self._exc is not None:
            raise self._exc


def _seam(tmp_path: Path) -> ApiProxy:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url="http://up.example",
                    writer=writer, parent_span_id="0" * 16)


def test_a_non_httpx_error_mid_stream_is_recorded_and_cuts_the_stream(tmp_path: Path) -> None:
    sink = _Sink()
    with patch("httpx.Client.stream", return_value=_FakeStream([EVENTS[0]], RuntimeError("boom"))):
        _seam(tmp_path)._relay_stream("/v1/chat/completions", {}, STREAM_REQUEST, sink)
    assert sink.body == EVENTS[0] and sink.ended is False
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["message"] == "boom"
    assert record["extensions"]["io.novafabric.stream_complete"] is False


def test_a_non_httpx_error_before_the_answer_gives_a_502_and_one_record(tmp_path: Path) -> None:
    sink = _Sink()
    with patch("httpx.Client.stream", side_effect=UnicodeEncodeError("ascii", "é", 0, 1, "no")):
        _seam(tmp_path)._relay_stream("/v1/chat/completions", {}, STREAM_REQUEST, sink)
    assert sink.started is not None and sink.started[0] == 502
    assert json.loads(sink.body)["error"]["message"].startswith("upstream request failed: ")
    (record,) = _records(tmp_path)
    assert record["status"] == "error"


def test_a_failure_with_an_empty_message_is_still_an_error_record(tmp_path: Path) -> None:
    import httpx

    with patch("httpx.Client.stream", return_value=_FakeStream([EVENTS[0]], httpx.ReadError(""))):
        _seam(tmp_path)._relay_stream("/v1/chat/completions", {}, STREAM_REQUEST, _Sink())
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["message"] == "ReadError"


def test_a_failure_to_record_never_cuts_a_finished_stream(tmp_path: Path) -> None:
    sink = _Sink()
    proxy = _seam(tmp_path)
    with patch("httpx.Client.stream", return_value=_FakeStream(EVENTS, None)), \
            patch.object(proxy, "_record_call", side_effect=ValueError("bad record")):
        proxy._relay_stream("/v1/chat/completions", {}, STREAM_REQUEST, sink)
    assert sink.body == STREAM_BODY and sink.ended is True


def test_the_record_holds_only_what_reached_the_client(tmp_path: Path) -> None:
    class _Gone(_Sink):
        def write(self, data: bytes) -> None:
            if self.body:
                raise BrokenPipeError
            self.body += data

    with patch("httpx.Client.stream", return_value=_FakeStream(EVENTS, None)):
        _seam(tmp_path)._relay_stream("/v1/chat/completions", {}, STREAM_REQUEST, _Gone())
    (record,) = _records(tmp_path)
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] == 1
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hel"


def test_the_sink_bounds_a_write_to_a_client_that_stopped_reading() -> None:
    from novafabric.proxy.api_proxy import _HandlerSink

    handler = _FakeHandler()
    handler.connection = MagicMock()  # type: ignore[attr-defined]
    _HandlerSink(handler, write_timeout_s=7.5)
    handler.connection.settimeout.assert_called_once_with(7.5)  # type: ignore[attr-defined]
