"""The HTTP MCP proxy relays an SSE answer as it arrives.

It used to buffer each upstream answer whole, so a client saw no progress
notification, and no response, until the server closed the stream. These tests
run the real listener (``MCPHttpProxy.run``) between a real upstream server and a
real client.

The upstream sends a progress notification, then waits for the test to say the
client has read it before it sends the response. A buffering proxy never lets the
client read it, so the wait times out and the test fails; nothing depends on
timing.
"""
from __future__ import annotations

import http.client
import json
import socket
import struct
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
from novafabric.proxy.mcp_proxy import MCPHttpProxy

RUN_ID = "01TESTMCPSTREAMRELAY00000000"
CALL = json.dumps({
    "jsonrpc": "2.0", "id": "c1", "method": "tools/call",
    "params": {"name": "echo", "arguments": {"text": "hi"}},
}).encode()


def _sse(msg: dict[str, Any]) -> bytes:
    return b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n"


PROGRESS = _sse({"jsonrpc": "2.0", "method": "notifications/progress",
                 "params": {"progressToken": "p", "progress": 1}})
RESPONSE = _sse({"jsonrpc": "2.0", "id": "c1",
                 "result": {"content": [{"type": "text", "text": "hi"}]}})
LATE_NOTE = _sse({"jsonrpc": "2.0", "method": "notifications/message",
                  "params": {"level": "info", "data": "after"}})
STREAM_BODY = PROGRESS + RESPONSE


@dataclass
class Upstream:
    """What the fake upstream MCP server does and what it saw."""

    # sse | json | sse-cut-before-response | sse-cut-after-response | sse-endless | slow-headers
    mode: str = "sse"
    gate: threading.Event = field(default_factory=threading.Event)
    released_by_client: bool | None = None
    sent_events: int = 0
    finished: threading.Event = field(default_factory=threading.Event)
    got_request: threading.Event = field(default_factory=threading.Event)
    base: str = ""


