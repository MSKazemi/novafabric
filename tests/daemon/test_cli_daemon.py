import os
import stat

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.daemon.server import CaptureDaemon

runner = CliRunner()


def test_daemon_status_no_daemon(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    result = runner.invoke(app, ["daemon", "status"])
    assert result.exit_code == 0
    assert "not running" in result.stdout.lower()


def test_daemon_help_lists_subcommands():
    result = runner.invoke(app, ["daemon", "--help"])
    assert result.exit_code == 0
    for sub in ("start", "stop", "status"):
        assert sub in result.stdout


def test_daemon_stop_no_daemon(tmp_path, monkeypatch):
    # `stop` now asks the socket, so a developer's live daemon must not be found.
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    result = runner.invoke(app, ["daemon", "stop"])
    assert result.exit_code == 0
    assert "not running" in result.stdout.lower()


def _start_without_serving(tmp_path, monkeypatch):
    """`daemon start` with the accept loop stubbed out."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(CaptureDaemon, "serve_forever", lambda self: self.close())
    old = os.umask(0o022)
    try:
        return runner.invoke(app, ["daemon", "start"])
    finally:
        os.umask(old)


def test_daemon_start_creates_a_private_run_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    result = _start_without_serving(tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert stat.S_IMODE((tmp_path / "home" / "run").stat().st_mode) == 0o700


def test_daemon_start_reports_a_directory_it_will_not_use(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_SOCKET", str(shared / "capture.sock"))
    result = _start_without_serving(tmp_path, monkeypatch)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "group or others" in result.output
    assert not (tmp_path / "home" / "run" / "capture.pid").exists()
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755

# ---------- `nova daemon stop` signals the socket's listener, never a stale pid ----------
#
# The pidfile outlives a daemon killed by SIGKILL, the OOM killer or a reboot
# (NOVAFABRIC_HOME is often on a persistent or shared filesystem). `stop` used to
# SIGTERM whatever process the kernel had since given that pid.

import signal  # noqa: E402
import socket  # noqa: E402

import pytest  # noqa: E402

from novafabric.cli import daemon as daemon_cli  # noqa: E402
from novafabric.daemon import client  # noqa: E402


@pytest.fixture()
def kills(monkeypatch):
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(daemon_cli.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


def _home(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    return run_dir


def _exited_cleanly(result, code):
    assert result.exit_code == code, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        result.exception
    )


def test_stop_does_not_signal_a_live_pid_from_a_stale_pidfile(tmp_path, monkeypatch, kills):
    run_dir = _home(tmp_path, monkeypatch)
    # A live pid that is certainly not a capture daemon: this test process.
    (run_dir / "capture.pid").write_text(str(os.getpid()))
    result = runner.invoke(app, ["daemon", "stop"])
    _exited_cleanly(result, 0)
    assert kills == []
    assert "stale pidfile removed" in result.stdout
    assert not (run_dir / "capture.pid").exists()


def test_stop_with_an_unreadable_pidfile_exits_cleanly(tmp_path, monkeypatch, kills):
    run_dir = _home(tmp_path, monkeypatch)
    (run_dir / "capture.pid").write_text("not-a-pid\n")
    result = runner.invoke(app, ["daemon", "stop"])
    _exited_cleanly(result, 0)
    assert kills == []
    assert "not running" in result.stdout.lower()


def test_stop_ignores_a_socket_file_nobody_listens_on(tmp_path, monkeypatch, kills):
    run_dir = _home(tmp_path, monkeypatch)
    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(run_dir / "capture.sock"))
    leftover.close()  # the socket file stays; connect() is refused
    assert (run_dir / "capture.sock").exists()
    (run_dir / "capture.pid").write_text(str(os.getpid()))
    assert daemon_cli._listener_pid() is None
    result = runner.invoke(app, ["daemon", "stop"])
    _exited_cleanly(result, 0)
    assert kills == []


def test_stop_signals_the_process_listening_on_the_socket(tmp_path, monkeypatch, kills):
    run_dir = _home(tmp_path, monkeypatch)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(run_dir / "capture.sock"))
    listener.listen(1)
    try:
        # The pidfile disagrees with the socket: the socket wins.
        (run_dir / "capture.pid").write_text("999999999")
        assert daemon_cli._listener_pid() == os.getpid()
        result = runner.invoke(app, ["daemon", "stop"])
    finally:
        listener.close()
    _exited_cleanly(result, 0)
    assert kills == [(os.getpid(), signal.SIGTERM)]
    assert f"pid {os.getpid()}" in result.stdout


def test_stop_refuses_when_the_daemon_pid_is_not_visible(tmp_path, monkeypatch, kills):
    _home(tmp_path, monkeypatch)
    monkeypatch.setattr(daemon_cli, "_listener_pid", lambda: 0)
    result = runner.invoke(app, ["daemon", "stop"])
    _exited_cleanly(result, 1)
    assert kills == []
    assert "not visible" in result.stdout


def test_status_does_not_call_a_silent_listener_running(tmp_path, monkeypatch):
    """A stopped daemon's socket still takes connections."""
    run_dir = _home(tmp_path, monkeypatch)
    monkeypatch.setattr(client, "SOCKET_TIMEOUT_S", 0.2)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(run_dir / "capture.sock"))
        listener.listen(4)
        result = runner.invoke(app, ["daemon", "status"])
    _exited_cleanly(result, 0)
    assert "not answering" in result.output


def test_start_with_a_long_home_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVAFABRIC_CAPTURE_SOCKET", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / ("h" * 120)))
    result = runner.invoke(app, ["daemon", "start"])
    _exited_cleanly(result, 1)
    assert "NOVAFABRIC_CAPTURE_SOCKET" in result.output


def test_listener_pid_is_none_without_a_socket(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    assert daemon_cli._listener_pid() is None
