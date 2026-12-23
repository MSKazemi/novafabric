"""Both HTTP proxies check ``Content-Length`` before they read a request body."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


@pytest.fixture(params=[ApiProxy, MCPHttpProxy], ids=["api", "mcp"])
def port(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[int]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy: Any = request.param(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://127.0.0.1:9",
        writer=writer, parent_span_id="0" * 16,
    )
    thread = threading.Thread(target=proxy.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while proxy._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    yield proxy._server.server_address[1]
    proxy._server.shutdown()
    thread.join(timeout=10)


def _status(port: int, content_length: str) -> int:
    """Status answered to a request head that declares a body and sends none."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(
            f"POST /v1/x HTTP/1.1\r\nHost: localhost\r\nContent-Length: {content_length}\r\n\r\n"
            .encode()
        )
        status_line = conn.makefile("rb").readline()
    return int(status_line.split()[1])


@pytest.mark.parametrize(
    "value", ["abc", "-1", "1.5", "9" * 5000], ids=["text", "negative", "fraction", "5000-digits"]
)
def test_an_unusable_length_is_a_bad_request(port: int, value: str) -> None:
    assert _status(port, value) == 400


@pytest.mark.parametrize("value", [str(32 * 1024 * 1024 + 1), "999999999999"])
def test_an_oversized_body_is_refused_before_it_is_read(port: int, value: str) -> None:
    assert _status(port, value) == 413
