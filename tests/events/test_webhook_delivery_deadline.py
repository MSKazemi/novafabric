"""One webhook attempt is bounded in wall-clock time, not only per socket read."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest

from novafabric.events.sinks import DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S, WebhookSink

_TRICKLE_S = 0.1
_REPLY = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-Pad: " + b"a" * 40 + b"\r\n\r\n"


def _serve(delay_s: float) -> tuple[socket.socket, str]:
    """A one-reply stub that sends one byte every *delay_s* seconds."""
    server = socket.create_server(("127.0.0.1", 0))

    def run() -> None:
        try:
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                if not delay_s:
                    conn.sendall(_REPLY)
                    return
                for byte in _REPLY:
                    conn.sendall(bytes([byte]))
                    time.sleep(delay_s)
        except OSError:
            pass

    threading.Thread(target=run, daemon=True).start()
    return server, f"http://127.0.0.1:{server.getsockname()[1]}/hook"


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    yield


@pytest.mark.parametrize("pinned", [(), ("127.0.0.1",)])
def test_a_trickled_reply_is_cut_off_at_the_timeout(pinned: tuple[str, ...]) -> None:
    server, url = _serve(_TRICKLE_S)
    with server:
        started = time.monotonic()
        sink = WebhookSink(url, timeout_s=0.5, max_retries=0, connect_addresses=pinned)
        result = sink.deliver({})
    assert result.ok is False
    assert result.error == "delivery deadline of 0.5s exceeded"
    assert time.monotonic() - started < 3.0  # the whole reply takes over 8s


def test_a_prompt_reply_is_delivered() -> None:
    server, url = _serve(0)
    with server:
        result = WebhookSink(url, timeout_s=5.0, max_retries=0).deliver({})
    assert result.ok is True and result.status_code == 200


@pytest.mark.parametrize(
    ("configured", "applied"),
    [
        (float("inf"), DEFAULT_TIMEOUT_S),
        (float("nan"), DEFAULT_TIMEOUT_S),
        (-1.0, DEFAULT_TIMEOUT_S),
        (0.0, DEFAULT_TIMEOUT_S),
        (1e12, MAX_TIMEOUT_S),
        (2.0, 2.0),
    ],
)
def test_the_configured_timeout_is_bounded(configured: float, applied: float) -> None:
    assert WebhookSink("https://h.example/x", timeout_s=configured)._timeout == applied
