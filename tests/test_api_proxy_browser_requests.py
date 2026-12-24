"""``nova api-proxy`` forwards nothing a page in the user's browser could send.

The rules are shared with ``mcp-proxy`` (``proxy/_relay.py``, tested case by case in
``test_mcp_proxy_http.py``); these pin that every method of this listener applies them.
"""
from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy


@pytest.fixture
def proxy(tmp_path: Path) -> Iterator[ApiProxy]:
    writer = CapsuleWriter(run_id="01HXTEST000000000000000000", base_dir=tmp_path)
    writer.open()
    running = ApiProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream.invalid",
        writer=writer, parent_span_id="0" * 16, allowed_hosts=frozenset({"proxy"}),
    )
    threading.Thread(target=running.run, daemon=True).start()
    deadline = time.monotonic() + 10
    while running._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert running._server is not None, "proxy did not start"
    yield running
    running._server.shutdown()


def _send(proxy: ApiProxy, method: str, headers: dict[str, str], body: bytes) -> int:
    port = proxy._server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.putrequest(method, "/v1/files", skip_host=True)
        for name, value in headers.items():
            connection.putheader(name, value.format(port=port))
        connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        return connection.getresponse().status
    finally:
        connection.close()


REBINDING = {"Host": "evil.example:{port}", "Origin": "http://evil.example:{port}"}
CROSS_SITE = {"Host": "127.0.0.1:{port}", "Origin": "https://evil.example"}
# An <img>, <script> or navigation: a browser sends no Origin, only where it came from.
NO_ORIGIN = {"Host": "127.0.0.1:{port}", "Sec-Fetch-Site": "cross-site"}


@pytest.mark.parametrize(
    ("method", "headers", "body"),
    [
        ("GET", {"Host": "evil.example:{port}"}, b""),
        ("POST", REBINDING, b"{}"),
        ("PUT", REBINDING, b"{}"),
        ("DELETE", REBINDING, b""),
        ("POST", CROSS_SITE, b"{}"),
        ("POST", CROSS_SITE, b'{"stream":true}'),
        ("GET", NO_ORIGIN, b""),
        ("GET", {**NO_ORIGIN, "Sec-Fetch-Site": "same-site"}, b""),
    ],
    ids=[
        "get", "post", "put", "delete", "cross-site", "cross-site-stream",
        "cross-site-no-origin", "same-site-no-origin",
    ],  # fmt: skip
)
def test_a_request_a_web_page_could_send_is_not_forwarded(
    proxy: ApiProxy, method: str, headers: dict[str, str], body: bytes
) -> None:
    with (
        patch.object(proxy, "_handle_request_ex") as buffered,
        patch.object(proxy, "_relay_stream") as streamed,
    ):
        assert _send(proxy, method, headers, body) == 403
    buffered.assert_not_called()
    streamed.assert_not_called()


@pytest.mark.parametrize("host", ["127.0.0.1:{port}", "localhost:{port}", "proxy:{port}"])
def test_a_client_is_still_forwarded(proxy: ApiProxy, host: str) -> None:
    with patch.object(
        proxy, "_handle_request_ex", return_value=(200, b"{}", "application/json", [])
    ) as buffered:
        assert _send(proxy, "GET", {"Host": host}, b"") == 200
    buffered.assert_called_once()


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_the_listeners_own_page_or_a_typed_address_is_forwarded(
    proxy: ApiProxy, site: str
) -> None:
    with patch.object(
        proxy, "_handle_request_ex", return_value=(200, b"{}", "application/json", [])
    ) as buffered:
        headers = {"Host": "127.0.0.1:{port}", "Sec-Fetch-Site": site}
        assert _send(proxy, "GET", headers, b"") == 200
    buffered.assert_called_once()
