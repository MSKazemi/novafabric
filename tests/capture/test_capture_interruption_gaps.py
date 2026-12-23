"""Ways a capture could end without a finished capsule, or leave its workload running."""
from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.env import capture_environment
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners import _local

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX signals and process groups")


def _manifest(capsule_dir: Path) -> dict[str, Any]:
    return yaml.safe_load((capsule_dir / "capsule.yaml").read_text())


def _only_capsule(runs: Path) -> Path:
    (capsule_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    return capsule_dir


def _wait_for_pid(pidfile: Path) -> int:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if pidfile.exists() and pidfile.read_text().endswith("\n"):
            return int(pidfile.read_text())
        time.sleep(0.05)
    raise AssertionError("the workload never wrote its pid")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@posix
@pytest.mark.parametrize("make", [Path.mkdir, os.mkfifo], ids=["directory", "fifo"])
def test_unhashable_lock_file_keeps_the_exit_code_and_finalises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Any
) -> None:
    make(tmp_path / "uv.lock")
    monkeypatch.chdir(tmp_path)

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        ["sh", "-c", "exit 7"], timeout_s=30
    )

    assert result.exit_code == 7
    assert _manifest(result.capsule_dir)["status"] == "failure"
    lock = yaml.safe_load((result.capsule_dir / "env.lock").read_text())
    assert lock["python"]["lock_file_hash"] is None
    assert lock["mode"] == "best-effort"


def test_readable_lock_file_is_still_hashed(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_bytes(b"version = 1\n")

    lock = capture_environment(created_at="2026-01-01T00:00:00Z", run_id="r", cwd=tmp_path)

    expected = "sha256:" + hashlib.sha256(b"version = 1\n").hexdigest()
    assert lock["python"]["lock_file_hash"] == expected


@posix
def test_sigquit_stops_the_workload_and_finalises(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    proc = subprocess.Popen(
        [sys.executable, "-c", "from novafabric.cli.main import app; app()",
         "capture", "--no-daemon", "-o", str(tmp_path / "runs"), "--",
         "sh", "-c", f"ulimit -c 0; echo $$ > {pidfile}; exec sleep 60"],
        cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        # A harness may start the tests with SIGQUIT ignored, which capture keeps.
        preexec_fn=lambda: signal.signal(signal.SIGQUIT, signal.SIG_DFL),
    )
    workload = None
    try:
        workload = _wait_for_pid(pidfile)
        proc.send_signal(signal.SIGQUIT)
        assert proc.wait(timeout=60) == 128 + signal.SIGQUIT
        assert not _alive(workload)
        assert _manifest(_only_capsule(tmp_path / "runs"))["status"] == "aborted"
    finally:
        proc.kill()
        if workload is not None and _alive(workload):
            os.kill(workload, signal.SIGKILL)


@posix
def test_output_reader_that_cannot_start_stops_the_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "pid"

    def no_thread(*_args: object, **_kwargs: object) -> None:
        _wait_for_pid(pidfile)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(_local._Drain, "__init__", no_thread)

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        ["sh", "-c", f"echo $$ > {pidfile}; exec sleep 60"], timeout_s=60
    )

    assert not _alive(int(pidfile.read_text()))
    assert result.runner_status == "killed"  # it did start: never "failed_setup"
    assert result.exit_code == -signal.SIGKILL
    manifest = _manifest(result.capsule_dir)
    assert manifest["status"] == "aborted"
    assert manifest["error"]["type"] != "WorkloadNotStarted"


@posix
def test_signal_after_the_last_check_still_finalises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervise = _local.LocalRunner._supervise

    def then_sigterm(*args: Any) -> Any:
        result = supervise(*args)
        signal.raise_signal(signal.SIGTERM)  # recorded by the handler, not yet acted on
        return result

    monkeypatch.setattr(_local.LocalRunner, "_supervise", staticmethod(then_sigterm))

    with pytest.raises(SystemExit) as stopped:
        CaptureOrchestrator(base_dir=tmp_path / "runs").run(["sh", "-c", "exit 0"])

    assert stopped.value.code == 128 + signal.SIGTERM
    assert _manifest(_only_capsule(tmp_path / "runs"))["status"] == "aborted"