def _upstream_handler(state: Upstream) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
            return

        def do_POST(self) -> None:  # noqa: N802 - stdlib API
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            state.got_request.set()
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
            if state.mode in ("json401", "html500"):
                body = (b'{"error":"invalid_token"}' if state.mode == "json401"
                        else b"<html>oops</html>")
                self.send_response(401 if state.mode == "json401" else 500)
                self.send_header("Content-Type", "application/json" if state.mode == "json401"
                                 else "text/html")
                if state.mode == "json401":
                    self.send_header("WWW-Authenticate", 'Bearer resource_metadata="x"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if state.mode == "json":
                body = json.dumps({"jsonrpc": "2.0", "id": "c1",
                                   "result": {"content": []}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if state.mode == "slow-headers":
                state.released_by_client = state.gate.wait(timeout=5)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Mcp-Session-Id", "sess-1")
            self.end_headers()
            state.sent_events = 1  # before the write: the client may read it at once
            self._chunk(PROGRESS)
            if state.mode != "slow-headers":
                state.released_by_client = state.gate.wait(timeout=5)
            if state.mode == "sse-no-response":
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                return
            if state.mode == "sse-cut-before-response":
                self.connection.shutdown(socket.SHUT_RDWR)  # no terminating chunk
                return
            if state.mode in ("sse-endless", "slow-headers"):
                for _ in range(2000):
                    self._chunk(PROGRESS)
                    state.sent_events += 1
                    time.sleep(0.002)
                return
            self._chunk(RESPONSE)
            state.sent_events += 1
            if state.mode == "sse-cut-after-response":
                self._chunk(LATE_NOTE)
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    return Handler


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    state = Upstream()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _upstream_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.base = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def proxy_for(tmp_path: Path) -> Iterator[Any]:
    started: list[MCPHttpProxy] = []

    def start(upstream_url: str) -> int:
        writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
        writer.open()
        proxy = MCPHttpProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=upstream_url,
            writer=writer, parent_span_id="0" * 16, upstream_timeout_s=10.0,
        )
        threading.Thread(target=proxy.run, daemon=True).start()
        deadline = time.monotonic() + 5
        while proxy._server is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert proxy._server is not None, "proxy did not start"
        started.append(proxy)
        return int(proxy._server.server_address[1])

    yield start
    for proxy in started:
        proxy._server.shutdown()


def _records(tmp_path: Path, timeout: float = 5.0) -> list[dict[str, Any]]:
    path = tmp_path / RUN_ID / "tool-calls.jsonl"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            break
        time.sleep(0.02)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _post(port: int, body: bytes = CALL) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", "/mcp", body, {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    })
    return conn.getresponse()


def _read_first_event(response: http.client.HTTPResponse) -> bytes:
    got = b""
    while b"\n\n" not in got:
        piece = response.read1(65536)
        assert piece, "stream ended before the first event"
        got += piece
    return got


# ── The relay ────────────────────────────────────────────────────────────────


def test_the_client_reads_the_progress_event_before_the_response_is_sent(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    response = _post(proxy_for(upstream.base))
    assert response.status == 200
    assert response.getheader("content-type") == "text/event-stream"
    assert response.getheader("content-length") is None
    assert response.getheader("transfer-encoding") == "chunked"
    assert response.getheader("mcp-session-id") == "sess-1"
    first = _read_first_event(response)
    assert upstream.sent_events == 1  # the response is still held upstream
    upstream.gate.set()
    body = first + response.read()
    assert upstream.released_by_client is True
    assert body == STREAM_BODY

    (record,) = _records(tmp_path)
    assert record["status"] == "success"
    assert record["result"] == {"content": [{"type": "text", "text": "hi"}]}
    assert record["extensions"]["io.novafabric.streaming"] == {"streamed": True, "chunk_count": 2}


def test_the_relayed_record_equals_the_buffered_record_for_the_same_stream(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.gate.set()
    _post(proxy_for(upstream.base)).read()
    (relayed,) = _records(tmp_path)

    buffered_dir = tmp_path / "buffered"
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=buffered_dir)
    writer.open()
    seam = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=upstream.base,
                        writer=writer, parent_span_id="0" * 16)
    mock = MagicMock(status_code=200, content=STREAM_BODY,
                     headers={"content-type": "text/event-stream"})
    with patch("httpx.post", return_value=mock):
        seam.serve_one_request_for_test(CALL)
    (buffered,) = _records(buffered_dir)
    varying = {"tool_call_id", "started_at", "finished_at", "duration_ms"}
    assert {k: v for k, v in relayed.items() if k not in varying} == {
        k: v for k, v in buffered.items() if k not in varying
    }


def test_a_json_answer_is_sent_whole_as_before(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "json"
    response = _post(proxy_for(upstream.base))
    body = response.read()
    assert response.getheader("content-length") == str(len(body))
    assert json.loads(body)["id"] == "c1"
    (record,) = _records(tmp_path)
    assert record["status"] == "success"
    assert "io.novafabric.streaming" not in record["extensions"]


def test_an_initialize_answer_still_sets_the_server_identity(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    init = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}).encode()
    init_reply = json.dumps({"jsonrpc": "2.0", "id": 0, "result": {
        "protocolVersion": "2025-06-18", "serverInfo": {"name": "srv", "version": "9"},
    }}).encode()
    upstream.mode = "json"
    port = proxy_for(upstream.base)
    reply = MagicMock()
    with patch("httpx.Client.stream") as stream:
        stream.return_value.__enter__.return_value = reply
        reply.status_code = 200
        reply.headers = {"content-type": "application/json"}
        reply.iter_bytes.return_value = [init_reply]
        assert _post(port, init).read() == init_reply
    upstream.mode = "json"
    _post(port).read()
    (record,) = _records(tmp_path)
    assert record["tool_provider"] == "mcp://srv"
    assert record["mcp"]["server_version"] == "9"


def test_an_unreachable_upstream_gives_a_502_and_an_error_record(
    proxy_for: Any, tmp_path: Path,
) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()
    response = _post(proxy_for(f"http://127.0.0.1:{closed_port}/mcp"))
    body = json.loads(response.read())
    assert response.status == 502
    assert body["error"]["code"] == -32000
    (record,) = _records(tmp_path)
    assert record["status"] == "error"


# ── Streams that do not run to their end ─────────────────────────────────────


def test_a_stream_cut_before_the_response_is_an_upstream_error(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-cut-before-response"
    response = _post(proxy_for(upstream.base))
    first = _read_first_event(response)
    upstream.gate.set()
    with pytest.raises(http.client.IncompleteRead):
        response.read()
    assert first == PROGRESS
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "UpstreamError"
    assert record["mcp"]["response_envelope"] == {}
    assert record["result"] is None


def test_a_stream_cut_after_the_response_keeps_the_response(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-cut-after-response"
    response = _post(proxy_for(upstream.base))
    _read_first_event(response)
    upstream.gate.set()
    with pytest.raises(http.client.IncompleteRead):
        response.read()
    (record,) = _records(tmp_path)
    assert record["status"] == "success"
    assert record["result"] == {"content": [{"type": "text", "text": "hi"}]}
    assert "error" not in record


def test_a_client_that_hangs_up_before_the_response_stops_the_upstream_read(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-endless"
    response = _post(proxy_for(upstream.base))
    _read_first_event(response)
    response.close()
    upstream.gate.set()
    assert upstream.finished.wait(timeout=10)
    assert upstream.sent_events < 2000  # the proxy closed the upstream stream
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ClientDisconnected"
    assert record["mcp"]["response_envelope"] == {}


def test_a_client_reset_before_the_headers_still_leaves_one_record(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "slow-headers"
    port = proxy_for(upstream.base)
    client = socket.create_connection(("127.0.0.1", port), timeout=5)
    client.sendall(
        b"POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
        b"Accept: application/json, text/event-stream\r\n"
        b"Content-Length: %d\r\n\r\n%s" % (len(CALL), CALL)
    )
    assert upstream.got_request.wait(timeout=5)  # the proxy has forwarded it
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    client.close()  # RST: the proxy's next write fails
    upstream.gate.set()
    assert upstream.finished.wait(timeout=10)
    assert upstream.sent_events < 2000
    (record,) = _records(tmp_path)
    assert record["error"]["type"] == "ClientDisconnected"


# ── Units ────────────────────────────────────────────────────────────────────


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


def _seam(tmp_path: Path) -> MCPHttpProxy:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return MCPHttpProxy(listen_host="127.0.0.1", listen_port=0, upstream_url="http://up/mcp",
                        writer=writer, parent_span_id="0" * 16)


def test_a_non_httpx_error_mid_stream_is_recorded_and_cuts_the_stream(tmp_path: Path) -> None:
    sink = _Sink()
    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS], RuntimeError("boom"))):
        _seam(tmp_path)._relay(CALL, {}, sink)
    assert sink.body == PROGRESS and sink.ended is False
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"] == {"type": "UpstreamError", "message": "boom", "traceback_ref": None}


def test_a_failure_with_an_empty_message_names_its_type(tmp_path: Path) -> None:
    import httpx

    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS], httpx.ReadError(""))):
        _seam(tmp_path)._relay(CALL, {}, _Sink())
    (record,) = _records(tmp_path)
    assert record["error"]["message"] == "ReadError"


