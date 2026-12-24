"""A request the proxy cannot send is answered and recorded without quoting it.

The HTTP client refuses a header value it cannot put on the wire with an error that
holds the value. Neither proxy may pass that text to the client, the capsule or the log.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy

RUN_ID = "01HXTEST000000000000000000"
_PART = "do-not" + "-repeat"
#: A NUL byte, and a character the client cannot encode (read as latin-1 by the server).
_VALUES = [f"{_PART}\x00tail", f"{_PART}\xe9tail"]
_TOOL_CALL = json.dumps(
    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "echo"}}
).encode()


class _Upstream(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_args: Any) -> None:
        pass


class _Sink:
    def __init__(self) -> None:
        self.status = 0
        self.body = b""

    def start(self, status: int, *_args: Any) -> None:
        self.status = status

    def write(self, data: bytes) -> None:
        self.body += data

    def end(self) -> None:
        pass


@contextmanager
def _upstream() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


@pytest.mark.parametrize("value", _VALUES)
def test_mcp_proxy_never_quotes_a_header_it_cannot_send(
    tmp_path: Path, value: str, caplog: pytest.LogCaptureFixture,
) -> None:
    writer = _writer(tmp_path)
    sink = _Sink()
    with _upstream() as url, caplog.at_level(logging.WARNING):
        proxy = MCPHttpProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=url,
            writer=writer, parent_span_id="0" * 16,
        )
        proxy._relay(_TOOL_CALL, {"X-Token": value}, sink)
    recorded = (writer.capsule_dir / "tool-calls.jsonl").read_text()
    assert sink.status == 502
    assert b"check its headers" in sink.body
    assert "check its headers" in recorded
    assert _PART not in sink.body.decode() + recorded + caplog.text


@pytest.mark.parametrize("stream", [False, True])
def test_api_proxy_never_quotes_a_header_it_cannot_send(
    tmp_path: Path, stream: bool,
) -> None:
    writer = _writer(tmp_path)
    headers, body = {"X-Token": _VALUES[0]}, b'{"model":"m","messages":[]}'
    with _upstream() as url:
        proxy = ApiProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=url,
            writer=writer, parent_span_id="0" * 16,
        )
        if stream:
            sink = _Sink()
            proxy._relay_stream("/v1/chat/completions", headers, body, sink)
            status, answer = sink.status, sink.body
        else:
            status, answer, _ = proxy.serve_one_request_for_test(
                method="POST", path="/v1/chat/completions", headers=headers, body=body,
            )
    recorded = (writer.capsule_dir / "model-calls.jsonl").read_text()
    assert status == 502
    assert b"check its headers" in answer
    assert _PART not in answer.decode() + recorded
