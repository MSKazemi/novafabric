"""H4: a daemon that does not take a run must never block the user's workload.

A worker runs nothing until the client sends ``start``, which the client does only
after ``ready``. Until then a refusal, a silence or a lost connection is followed by
a direct ``nova capture --no-daemon``. A daemon that vanishes *after* ``start`` is
different: the workload may be running, so the client must not start a second copy.
"""

from __future__ import annotations

import errno
import os
import signal
import socket
import threading
import time

import pytest

from novafabric.daemon import client
from novafabric.daemon.protocol import read_frame, recv_fds, write_frame


class _ExecSentinel(Exception):
    pass


def _serve_once(
    daemon_sock: socket.socket, reply: dict[str, object] | None, *, ready: bool = False
) -> threading.Thread:
    """Take one request; with *ready*, take the ``start`` too before replying."""

    def _run() -> None:
        read_frame(daemon_sock)
        if ready:
            write_frame(daemon_sock, {"event": "ready"})
            for fd in recv_fds(daemon_sock, 3):
                os.close(fd)
            assert read_frame(daemon_sock) == {"op": "start"}
        if reply is not None:
            write_frame(daemon_sock, reply)
        daemon_sock.close()

    thread = threading.Thread(target=_run)
    thread.start()
    return thread


def _run_main(
    monkeypatch: pytest.MonkeyPatch, reply: dict[str, object] | None, *, ready: bool = False
) -> tuple[object, dict[str, object]]:
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    called: dict[str, object] = {}

    def fake_execvp(file: str, args: list[str]) -> None:
        called["file"] = file
        called["args"] = args
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    thread = _serve_once(daemon_sock, reply, ready=ready)
    outcome: object
    try:
        outcome = client.main(["python", "agent.py"])
    except _ExecSentinel:
        outcome = "exec"
    thread.join(timeout=5)
    client_sock.close()
    return outcome, called


@pytest.mark.parametrize("reason", ["busy", "bad-op", "uid-denied", "something-new"])
def test_refusal_falls_back_to_direct_capture(monkeypatch, capsys, reason):
    outcome, called = _run_main(monkeypatch, {"event": "error", "reason": reason})
    assert outcome == "exec", "a refused run must still execute the workload"
    assert called["file"] == "nova"
    assert called["args"] == ["nova", "capture", "--no-daemon", "python", "agent.py"]
    err = capsys.readouterr().err
    assert "novacap:" in err and reason in err
    assert "--no-daemon" in err


def test_uid_denied_warning_names_the_socket_override(monkeypatch, capsys):
    _run_main(monkeypatch, {"event": "error", "reason": "uid-denied"})
    assert "NOVAFABRIC_CAPTURE_SOCKET" in capsys.readouterr().err


def test_daemon_vanishing_mid_run_does_not_rerun_workload(monkeypatch, capsys):
    # EOF after `start`: the workload may be running, so a second copy would
    # duplicate its side effects. Surface failure instead.
    outcome, called = _run_main(monkeypatch, None, ready=True)
    assert outcome == 1
    assert called == {}
    assert "novacap:" in capsys.readouterr().err


def test_receive_error_mid_run_does_not_rerun_workload(monkeypatch):
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    called: dict[str, object] = {}
    monkeypatch.setattr(client.os, "execvp", lambda f, a: called.setdefault("exec", a))
    frames = iter([{"event": "ready"}])

    def read(_sock: socket.socket) -> dict[str, object]:
        for frame in frames:
            return frame
        raise ConnectionResetError("peer reset")

    monkeypatch.setattr(client, "_read_frame", read)
    thread = _serve_once(daemon_sock, None, ready=True)
    assert client.main(["python", "agent.py"]) == 1
    thread.join(timeout=5)
    client_sock.close()
    assert called == {}


def test_run_via_daemon_restores_signal_handlers(monkeypatch):
    before_int = signal.getsignal(signal.SIGINT)
    before_term = signal.getsignal(signal.SIGTERM)
    _run_main(monkeypatch, {"event": "exit", "code": 0}, ready=True)
    assert signal.getsignal(signal.SIGINT) is before_int
    assert signal.getsignal(signal.SIGTERM) is before_term


def test_a_daemon_lost_before_it_is_ready_is_passed_over(monkeypatch, capsys):
    outcome, called = _run_main(monkeypatch, None)
    assert outcome == "exec"
    assert called["args"] == ["nova", "capture", "--no-daemon", "python", "agent.py"]
    assert "connection closed" in capsys.readouterr().err


