"""A capture daemon that has stopped taking connections blocks nobody.

``connect`` on a unix socket waits, without a limit, while the queue of the listener is
full. ``nova capture``, ``novacap`` and ``nova daemon start|stop|status`` waited with it.
"""

from __future__ import annotations

import os
import socket
import struct
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.daemon import client, worker

runner = CliRunner()


@pytest.fixture
def full_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The daemon socket, held by a listener whose queue is full."""
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setattr(client, "SOCKET_TIMEOUT_S", 0.2)
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    path = run / "capture.sock"
    waiting: list[socket.socket] = []
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(0)
        while True:
            sock = socket.socket(socket.AF_UNIX)
            sock.setblocking(False)
            waiting.append(sock)
            try:
                sock.connect(str(path))
            except BlockingIOError:
                break
        yield path
        for sock in waiting:
            sock.close()


def test_novacap_goes_on_without_the_daemon(full_socket: Path) -> None:
    started = time.monotonic()
    assert client.try_connect() is None
    assert time.monotonic() - started < 5


def test_an_accepted_run_may_take_as_long_as_it_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only connecting and sending are limited, never the wait for the workload."""
    path = tmp_path / "s"
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_SOCKET", str(path))
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(1)
        sock = client.try_connect()
        assert sock is not None
        with sock:
            limit = sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, 16)
            assert struct.unpack("ll", limit) == (10, 0)
            assert sock.gettimeout() is None


def test_a_request_the_daemon_does_not_read_is_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, "SOCKET_TIMEOUT_S", 0.2)
    path = tmp_path / "s"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(1)
        with client.connect(str(path)) as sock, pytest.raises(BlockingIOError):
            client._send_request(sock, ["x" * 4_000_000])


def test_a_worker_whose_client_has_gone_does_not_run_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client gave up before `ready`, and runs the command itself."""

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the workload must not start")

    monkeypatch.setattr(worker, "_run_capture", never)
    monkeypatch.setattr(worker, "_adopt_stdio", never)
    # The worker is meant for a forked child: keep its changes off this process.
    monkeypatch.setattr(worker, "_apply_env", lambda env: None)
    monkeypatch.setattr(worker, "_adopt_signals", lambda ignored: None)
    monkeypatch.setattr(worker.os, "umask", lambda mask: 0)
    ours, theirs = socket.socketpair()
    with theirs:
        ours.close()
        request = {
            "argv": ["true"], "cwd": str(tmp_path),
            "umask": 0o022, "gid": os.getegid(), "groups": sorted(os.getgroups()),
        }
        monkeypatch.setattr(worker.os, "chdir", lambda path: None)
        assert worker.run_worker(theirs, request) == 1


def test_nova_capture_runs_the_command_itself(
    full_socket: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: Any) -> None:
        raise AssertionError("must not hand the run to this daemon")

    monkeypatch.setattr(os, "execvp", never)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["capture", "--", "true"])
    assert result.exit_code == 0, result.output
    assert list((tmp_path / "capsules").glob("*/capsule.yaml"))


def test_daemon_status_says_that_it_does_not_answer(full_socket: Path) -> None:
    result = runner.invoke(app, ["daemon", "status"])
    assert result.exit_code == 0, result.output
    assert "not answering" in result.output


def test_daemon_start_leaves_the_socket_of_the_other_daemon(full_socket: Path) -> None:
    before = full_socket.stat().st_ino
    result = runner.invoke(app, ["daemon", "start"])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not answering" in result.output
    assert full_socket.stat().st_ino == before


def test_daemon_stop_does_not_call_it_stopped(
    full_socket: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: Any) -> None:
        raise AssertionError("nothing may be signalled")

    monkeypatch.setattr(os, "kill", never)
    pidfile = full_socket.with_name("capture.pid")
    pidfile.write_text(str(os.getpid()))
    result = runner.invoke(app, ["daemon", "stop"])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not answering" in result.output
    assert pidfile.exists()


def test_the_dashboard_reports_it_as_not_alive(full_socket: Path, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    token = "status-" + "token"
    app_ = create_app(capsule_dir=tmp_path / "runs", token=token, db_path=tmp_path / "r.db")
    with TestClient(app_, base_url="http://127.0.0.1") as http:
        reply = http.get(
            "/api/ops/daemon-status", headers={"Authorization": f"Bearer {token}"}
        )
    assert reply.status_code == 200, reply.text
    assert (reply.json()["ok"], reply.json()["alive"]) == (True, False)
