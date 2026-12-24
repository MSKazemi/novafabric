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
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

RUN_ID = "01HXTEST000000000000000000"
CALL = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": "echo", "arguments": {}},
}).encode()
RESPONSE = b'data: {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}\n\n'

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
        self.server.asked.set()
        self.server.release.wait(timeout=30)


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
