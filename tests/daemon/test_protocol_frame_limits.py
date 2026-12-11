"""A frame the daemon cannot trust is refused as a broken connection.

Before the fix the 4-byte length prefix alone decided how much the daemon
buffered (an HTTP probe's ``GET `` reads as a 1.1 GiB frame and stalled the
single-threaded accept loop), and a body that was not a JSON object escaped as
``ValueError``/``AttributeError``: it crashed the daemon's accept loop, or killed
a worker's cancel watcher so the run could no longer be cancelled.
"""

from __future__ import annotations

import signal
import socket
import struct
import threading

import pytest

from novafabric.daemon import protocol
from novafabric.daemon import server as server_mod
from novafabric.daemon import worker as worker_mod
from novafabric.daemon.protocol import (
    MAX_FRAME_BYTES,
    ProtocolError,
    read_frame,
    write_frame,
)
from novafabric.daemon.server import CaptureDaemon

_HEADER = struct.Struct(">I")
_TIMEOUT_S = 10.0
"""A regression that tries to read the advertised body would block; the socket
timeout turns that into a TimeoutError (not a ProtocolError), so the test fails
instead of hanging."""


def _pair() -> tuple[socket.socket, socket.socket]:
    a, b = socket.socketpair()
    a.settimeout(_TIMEOUT_S)
    b.settimeout(_TIMEOUT_S)
    return a, b


def _send_raw(sock: socket.socket, body: bytes) -> None:
    sock.sendall(_HEADER.pack(len(body)) + body)


def test_protocol_error_is_a_connection_error() -> None:
    # Every existing caller handles OSError as "drop this connection".
    assert issubclass(ProtocolError, ConnectionError)
    assert issubclass(ProtocolError, OSError)


def test_oversized_length_prefix_is_refused_before_reading_the_body() -> None:
    a, b = _pair()
    try:
        a.sendall(_HEADER.pack(MAX_FRAME_BYTES + 1))  # no body follows
        with pytest.raises(ProtocolError, match="exceeds"):
            read_frame(b)
    finally:
        a.close()
        b.close()


def test_an_http_request_on_the_socket_is_refused_not_buffered() -> None:
    a, b = _pair()
    try:
        a.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        with pytest.raises(ProtocolError, match="exceeds"):
            read_frame(b)
    finally:
        a.close()
        b.close()


def test_a_frame_exactly_at_the_limit_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"op":"capture"}'
    monkeypatch.setattr(protocol, "MAX_FRAME_BYTES", len(body))
    a, b = _pair()
    try:
        _send_raw(a, body)
        assert read_frame(b) == {"op": "capture"}
    finally:
        a.close()
        b.close()


def test_a_frame_one_byte_over_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"op":"capture"}'
    monkeypatch.setattr(protocol, "MAX_FRAME_BYTES", len(body) - 1)
    a, b = _pair()
    try:
        _send_raw(a, body)
        with pytest.raises(ProtocolError, match="exceeds"):
            read_frame(b)
    finally:
        a.close()
        b.close()


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"not json at all", "not UTF-8 JSON"),
        (b"\xff\xfe\xfd", "not UTF-8 JSON"),
        (b"[" * 100_000 + b"]" * 100_000, "not UTF-8 JSON"),  # RecursionError
        (b'["op", "capture"]', "JSON list, not an object"),
        (b'"capture"', "JSON str, not an object"),
        (b"null", "JSON NoneType, not an object"),
    ],
)
def test_a_body_that_is_not_a_json_object_is_a_protocol_error(body: bytes, reason: str) -> None:
    a, b = _pair()
    try:
        _send_raw(a, body)
        with pytest.raises(ProtocolError) as excinfo:
            read_frame(b)
        assert reason in str(excinfo.value)
    finally:
        a.close()
        b.close()


def test_a_valid_frame_still_round_trips_after_the_checks() -> None:
    a, b = _pair()
    try:
        write_frame(a, {"op": "capture", "argv": ["echo", "hi"], "env": {"K": "v"}})
        assert read_frame(b) == {"op": "capture", "argv": ["echo", "hi"], "env": {"K": "v"}}
    finally:
        a.close()
        b.close()


def test_server_drops_an_http_probe_without_forking_or_crashing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    forked: list[int] = []
    monkeypatch.setattr(server_mod.os, "fork", lambda: forked.append(1) or 1)
    daemon = CaptureDaemon(socket_path=tmp_path / "run" / "capture.sock")
    a, b = _pair()
    try:
        b.sendall(b"GET / HTTP/1.1\r\n\r\n")
        daemon._handle(a)  # must return, not raise into the accept loop
        assert forked == []
        # The daemon closed this client. It closes with the probe's bytes still
        # unread, so Linux answers with RST instead of FIN: a reset is a close too.
        try:
            assert b.recv(1) == b""
        except ConnectionResetError:
            pass
    finally:
        b.close()


def test_server_drops_a_non_object_request_without_forking_or_crashing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    forked: list[int] = []
    monkeypatch.setattr(server_mod.os, "fork", lambda: forked.append(1) or 1)
    daemon = CaptureDaemon(socket_path=tmp_path / "run" / "capture.sock")
    a, b = _pair()
    try:
        _send_raw(b, b'["capture"]')
        daemon._handle(a)
        assert forked == []
        assert b.recv(1) == b""
    finally:
        b.close()


def test_cancel_watcher_cancels_the_run_on_a_bad_control_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[int] = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda _pg, sig: killed.append(sig))
    monkeypatch.setattr(worker_mod, "_GRACE_KILL_S", 0.0)
    a, b = socket.socketpair()
    done = threading.Event()
    try:
        watcher = worker_mod._start_cancel_watcher(b, done)
        _send_raw(a, b'["signal"]')  # used to raise AttributeError and kill the thread
        watcher.join(timeout=30.0)
        assert not watcher.is_alive()
        assert killed[:1] == [int(signal.SIGTERM)]  # treated like a disconnect
        assert int(signal.SIGKILL) in killed
    finally:
        done.set()
        a.close()
        b.close()
