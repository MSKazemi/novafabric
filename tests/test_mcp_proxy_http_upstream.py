"""``nova mcp-proxy`` (HTTP): how the upstream is reached."""
from __future__ import annotations

import json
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


class _Upstream(ThreadingHTTPServer):
    daemon_threads = True
    silent_s = 0.0

    def __init__(self) -> None:
        self.paths: list[str] = []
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
    with patch("httpx.stream", side_effect=httpx.ConnectError("nope")) as stream:
        _proxy(tmp_path, "http://upstream.invalid/mcp")._relay(CALL, {}, _Sink())
    for mock in (post, stream):
        timeout = mock.call_args.kwargs["timeout"]
        assert (timeout.read, timeout.connect) == (3600.0, 5.0)


def test_a_silent_call_is_cut_only_at_the_limit(tmp_path: Path, upstream: _Upstream) -> None:
    upstream.silent_s = 0.5
    cut, waited = _Sink(), _Sink()
    _proxy(tmp_path, f"{upstream.root}/mcp", upstream_timeout_s=0.1)._relay(CALL, {}, cut)
    _proxy(tmp_path, f"{upstream.root}/mcp", upstream_timeout_s=10.0)._relay(CALL, {}, waited)
    assert (cut.status, waited.status) == (502, 200)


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
