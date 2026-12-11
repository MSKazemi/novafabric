"""`nova api-proxy` reaches its upstream with a short connect timeout and one reused client.

On a host whose IPv6 route drops packets, every call tried IPv6 first and waited the whole
upstream timeout (60 s) before it fell back to IPv4.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
BODY = b'{"id": "r", "choices": []}'


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive
    seen: list[tuple[int, str | None]] = []  # (client port, Cookie header)

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.seen.append((self.client_address[1], self.headers.get("Cookie")))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(BODY)))
        self.send_header("Set-Cookie", "session=secret; Path=/")
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def port(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    _Upstream.seen = []
    with ThreadingHTTPServer(("127.0.0.1", 0), _Upstream) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server.server_address[1]
        server.shutdown()


def proxy_to(tmp_path: Path, url: str, **kwargs: Any) -> ApiProxy:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=url,
                    writer=writer, parent_span_id="0" * 16, **kwargs)


def call(proxy: ApiProxy) -> int:
    status, _, _ = proxy.serve_one_request_for_test(
        method="POST", path="/v1/chat/completions", headers={}, body=b'{"model": "m"}')
    return status


def test_one_connection_serves_successive_calls_without_keeping_cookies(
    tmp_path: Path, port: int,
) -> None:
    proxy = proxy_to(tmp_path, f"http://127.0.0.1:{port}")

    assert [call(proxy), call(proxy)] == [200, 200]

    (first, second) = _Upstream.seen
    assert first[0] == second[0]  # same client port: the connection was reused
    assert second[1] is None  # the proxy adds nothing the client did not send


@pytest.mark.parametrize(("upstream_timeout", "connect_timeout"), [(60.0, 5.0), (2.0, 2.0)])
def test_an_unreachable_first_address_costs_only_the_connect_timeout(
    tmp_path: Path, port: int, monkeypatch: pytest.MonkeyPatch,
    upstream_timeout: float, connect_timeout: float,
) -> None:
    def addresses(*args: Any, **kwargs: Any) -> list[Any]:
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", port, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    waited: list[float | None] = []
    connect = socket.socket.connect

    def drop_ipv6(sock: socket.socket, address: Any) -> None:
        if sock.family == socket.AF_INET6:
            waited.append(sock.gettimeout())  # how long a dropped SYN would be waited on
            raise TimeoutError("timed out")
        connect(sock, address)

    proxy = proxy_to(tmp_path, f"http://upstream.test:{port}",
                     upstream_timeout_s=upstream_timeout)
    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    monkeypatch.setattr(socket.socket, "connect", drop_ipv6)

    assert call(proxy) == 200
    assert waited == [connect_timeout]
