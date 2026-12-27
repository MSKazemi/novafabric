"""``nova mcp-proxy`` (HTTP): how the upstream is reached."""
from __future__ import annotations

import json
import select
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.cli.main import app
from novafabric.proxy.mcp_proxy import MCPHttpProxy

CALL = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": "slow", "arguments": {}},
}).encode()
REPLY = b'{"jsonrpc": "2.0", "id": 1, "result": {"content": []}}'
NOTIFICATION = b'{"jsonrpc": "2.0", "method": "notifications/initialized"}'


class _Upstream(ThreadingHTTPServer):
    daemon_threads = True
    silent_s = 0.0
    #: Answer nothing (after the headers of a stream, if ``stream``) until the
    #: proxy closes the connection.
    hold = False
    stream = False

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.asked = threading.Event()
        self.closed = threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def root(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    server: _Upstream

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
        return

    def do_POST(self) -> None:  # noqa: N802 - stdlib API
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.paths.append(self.path)
        if self.server.hold:
            if self.server.stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.flush()
            self.server.asked.set()
            if select.select([self.connection], [], [], 20)[0]:
                self.server.closed.set()
            return
        time.sleep(self.server.silent_s)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(REPLY)))
            self.end_headers()
            self.wfile.write(REPLY)
        except OSError:
            pass  # the proxy gave up first


@pytest.fixture
def upstream() -> Iterator[_Upstream]:
    server = _Upstream()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _proxy(tmp_path: Path, url: str, **kwargs: Any) -> MCPHttpProxy:
    writer = CapsuleWriter(run_id="01HXTEST000000000000000000", base_dir=tmp_path)
    writer.open()
    return MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url=url,
        writer=writer, parent_span_id="0" * 16, **kwargs,
    )


class _Sink:
    status = 0

    def start(
        self, status: int, content_type: str | None,
        headers: list[tuple[str, str]], length: int | None,
    ) -> None:
        self.status = status

    def write(self, data: bytes) -> None:
        return

    def end(self) -> None:
        return


def test_the_read_limit_is_long_and_the_connect_limit_short(tmp_path: Path) -> None:
    with patch("httpx.post", side_effect=httpx.ConnectError("nope")) as post:
        _proxy(tmp_path, "http://upstream.invalid/mcp").serve_one_request_for_test(CALL)
    with patch("httpx.Client", side_effect=httpx.ConnectError("nope")) as client:
        _proxy(tmp_path, "http://upstream.invalid/mcp")._relay(CALL, {}, _Sink())
    for mock in (post, client):
        timeout = mock.call_args.kwargs["timeout"]
        assert (timeout.read, timeout.connect, timeout.write) == (3600.0, 5.0, 60.0)


def test_a_silent_call_is_cut_only_at_the_limit(tmp_path: Path, upstream: _Upstream) -> None:
    upstream.silent_s = 0.5
    cut, waited = _Sink(), _Sink()
    _proxy(tmp_path, f"{upstream.root}/mcp", upstream_timeout_s=0.1)._relay(CALL, {}, cut)
    _proxy(tmp_path, f"{upstream.root}/mcp", upstream_timeout_s=10.0)._relay(CALL, {}, waited)
    assert (cut.status, waited.status) == (502, 200)


