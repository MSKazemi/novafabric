"""``nova mcp-proxy`` (HTTP) when it is stopped with a call in flight."""
from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy import mcp_proxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy

RUN_ID = "01HXTEST000000000000000000"
CALL = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": "echo", "arguments": {}},
}).encode()
RESPONSE = b'data: {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}\n\n'
JSON_RESPONSE = b'{"jsonrpc": "2.0", "id": 1, "result": {"content": []}}'

_PROXY = """
import pathlib, sys
from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.mcp_proxy import MCPHttpProxy
writer = CapsuleWriter(run_id=sys.argv[2], base_dir=pathlib.Path(sys.argv[1]))
writer.open()
sys.exit(MCPHttpProxy(
    listen_host="127.0.0.1", listen_port=int(sys.argv[3]), upstream_url=sys.argv[4],
    writer=writer, parent_span_id="0" * 16,
).run())
"""


class _Upstream(ThreadingHTTPServer):
    daemon_threads = True
    answer_first = False
    json_in_halves = False

    def __init__(self) -> None:
        self.asked = threading.Event()
        self.release = threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(BaseHTTPRequestHandler):
    server: _Upstream

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
        return

    def do_POST(self) -> None:  # noqa: N802 - stdlib API
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.server.answer_first:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(RESPONSE)  # and keep the stream open
            self.wfile.flush()
        if self.server.json_in_halves:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(JSON_RESPONSE)))
            self.end_headers()
            self.wfile.write(JSON_RESPONSE[:20])
            self.wfile.flush()
        self.server.asked.set()
        self.server.release.wait(timeout=30)
        if self.server.json_in_halves:
            self.wfile.write(JSON_RESPONSE[20:])


@pytest.fixture
def upstream() -> Iterator[_Upstream]:
    server = _Upstream()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("answer_first", [False, True])
def test_a_signal_records_the_call_in_flight(
    tmp_path: Path, upstream: _Upstream, signum: signal.Signals, answer_first: bool
) -> None:
    upstream.answer_first = answer_first
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    proxy = subprocess.Popen(
        [sys.executable, "-c", _PROXY, str(tmp_path), RUN_ID, str(port),
         f"http://127.0.0.1:{upstream.server_address[1]}/mcp"],
        env=env,
    )
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                client.connect()
                break
            except OSError:
                assert time.monotonic() < deadline, "the proxy never listened"
                time.sleep(0.05)
        client.request("POST", "/mcp", CALL, {"content-type": "application/json"})
        assert upstream.asked.wait(timeout=10)
        if answer_first:
            # The client has the response, so the proxy has read it.
            response = client.getresponse()
            got = b""
            while len(got) < len(RESPONSE):
                got += response.read1(65536)

        proxy.send_signal(signum)

        assert proxy.wait(timeout=8) == 128 + signum
        lines = (tmp_path / RUN_ID / "tool-calls.jsonl").read_text().splitlines()
        [record] = [json.loads(line) for line in lines]
        if answer_first:
            assert record["status"] == "success"
        else:
            assert record["error"]["type"] == "NoResponse"
    finally:
        client.close()
        proxy.kill()
        proxy.wait()


class _Client:
    """What one client receives; *on_start* and *on_write* run while it does."""

    def __init__(
        self, on_start: Callable[[], None] | None = None, on_write: Callable[[], None] | None = None
    ) -> None:
        self.on_start, self.on_write = on_start, on_write
        self.status = 0
        self.got = b""
        self.ended = False

    def start(self, status: int, *_: Any) -> None:
        self.status = status
        if self.on_start is not None:
            self.on_start()

    def write(self, data: bytes) -> None:
        self.got += data
        if self.on_write is not None:
            self.on_write()

    def end(self) -> None:
        self.ended = True


def _proxy(tmp_path: Path, upstream: _Upstream) -> MCPHttpProxy:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0,
        upstream_url=f"http://127.0.0.1:{upstream.server_address[1]}/mcp",
        writer=writer, parent_span_id="0" * 16,
    )


def _record(tmp_path: Path) -> dict[str, Any]:
    lines = (tmp_path / RUN_ID / "tool-calls.jsonl").read_text().splitlines()
    [record] = [json.loads(line) for line in lines]
    assert isinstance(record, dict)
    return record


def test_a_stop_while_the_client_gets_the_answer_records_the_answer(
    tmp_path: Path, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_proxy, "_STOP_DRAIN_SECONDS", 30.0)
    upstream.answer_first = True
    proxy = _proxy(tmp_path, upstream)
    stop = threading.Thread(target=proxy._record_in_flight)

    def stopped_now() -> None:
        # The client has the answer and the relay has not gone on. The stop either
        # records at once, which is the defect, or waits for the relay.
        stop.start()
        stop.join(timeout=0.5)
        upstream.release.set()

    client = _Client(on_write=stopped_now)
    proxy._relay(CALL, None, client)
    stop.join(timeout=30)
    assert client.got == RESPONSE
    assert _record(tmp_path)["status"] == "success"


def test_after_a_stop_the_client_gets_no_answer_the_record_lacks(
    tmp_path: Path, upstream: _Upstream
) -> None:
    upstream.answer_first = True
    proxy = _proxy(tmp_path, upstream)

    def stopped_now() -> None:
        proxy._record_in_flight()
        upstream.release.set()

    client = _Client(on_start=stopped_now)
    proxy._relay(CALL, None, client)
    assert (client.got, client.ended) == (b"", False)
    assert _record(tmp_path)["error"]["type"] == "NoResponse"


def test_a_json_answer_cut_by_a_stop_is_not_sent(tmp_path: Path, upstream: _Upstream) -> None:
    upstream.json_in_halves = True
    proxy = _proxy(tmp_path, upstream)
    client = _Client()
    relay = threading.Thread(target=proxy._relay, args=(CALL, None, client))
    relay.start()
    assert upstream.asked.wait(timeout=30)
    proxy._record_in_flight()
    upstream.release.set()
    relay.join(timeout=30)
    assert (client.status, client.got) == (503, b"")
    assert _record(tmp_path)["error"]["type"] == "NoResponse"


def test_a_client_that_takes_no_bytes_does_not_hold_up_a_stop(
    tmp_path: Path, upstream: _Upstream
) -> None:
    upstream.answer_first = True
    proxy = _proxy(tmp_path, upstream)
    writing, go_on = threading.Event(), threading.Event()

    def stuck() -> None:
        writing.set()
        go_on.wait(timeout=60)

    relay = threading.Thread(target=proxy._relay, args=(CALL, None, _Client(on_write=stuck)))
    relay.start()
    try:
        assert writing.wait(timeout=30)
        proxy._record_in_flight()
        assert not go_on.is_set() and relay.is_alive()
        assert _record(tmp_path)["error"]["type"] == "NoResponse"
    finally:
        go_on.set()
        upstream.release.set()
        relay.join(timeout=30)
    _record(tmp_path)  # still one