def test_a_failure_to_record_never_cuts_a_finished_stream(tmp_path: Path) -> None:
    sink = _Sink()
    proxy = _seam(tmp_path)
    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS, RESPONSE], None)), \
            patch.object(proxy, "_record_tools_call", side_effect=ValueError("bad record")):
        proxy._relay(CALL, {}, sink)
    assert sink.body == STREAM_BODY and sink.ended is True


def test_a_request_that_is_not_a_tools_call_is_relayed_and_not_recorded(tmp_path: Path) -> None:
    sink = _Sink()
    ping = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}).encode()
    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS], None)):
        _seam(tmp_path)._relay(ping, {}, sink)
    assert sink.body == PROGRESS and sink.ended is True
    assert _records(tmp_path, timeout=0.2) == []


def test_the_upstream_request_carries_the_proxy_headers(tmp_path: Path) -> None:
    with patch("httpx.Client.stream", return_value=_FakeStream([RESPONSE], None)) as stream:
        _seam(tmp_path)._relay(CALL, {"Mcp-Session-Id": "s", "Accept": "x", "Connection": "y"},
                               _Sink())
    sent = stream.call_args.kwargs["headers"]
    assert sent["Mcp-Session-Id"] == "s"
    assert sent["Accept"] == "application/json, text/event-stream"
    assert sent["Content-Type"] == "application/json"
    assert "Connection" not in sent