@pytest.fixture
def listening(tmp_path: Path, upstream: _Upstream) -> Iterator[int]:
    """The port of a proxy in front of *upstream*."""
    proxy = _proxy(tmp_path, f"{upstream.root}/mcp")
    thread = threading.Thread(target=proxy.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while proxy._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert proxy._server is not None, "proxy did not start"
    try:
        yield int(proxy._server.server_address[1])
    finally:
        proxy._server.shutdown()
        thread.join(timeout=5)


def _ask(port: int, body: bytes = CALL) -> socket.socket:
    client = socket.create_connection(("127.0.0.1", port), timeout=10)
    client.sendall(
        b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
    )
    return client


def _read_to(client: socket.socket, expected: bytes) -> bytes:
    got = b""
    while expected not in got:
        piece = client.recv(65536)
        assert piece, got
        got += piece
    return got


def _record(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "01HXTEST000000000000000000" / "tool-calls.jsonl"
    deadline = time.monotonic() + 10
    while not (path.exists() and path.read_text().endswith("\n")):
        assert time.monotonic() < deadline, "no record"
        time.sleep(0.02)
    [line] = path.read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    return record


@pytest.mark.parametrize("stream", [False, True])
def test_a_client_that_hangs_up_ends_the_upstream_request(
    tmp_path: Path, upstream: _Upstream, listening: int, stream: bool,
) -> None:
    upstream.hold, upstream.stream = True, stream
    client = _ask(listening)
    assert upstream.asked.wait(timeout=10)
    client.close()
    assert upstream.closed.wait(timeout=10), "the upstream request stayed open"
    record = _record(tmp_path)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ClientDisconnected"


@pytest.mark.parametrize("pipelined", [b"", b"\r\n"])
def test_a_waiting_client_is_not_cut(
    tmp_path: Path, upstream: _Upstream, listening: int, pipelined: bytes,
) -> None:
    upstream.silent_s = 2.0  # past the grace after sending: the watch is looking
    with _ask(listening) as client:
        client.sendall(pipelined)
        assert _read_to(client, REPLY).startswith(b"HTTP/1.0 200")
    assert _record(tmp_path)["status"] == "success"


def test_bytes_after_the_request_do_not_hide_a_hang_up(
    tmp_path: Path, upstream: _Upstream, listening: int,
) -> None:
    upstream.hold = True
    client = _ask(listening)
    client.sendall(b"\r\n")
    assert upstream.asked.wait(timeout=10)
    client.close()
    assert upstream.closed.wait(timeout=10), "the upstream request stayed open"


@pytest.mark.parametrize("body", [NOTIFICATION, CALL], ids=["notification", "call"])
def test_a_client_that_closes_at_once_still_has_its_message_sent(
    upstream: _Upstream, listening: int, body: bytes,
) -> None:
    for _ in range(10):
        _ask(listening, body).close()
    deadline = time.monotonic() + 10
    while len(upstream.paths) < 10 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(upstream.paths) == 10


@pytest.mark.parametrize("body", [NOTIFICATION, CALL], ids=["notification", "call"])
def test_a_half_closed_client_has_its_message_sent_and_a_prompt_answer(
    upstream: _Upstream, listening: int, body: bytes,
) -> None:
    with _ask(listening, body) as client:
        client.shutdown(socket.SHUT_WR)
        assert _read_to(client, REPLY).startswith(b"HTTP/1.0 200")
    assert upstream.paths == ["/mcp"]


def test_a_message_that_expects_no_reply_keeps_the_short_read_limit(tmp_path: Path) -> None:
    with patch("httpx.Client", side_effect=httpx.ConnectError("nope")) as client:
        _proxy(tmp_path, "http://upstream.invalid/mcp")._relay(NOTIFICATION, {}, _Sink())
    assert client.call_args.kwargs["timeout"].read == 60.0


def test_the_watch_outlives_an_error(
    upstream: _Upstream, listening: int,
) -> None:
    upstream.hold = True
    real, failed = select.poll, []

    def _once() -> Any:
        # The test upstream uses select.select, so only the watch calls this.
        if not failed:
            failed.append(True)
            raise OSError(24, "Too many open files")
        return real()

    with patch("select.poll", _once):
        client = _ask(listening)
        assert upstream.asked.wait(timeout=10)
        client.close()
        assert upstream.closed.wait(timeout=10), "the watch ended with the error"
    assert failed


@pytest.mark.parametrize("path", ["/mcp", "/mcp/", "/mcp/?next=a/"])
def test_the_upstream_url_is_requested_as_given(
    tmp_path: Path, upstream: _Upstream, path: str,
) -> None:
    proxy = _proxy(tmp_path, f"{upstream.root}{path}")
    proxy.serve_one_request_for_test(CALL)
    proxy._relay(CALL, {}, _Sink())
    assert upstream.paths == [path, path]


@pytest.mark.parametrize(
    ("args", "expected"), [([], 3600.0), (["--upstream-timeout", "7200"], 7200.0)],
)
def test_the_cli_passes_the_limit_on(
    tmp_path: Path, args: list[str], expected: float,
) -> None:
    with patch("novafabric.cli.mcp_proxy.MCPHttpProxy") as proxy:
        proxy.return_value.run.return_value = 0
        result = CliRunner().invoke(app, [
            "mcp-proxy", "--capsule-dir", str(tmp_path / "01TESTCLI0HTTPPROXY000000000"),
            "--listen", "127.0.0.1:8765", "--upstream-url", "http://upstream/mcp", *args,
        ])
    assert result.exit_code == 0, result.output
    assert proxy.call_args.kwargs["upstream_timeout_s"] == expected


def test_the_cli_refuses_the_limit_in_stdio_mode(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, [
        "mcp-proxy", "--capsule-dir", str(tmp_path / "01TESTCLI0HTTPPROXY000000000"),
        "--upstream-timeout", "5", "--", "true",
    ])
    assert result.exit_code == 2
    assert_flag_in_help(result, "upstream-timeout", lower=True)
    assert list(tmp_path.iterdir()) == []
