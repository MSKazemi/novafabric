"""A signal ``nova capture`` was started with ignored is never forwarded.

``nohup nova capture -- python job.py &`` ignores SIGHUP so the run survives a
closed terminal. The local runner installed its forwarding handler over that
SIG_IGN, so the hang-up reached the workload's process group anyway and killed it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from novafabric.runners import _local

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

# argv: capsule dir, workload shell script, "ignore" or "default" for SIGHUP.
_DRIVER = textwrap.dedent(
    """
    import os, signal, sys
    from pathlib import Path
    from novafabric.runners import _local
    from novafabric.runners import LocalRunner, RunnerJobSpec
    _local.INTERRUPT_GRACE_S = 1.0
    if sys.argv[3] == "ignore":
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # what nohup does
    else:
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
    cap = Path(sys.argv[1]); cap.mkdir(parents=True, exist_ok=True)
    result = LocalRunner().run(RunnerJobSpec(
        run_id="01TESTRUNNER0000000000000000",
        command=["sh", "-c", sys.argv[2]],
        capsule_dir=cap,
        env={"PATH": os.environ["PATH"], "NOVAFABRIC_CAPSULE_DIR": str(cap)},
        timeout_s=120,
    ))
    sys.exit(result.exit_code)
    """
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _start(tmp_path: Path, workload: str, sighup: str) -> tuple[subprocess.Popen[bytes], int]:
    pidfile = tmp_path / "workload.pid"
    driver = subprocess.Popen(
        [sys.executable, "-c", _DRIVER, str(tmp_path / "cap"),
         workload.format(pid=pidfile), sighup],
    )
    deadline = time.monotonic() + 30
    while not (pidfile.exists() and pidfile.read_text().strip()):
        assert time.monotonic() < deadline, "workload never started"
        assert driver.poll() is None, "driver exited early"
        time.sleep(0.05)
    return driver, int(pidfile.read_text())


def _restore(saved: dict[int, object]) -> None:
    for sig, handler in saved.items():
        signal.signal(sig, handler)  # type: ignore[arg-type]


class TestHandlerInstallation:
    def test_an_ignored_sighup_stays_ignored_while_sigterm_is_still_forwarded(self) -> None:
        saved = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM)}
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        try:
            with _local._forward_termination():
                assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
                assert callable(signal.getsignal(signal.SIGTERM))
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
        finally:
            _restore(saved)

    def test_an_ignored_sigterm_stays_ignored_while_sighup_is_still_forwarded(self) -> None:
        saved = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM)}
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        try:
            with _local._forward_termination():
                assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
                assert callable(signal.getsignal(signal.SIGHUP))
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_DFL
        finally:
            _restore(saved)

    def test_with_both_ignored_nothing_is_installed_and_nothing_is_recorded(self) -> None:
        saved = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM)}
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            with _local._forward_termination() as target:
                assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
                assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
                os.kill(os.getpid(), signal.SIGHUP)  # ignored by the kernel
                assert target.received is None
        finally:
            _restore(saved)


class TestWorkloadUnderNohup:
    def test_a_hangup_to_a_nohup_capture_leaves_the_workload_running(
        self, tmp_path: Path
    ) -> None:
        driver, pid = _start(
            tmp_path, "echo $$ > {pid}; sleep 3; exit 7", sighup="ignore"
        )
        try:
            driver.send_signal(signal.SIGHUP)
            time.sleep(1.0)
            assert driver.poll() is None, "nova capture ended on an ignored SIGHUP"
            assert _alive(pid), "the ignored SIGHUP was forwarded to the workload"
            # The workload runs to its own end and its exit code is the result.
            assert driver.wait(timeout=30) == 7
        finally:
            if driver.poll() is None:
                driver.kill()
                driver.wait()

    def test_a_hangup_that_is_not_ignored_still_stops_the_workload(
        self, tmp_path: Path
    ) -> None:
        driver, pid = _start(tmp_path, "echo $$ > {pid}; exec sleep 60", sighup="default")
        try:
            driver.send_signal(signal.SIGHUP)
            assert driver.wait(timeout=30) == 128 + signal.SIGHUP
        finally:
            if driver.poll() is None:
                driver.kill()
                driver.wait()
        deadline = time.monotonic() + 10
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(pid), "the forwarded SIGHUP left the workload running"