def test_a_response_that_never_reached_the_client_is_not_recorded_as_delivered(
    tmp_path: Path,
) -> None:
    class _GoneAfterFirst(_Sink):
        def write(self, data: bytes) -> None:
            if self.body:
                raise BrokenPipeError
            self.body += data

    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS, RESPONSE], None)):
        _seam(tmp_path)._relay(CALL, {}, _GoneAfterFirst())
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ClientDisconnected"
    assert record["extensions"]["io.novafabric.streaming"]["chunk_count"] == 1


def test_the_listener_gives_each_relay_a_write_timeout(
    upstream: Upstream, proxy_for: Any,
) -> None:
    from novafabric.proxy import _relay

    upstream.mode = "json"
    with patch("novafabric.proxy.mcp_proxy.HandlerSink", wraps=_relay.HandlerSink) as sink:
        _post(proxy_for(upstream.base)).read()
    assert sink.call_args.kwargs["write_timeout_s"] == 10.0


def test_only_post_is_proxied(upstream: Upstream, proxy_for: Any) -> None:
    """Documented limit (cli-reference, user guide): a GET for a server-initiated
    stream, or a DELETE ending a session, is not forwarded."""
    port = proxy_for(upstream.base)
    for method in ("GET", "DELETE"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(method, "/mcp")
        assert conn.getresponse().status == 501
        conn.close()



# ── Review follow-ups ────────────────────────────────────────────────────────


def test_a_stream_that_ends_cleanly_without_the_response_is_an_error(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "sse-no-response"
    upstream.gate.set()
    body = _post(proxy_for(upstream.base)).read()  # complete: the upstream ended it
    assert body == PROGRESS
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "NoResponse"
    assert record["mcp"]["response_envelope"] == {}


def test_a_401_with_a_string_error_is_relayed_and_recorded(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "json401"
    response = _post(proxy_for(upstream.base))
    assert response.read() == b'{"error":"invalid_token"}'
    assert response.status == 401
    assert response.getheader("www-authenticate") == 'Bearer resource_metadata="x"'
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["message"] == "invalid_token"


def test_an_http_error_without_a_json_rpc_body_is_an_error_record(
    upstream: Upstream, proxy_for: Any, tmp_path: Path,
) -> None:
    upstream.mode = "html500"
    response = _post(proxy_for(upstream.base))
    assert response.read() == b"<html>oops</html>" and response.status == 500
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"] == {"type": "HttpError", "traceback_ref": None,
                               "message": "HTTP 500 without a JSON-RPC response"}


def _msg(**fields: Any) -> bytes:
    return _sse({"jsonrpc": "2.0", **fields})


@pytest.mark.parametrize(("request_id", "events", "expected"), [
    # a server request numbered like the client's is not the response
    ("c1", [_msg(id="c1", method="elicitation/create", params={}), RESPONSE], "result"),
    (2, [_msg(id=2, method="sampling/createMessage", params={}),
         _msg(id=2, result={"content": [{"type": "text", "text": "hi"}]})], "result"),
    # a notification has no id, even against an empty request id
    ("", [_msg(method="notifications/progress", params={})], None),
    # ids compare as strings (lenient, as before): "1" answers 1, True does not
    (1, [_msg(id="1", result={})], "result"),
    (1, [_msg(id=True, result={})], None),
    # a response-shaped message needs an id
    ("", [_msg(result={})], None),
    # each part of the shape is required on its own
    ("c1", [_msg(id="c1")], None),
    ("c1", [_msg(id="c1", method="tools/call", result={})], None),
    (0, [_msg(id=0, error={"code": -1, "message": "no"})], "error"),
])
def test_only_the_json_rpc_response_to_the_request_is_taken(
    request_id: Any, events: list[bytes], expected: str | None,
) -> None:
    from novafabric.proxy.mcp_proxy import _aggregate_sse_for_response

    got = _aggregate_sse_for_response(b"".join(events), request_id)
    if expected is None:
        assert got == {}
    else:
        assert expected in got and "method" not in got and str(got["id"]) == str(request_id)


def test_an_upstream_that_goes_quiet_before_the_response_is_a_timeout(tmp_path: Path) -> None:
    import httpx

    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS], httpx.ReadTimeout("t"))):
        _seam(tmp_path)._relay(CALL, {}, _Sink())
    (record,) = _records(tmp_path)
    assert record["status"] == "timeout"
    assert record["error"]["type"] == "UpstreamTimeout"


