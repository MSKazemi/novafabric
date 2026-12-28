"""End-to-end fidelity gate (ADR-0092).

Proves a capsule produced via the warm daemon (`novacap`) is structurally
identical to one from a direct `nova capture --no-daemon`, modulo volatile
fields. Starts a real daemon subprocess; always tears it down.
"""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml

VOLATILE = {"run_id", "created_at", "finished_at", "duration_ms", "capsule_id"}

_HAVE_CLI = shutil.which("nova") is not None and shutil.which("novacap") is not None


def _normalize(capsule_dir: Path) -> dict:
    data = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    return {k: v for k, v in data.items() if k not in VOLATILE}


def _wait_for_socket(
    path: Path, proc: subprocess.Popen, log: Path, timeout: float = 60.0
) -> None:
    """Block until the daemon binds its socket, or fail with real diagnostics.

    The timeout is generous because the suite runs under `pytest -n auto`, where a
    fresh interpreter plus imports takes far longer than on an idle machine; 15s
    was enough alone and failed reproducibly under load. Polling `proc.poll()`
    keeps that generosity cheap -- a daemon that actually dies fails immediately
    instead of burning the whole timeout, so "slow" stays distinguishable from
    "crashed" rather than collapsing into one unexplained assertion.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        if proc.poll() is not None:
            raise AssertionError(
                f"daemon exited with code {proc.returncode} before binding {path}\n"
                f"--- daemon output ---\n{log.read_text(errors='replace')}"
            )
        time.sleep(0.1)
    raise AssertionError(
        f"daemon socket {path} never appeared within {timeout:.0f}s "
        f"(process still alive={proc.poll() is None})\n"
        f"--- daemon output ---\n{log.read_text(errors='replace')}"
    )


@pytest.mark.skipif(not _HAVE_CLI, reason="nova/novacap console scripts not installed")
def test_daemon_capsule_matches_direct(tmp_path):
    env = {**os.environ, "NOVAFABRIC_HOME": str(tmp_path)}
    env.pop("NOVAFABRIC_CAPTURE_SOCKET", None)
    workload = ["python", "-c", "print('fidelity')"]

    # 1) direct (in-process), same cwd so working_directory matches
    subprocess.run(
        ["nova", "capture", "--no-daemon", *workload],
        check=True, env=env, cwd=str(tmp_path),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    direct_dirs = sorted((tmp_path / "capsules").glob("*"))
    assert len(direct_dirs) == 1

    # 2) start the daemon, run the same workload via novacap
    sock = tmp_path / "run" / "capture.sock"
    # Kept on disk rather than DEVNULL: it is the only way a failure here can say
    # why the daemon never came up.
    daemon_log = tmp_path / "daemon.log"
    log_fh = daemon_log.open("wb")
    daemon = subprocess.Popen(
        ["nova", "daemon", "start"], env=env,
        stdout=log_fh, stderr=subprocess.STDOUT,
    )
    try:
        _wait_for_socket(sock, daemon, daemon_log)
        subprocess.run(
            ["novacap", *workload],
            check=True, env=env, cwd=str(tmp_path),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
    finally:
        daemon.terminate()
        try:
            daemon.wait(timeout=10)
        except subprocess.TimeoutExpired:
            daemon.kill()
        log_fh.close()

    all_dirs = sorted((tmp_path / "capsules").glob("*"))
    assert len(all_dirs) == 2, f"expected 2 capsules, got {len(all_dirs)}"
    daemon_dir = next(d for d in all_dirs if d not in direct_dirs)

    direct_norm = _normalize(direct_dirs[0])
    daemon_norm = _normalize(daemon_dir)

    # Same structural shape and the behavioral fields match.
    assert set(direct_norm.keys()) == set(daemon_norm.keys())
    assert direct_norm["command"] == daemon_norm["command"] == list(workload)
    assert direct_norm["capture_mode"] == daemon_norm["capture_mode"] == "cli-wrapper"
    assert direct_norm["exit_code"] == daemon_norm["exit_code"] == 0
    assert direct_norm["model_call_count"] == daemon_norm["model_call_count"]
    assert direct_norm["working_directory"] == daemon_norm["working_directory"]


def _short_home() -> tempfile.TemporaryDirectory:
    # A unix socket path has about 100 bytes; pytest's tmp_path can be longer.
    return tempfile.TemporaryDirectory(prefix="nfd")


def _start_daemon(
    env: dict[str, str], cwd: Path, **kwargs: object
) -> tuple[subprocess.Popen, Path]:
    sock = Path(env["NOVAFABRIC_HOME"]) / "run" / "capture.sock"
    log = cwd / "daemon.log"
    with log.open("wb") as handle:
        daemon = subprocess.Popen(
            ["nova", "daemon", "start"], env=env, cwd=str(cwd),
            stdout=handle, stderr=subprocess.STDOUT, **kwargs,  # type: ignore[call-overload]
        )
    _wait_for_socket(sock, daemon, log)
    return daemon, sock


def _stop_daemon(daemon: subprocess.Popen) -> None:
    daemon.send_signal(signal.SIGCONT)
    daemon.terminate()
    try:
        daemon.wait(timeout=20)
    except subprocess.TimeoutExpired:
        daemon.kill()
        daemon.wait(timeout=10)


@pytest.mark.skipif(not _HAVE_CLI, reason="nova/novacap console scripts not installed")
def test_a_daemon_that_ignores_sigint_still_lets_the_run_be_interrupted(tmp_path: Path) -> None:
    """A daemon started in the background inherits an ignored SIGINT."""
    with _short_home() as home:
        env = {**os.environ, "NOVAFABRIC_HOME": home}
        env.pop("NOVAFABRIC_CAPTURE_SOCKET", None)
        daemon, _ = _start_daemon(
            env, tmp_path,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
        )
        try:
            client = subprocess.Popen(
                ["novacap", "sh", "-c", "touch started; sleep 60"], env=env, cwd=str(tmp_path),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                # The test runner itself may have been started with SIGINT ignored.
                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            )
            deadline = time.monotonic() + 60
            while not (tmp_path / "started").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            client.send_signal(signal.SIGINT)
            assert client.wait(timeout=60) == 130
        finally:
            _stop_daemon(daemon)
        assert len(list(Path(home).glob("capsules/*/capsule.yaml"))) == 1


@pytest.mark.skipif(not _HAVE_CLI, reason="nova/novacap console scripts not installed")
@pytest.mark.parametrize("client_argv", [["novacap"], ["nova", "capture"]], ids=["novacap", "nova"])
def test_a_stopped_daemon_neither_holds_nor_repeats_the_workload(
    tmp_path: Path, client_argv: list[str]
) -> None:
    with _short_home() as home:
        env = {**os.environ, "NOVAFABRIC_HOME": home}
        env.pop("NOVAFABRIC_CAPTURE_SOCKET", None)
        daemon, _ = _start_daemon(env, tmp_path)
        try:
            daemon.send_signal(signal.SIGSTOP)
            # Pipes on purpose: the run returns only once every holder of them has
            # closed them, so a stopped daemon that was handed them times out here.
            done = subprocess.run(
                [*client_argv, "sh", "-c", "echo x >> ran"], env=env, cwd=str(tmp_path),
                stdin=subprocess.PIPE, capture_output=True, text=True, timeout=90,
            )
            assert done.returncode == 0, done.stderr
            assert "Capsule written" in done.stdout
            assert "did not answer" in done.stderr
            daemon.send_signal(signal.SIGCONT)  # it now reads the abandoned request
            time.sleep(3)
        finally:
            _stop_daemon(daemon)
        assert (tmp_path / "ran").read_text() == "x\n"


def _modes(capsule: Path) -> dict[str, int]:
    return {
        str(path.relative_to(capsule)): stat.S_IMODE(path.lstat().st_mode)
        for path in (capsule, *capsule.rglob("*"))
    }


@pytest.mark.skipif(not _HAVE_CLI, reason="nova/novacap console scripts not installed")
def test_the_callers_umask_and_messages_are_those_of_a_direct_capture(tmp_path: Path) -> None:
    with _short_home() as home:
        env = {**os.environ, "NOVAFABRIC_HOME": home}
        env.pop("NOVAFABRIC_CAPTURE_SOCKET", None)
        # The daemon is the more permissive of the two.
        daemon, _ = _start_daemon(env, tmp_path, preexec_fn=lambda: os.umask(0o002))
        said: dict[str, str] = {}
        modes: dict[str, dict[str, int]] = {}
        made: dict[str, int] = {}
        try:
            for label, argv in (
                ("direct", ["nova", "capture", "--no-daemon"]),
                ("daemon", ["novacap"]),
            ):
                before = set(Path(home).glob("capsules/*"))
                done = subprocess.run(
                    [*argv, "sh", "-c", f"touch {label}; exit 7"], env=env, cwd=str(tmp_path),
                    capture_output=True, text=True, timeout=90,
                    preexec_fn=lambda: os.umask(0o077),
                )
                assert done.returncode == 7, done.stderr
                (capsule,) = set(Path(home).glob("capsules/*")) - before
                said[label] = (done.stdout + done.stderr).replace(capsule.name, "<id>")
                modes[label] = _modes(capsule)
                made[label] = stat.S_IMODE((tmp_path / label).stat().st_mode)
        finally:
            _stop_daemon(daemon)
        assert "Capsule written" in said["daemon"]
        assert said["daemon"] == said["direct"]
        assert modes["daemon"] == modes["direct"]
        assert made["daemon"] == made["direct"] == 0o600


@pytest.mark.skipif(not _HAVE_CLI, reason="nova/novacap console scripts not installed")
@pytest.mark.parametrize("closed", [0, 1, 2])
@pytest.mark.parametrize("daemon_closed", [False, True], ids=["caller", "daemon"])
def test_a_closed_stream_of_the_caller_or_the_daemon(
    tmp_path: Path, closed: int, daemon_closed: bool
) -> None:
    (tmp_path / "work.py").write_text(
        "import sys\nif sys.stdin: sys.stdin.read()\nopen('ran', 'a').write('x')\n"
    )
    with _short_home() as home:
        env = {**os.environ, "NOVAFABRIC_HOME": home}
        env.pop("NOVAFABRIC_CAPTURE_SOCKET", None)
        options = {"preexec_fn": lambda: os.close(closed)} if daemon_closed else {}
        daemon, _ = _start_daemon(env, tmp_path, **options)
        try:
            done = subprocess.run(
                ["novacap", sys.executable, "work.py"], env=env, cwd=str(tmp_path),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=60,
                preexec_fn=None if daemon_closed else lambda: os.close(closed),
            )
            assert done.returncode == 0
            assert daemon.poll() is None
        finally:
            _stop_daemon(daemon)
        assert (tmp_path / "ran").read_text() == "x"