def test_a_silent_daemon_is_passed_over_and_never_told_to_start(monkeypatch, capsys):
    """A stopped daemon takes the connection and says nothing."""
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    monkeypatch.setattr(client, "READY_TIMEOUT_S", 0.2)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    with daemon_sock:
        with pytest.raises(_ExecSentinel):
            client.main(["python", "agent.py"])
        # The daemon wakes up: it finds the request, then a closed connection. No
        # descriptor of the caller's was ever queued for it.
        assert read_frame(daemon_sock) is not None
        _msg, fds, _flags, _addr = socket.recv_fds(daemon_sock, 1, 3)
        assert (_msg, fds) == (b"", [])
    assert "did not answer" in capsys.readouterr().err


def test_ctrl_c_while_waiting_runs_nothing(monkeypatch):
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)

    def interrupted(*_args: object) -> None:
        raise KeyboardInterrupt

    def never(*_args: object) -> None:
        raise AssertionError("the workload must not run")

    monkeypatch.setattr(client, "_await_ready", interrupted)
    monkeypatch.setattr(client.os, "execvp", never)
    with daemon_sock:
        assert client.main(["python", "agent.py"]) == 130


def test_an_ignored_signal_is_reported_and_not_forwarded(monkeypatch):
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    seen: dict[str, object] = {}

    def serve() -> None:
        seen["request"] = read_frame(daemon_sock)
        write_frame(daemon_sock, {"event": "ready"})
        for fd in recv_fds(daemon_sock, 3):
            os.close(fd)
        read_frame(daemon_sock)
        seen["handler"] = signal.getsignal(signal.SIGINT)
        write_frame(daemon_sock, {"event": "exit", "code": 0})

    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    thread = threading.Thread(target=serve)
    try:
        thread.start()
        assert client.main(["true"]) == 0
        thread.join(timeout=5)
    finally:
        signal.signal(signal.SIGINT, previous)
        client_sock.close()
        daemon_sock.close()
    request = seen["request"]
    assert isinstance(request, dict) and int(signal.SIGINT) in request["ignored_signals"]
    assert seen["handler"] is signal.SIG_IGN


def test_stdio_that_cannot_be_passed_runs_direct_without_a_start(monkeypatch, capsys):
    def closed(*_args: object) -> None:
        raise OSError(errno.EBADF, "Bad file descriptor")

    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    monkeypatch.setattr(client.socket, "send_fds", closed)
    monkeypatch.setattr(client, "_await_ready", lambda *_args: None)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    with daemon_sock:
        with pytest.raises(_ExecSentinel):
            client.main(["python", "agent.py"])
        assert read_frame(daemon_sock) is not None  # the request
        assert read_frame(daemon_sock) is None  # and no `start`
    assert "cannot pass it stdin" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "sent"),
    [
        (["--", "echo", "hi"], ["echo", "hi"]),
        (["echo", "--", "hi"], ["echo", "--", "hi"]),
    ],
)
def test_a_leading_double_dash_is_not_the_program(monkeypatch, argv, sent):
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    seen: list[list[str]] = []

    def refuse(*_args: object) -> None:
        raise client.DaemonRefused("busy")

    def fake_execvp(file: str, args: list[str]) -> None:
        seen.append(args)
        raise _ExecSentinel

    monkeypatch.setattr(client, "_await_ready", refuse)
    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    with daemon_sock:
        with pytest.raises(_ExecSentinel):
            client.main(argv)
        request = read_frame(daemon_sock)
    assert request is not None and request["argv"] == sent
    assert seen == [["nova", "capture", "--no-daemon", *argv]]


def test_a_double_dash_alone_is_a_usage_error(capsys):
    assert client.main(["--"]) == 2
    assert "usage" in capsys.readouterr().err


@pytest.mark.parametrize("closed", [0, 1, 2])
def test_a_closed_stream_goes_direct_before_there_is_a_socket(monkeypatch, closed):
    def fstat(fd: int) -> None:
        if fd == closed:
            raise OSError(errno.EBADF, "Bad file descriptor")

    def no_socket() -> None:
        raise AssertionError("a socket would take the closed number")

    def fake_execvp(file: str, args: list[str]) -> None:
        assert args == ["nova", "capture", "--no-daemon", "true"]
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "fstat", fstat)
    monkeypatch.setattr(client, "try_connect", no_socket)
    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    with pytest.raises(_ExecSentinel):
        client.main(["true"])


def test_one_time_limit_covers_a_large_request_and_the_answer(monkeypatch, capsys):
    """A stopped daemon reads nothing: a send that fills the buffer must not add time."""
    client_sock, daemon_sock = socket.socketpair()
    monkeypatch.setattr(client, "try_connect", lambda: client_sock)
    monkeypatch.setattr(client, "READY_TIMEOUT_S", 0.5)
    monkeypatch.setenv("BIG_FOR_TEST", "v" * 8_000_000)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecSentinel

    monkeypatch.setattr(client.os, "execvp", fake_execvp)
    started = time.monotonic()
    with daemon_sock, pytest.raises(_ExecSentinel):
        client.main(["true"])
    assert time.monotonic() - started < 5
    assert "did not answer" in capsys.readouterr().err
