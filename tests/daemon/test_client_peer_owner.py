"""``novacap`` sends a run only to a daemon served by the same user.

The request frame carries the caller's whole environment and the descriptors
of its stdin/stdout/stderr. The daemon checks the *client's* UID, but the
client used to send first and let the daemon refuse: a socket served by another
user's process (a shared ``NOVAFABRIC_HOME``, a socket path in a shared
directory) had already received everything by the time ``uid-denied`` came
back. The client now reads the serving process's UID first (``SO_PEERCRED``)
and, when it is not its own or cannot be read, sends nothing and runs the
workload directly.
"""

from __future__ import annotations

import os
import socket
import threading

import pytest

from novafabric.daemon import client
from novafabric.daemon.protocol import read_frame, recv_fds, write_frame


class _ExecSentinel(Exception):
    pass


def _patch_exec(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    called: dict[str, object] = {}

    def fake_execvp(file: str, args: list[str]) -> None:
        called["file"] = file
        called["args"] = args
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    return called


def _drain(sock: socket.socket) -> bytes:
    """Everything the client wrote before it closed its end."""
    sock.settimeout(5)
    data = bytearray()
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            return bytes(data)
        data.extend(chunk)


def test_peer_uid_of_a_same_user_socket_is_our_uid() -> None:
    a, b = socket.socketpair()
    try:
        assert client.peer_uid(a) == os.getuid()
    finally:
        a.close()
        b.close()


def test_peer_uid_of_a_real_listener_is_our_uid(tmp_path) -> None:
    path = tmp_path / "d.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.connect(str(path))
        assert client.peer_uid(conn) == os.getuid()
    finally:
        conn.close()
        listener.close()


def test_same_user_daemon_still_gets_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    called = _patch_exec(monkeypatch)
    seen: dict[str, object] = {}

    def _serve() -> None:
        seen["request"] = read_frame(daemon_sock)
        write_frame(daemon_sock, {"event": "ready"})
        for fd in recv_fds(daemon_sock, 3):
            os.close(fd)
        read_frame(daemon_sock)  # start
        write_frame(daemon_sock, {"event": "exit", "code": 7})
        daemon_sock.close()

    thread = threading.Thread(target=_serve)
    thread.start()
    try:
        assert client.main(["python", "agent.py"]) == 7
    finally:
        thread.join(timeout=5)
        client_sock.close()
    assert called == {}, "a verified daemon must not trigger the direct fallback"
    request = seen["request"]
    assert isinstance(request, dict) and request["argv"] == ["python", "agent.py"]


@pytest.mark.parametrize("owner", [os.getuid() + 1, 0 if os.getuid() != 0 else 1, None])
def test_a_daemon_of_another_or_unknown_user_gets_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], owner: int | None
) -> None:
    monkeypatch.setenv("SECRET_FOR_TEST", "must-not-cross-the-socket")
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    monkeypatch.setattr(client, "peer_uid", lambda _sock: owner)
    called = _patch_exec(monkeypatch)
    try:
        with pytest.raises(_ExecSentinel):
            client.main(["python", "agent.py"])
        # The client closed its end without writing a single byte: no frame,
        # no environment, no descriptors.
        assert _drain(daemon_sock) == b""
    finally:
        daemon_sock.close()
        client_sock.close()
    assert called["args"] == ["nova", "capture", "--no-daemon", "python", "agent.py"]
    err = capsys.readouterr().err
    assert "novacap:" in err and "sending it nothing" in err
    assert "NOVAFABRIC_CAPTURE_SOCKET" in err
    assert ("unknown user" in err) if owner is None else (f"uid {owner}" in err)


def test_peer_uid_is_none_when_the_platform_has_no_peercred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(client.socket, "SO_PEERCRED", raising=False)
    a, b = socket.socketpair()
    try:
        assert client.peer_uid(a) is None
    finally:
        a.close()
        b.close()


def test_peer_uid_is_none_when_the_query_fails() -> None:
    class _Broken:
        def getsockopt(self, *_args: object) -> bytes:
            raise OSError("not a unix socket")

    assert client.peer_uid(_Broken()) is None  # type: ignore[arg-type]


def test_peer_uid_is_none_on_a_short_credential_record() -> None:
    class _Short:
        def getsockopt(self, *_args: object) -> bytes:
            return b"\x00\x01"

    assert client.peer_uid(_Short()) is None  # type: ignore[arg-type]