def test_a_response_then_a_quiet_upstream_keeps_the_response(tmp_path: Path) -> None:
    import httpx

    sink = _Sink()
    with patch("httpx.Client.stream",
               return_value=_FakeStream([PROGRESS, RESPONSE], httpx.ReadTimeout("t"))):
        _seam(tmp_path)._relay(CALL, {}, sink)
    assert sink.ended is False  # the client sees the stream cut short
    (record,) = _records(tmp_path)
    assert record["status"] == "success" and "error" not in record


def test_an_initialize_answered_over_sse_sets_the_server_identity(tmp_path: Path) -> None:
    proxy = _seam(tmp_path)
    init = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}).encode()
    reply = _msg(id=0, result={"protocolVersion": "2025-06-18",
                               "serverInfo": {"name": "srv", "version": "9"}})
    with patch("httpx.Client.stream", return_value=_FakeStream([reply], None)):
        proxy._relay(init, {}, _Sink())
    with patch("httpx.Client.stream", return_value=_FakeStream([RESPONSE], None)):
        proxy._relay(CALL, {}, _Sink())
    (record,) = _records(tmp_path)
    assert record["tool_provider"] == "mcp://srv"
    assert record["extensions"]["io.novafabric.mcp_protocol_version"] == "2025-06-18"


def test_the_bytes_of_an_answer_the_proxy_does_not_read_are_not_kept(tmp_path: Path) -> None:
    proxy = _seam(tmp_path)
    ping = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}).encode()
    with patch("httpx.Client.stream", return_value=_FakeStream([PROGRESS, PROGRESS], None)), \
            patch.object(proxy, "_after_response") as after:
        proxy._relay(ping, {}, _Sink())
    assert after.call_args.args[2] == b""


def test_a_relay_failure_is_logged_without_the_url_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0,
                         upstream_url="http://user:pw@up.example:9/mcp?api_key=SECRET#frag",
                         writer=writer, parent_span_id="0" * 16)
    with patch("httpx.Client.stream", side_effect=RuntimeError("boom")), \
            caplog.at_level("WARNING", logger="novafabric.proxy.mcp_proxy"):
        proxy._relay(CALL, {}, _Sink())
    assert "http://up.example:9/mcp" in caplog.text
    for secret in ("SECRET", "pw", "user", "frag"):
        assert secret not in caplog.text


def test_a_4xx_without_a_json_rpc_body_is_an_http_error_record(tmp_path: Path) -> None:
    answer = _FakeStream([b"not ", b"found"], None)
    answer.status_code = 404
    answer.headers = {"content-type": "text/plain"}
    sink = _Sink()
    with patch("httpx.Client.stream", return_value=answer):
        _seam(tmp_path)._relay(CALL, {}, sink)
    assert sink.started == (404, "text/plain", 9) and sink.body == b"not found"
    (record,) = _records(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "HttpError"
