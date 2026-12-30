"""An interrupted ``nova capture`` still finalises its capsule (review capture-runners-03).

Ctrl-C or SIGTERM used to leave the capsule with no ``capsule.yaml``, no
redaction proof and — the part that matters — **no secret scan**: the raw
``model-calls.jsonl`` the workload had written stayed on disk unredacted. Once
the runner has stopped the workload, the orchestrator now finalises the capsule
on the normal path with ``status: aborted`` and then re-raises the original
interruption, so ``nova capture``'s exit code (130 / 128+signal) is unchanged.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners._types import (
    RunnerJobResult,
    RunnerJobSpec,
    attach_interrupted_result,
    interrupted_result,
)

SECRET = "sk-ant-api03-" + "Q" * 93  # an Anthropic-key shape the built-in scanner redacts


class _InterruptedRunner:
    """Writes a model call carrying a secret, then is 'interrupted' like LocalRunner is."""

    name = "local"
    description = "test double"

    def __init__(self, exc: BaseException, exit_code: int) -> None:
        self._exc = exc
        self._exit_code = exit_code

    def supports(self) -> tuple[bool, str]:
        return True, ""

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        record = {"model_call_id": "m1", "request": {"messages": [{"content": SECRET}]}}
        with (spec.capsule_dir / "model-calls.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
        attach_interrupted_result(self._exc, RunnerJobResult(
            exit_code=self._exit_code,
            runner_status="interrupted",
            stdout=b"partial output\n",
            runner_error="interrupted by SIGINT",
        ))
        raise self._exc


def _only_capsule(base: Path) -> Path:
    found = [d for d in base.iterdir() if d.is_dir() and not d.name.startswith(".")]
    assert len(found) == 1, found
    return found[0]


def test_the_result_rides_on_the_interruption_itself() -> None:
    exc = KeyboardInterrupt()
    assert interrupted_result(exc) is None
    result = RunnerJobResult(exit_code=130, runner_status="interrupted")
    attach_interrupted_result(exc, result)
    assert interrupted_result(exc) is result
    assert interrupted_result(ValueError()) is None


@pytest.mark.parametrize(
    ("exc", "exit_code"),
    [(KeyboardInterrupt(), 130), (SystemExit(143), 143)],
    ids=["ctrl-c", "sigterm"],
)
def test_an_interrupted_capture_is_finalised_then_re_raised(
    tmp_path: Path, exc: BaseException, exit_code: int
) -> None:
    base = tmp_path / "caps"
    orch = CaptureOrchestrator(base_dir=base, runner=_InterruptedRunner(exc, exit_code))
    with pytest.raises(type(exc)) as raised:
        orch.run(["agent.py"])
    assert raised.value is exc  # the very same interruption, not a substitute

    cap = _only_capsule(base)
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    assert manifest["status"] == "aborted"
    assert manifest["exit_code"] == exit_code
    assert manifest["error"]["type"] == "WorkloadInterrupted"
    assert (cap / "redaction-proof.json").is_file()
    assert SECRET not in (cap / "model-calls.jsonl").read_text()  # the scan ran
    assert (cap / "outputs" / "stdout.txt").read_bytes() == b"partial output\n"


def test_an_interruption_without_a_result_is_not_finalised(tmp_path: Path) -> None:
    """A runner that did not stop its workload attaches nothing; the capsule is not
    finalised over a workload that may still be writing into it."""

    class _Bare(_InterruptedRunner):
        def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
            raise KeyboardInterrupt

    base = tmp_path / "caps"
    with pytest.raises(KeyboardInterrupt):
        CaptureOrchestrator(base_dir=base, runner=_Bare(KeyboardInterrupt(), 130)).run(["x"])
    assert not (_only_capsule(base) / "capsule.yaml").exists()


# ------------------------------------------------------------- end to end

_DRIVER = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from novafabric.runners import _local
    from novafabric.capture.orchestrator import CaptureOrchestrator
    _local.INTERRUPT_GRACE_S = 2.0
    CaptureOrchestrator(base_dir=Path(sys.argv[1])).run(["sh", "-c", sys.argv[2]])
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_to_a_real_capture_leaves_a_finalised_aborted_capsule(tmp_path: Path) -> None:
    base, pidfile = tmp_path / "caps", tmp_path / "workload.pid"
    env: dict[str, Any] = {k: v for k, v in os.environ.items() if k != "NOVAFABRIC_CAPSULE_DIR"}
    driver = subprocess.Popen(
        [sys.executable, "-c", _DRIVER, str(base), f"echo $$ > {pidfile}; exec sleep 60"],
        env=env,
    )
    deadline = time.monotonic() + 60
    while not (pidfile.exists() and pidfile.read_text().strip()):
        assert time.monotonic() < deadline, "workload never started"
        assert driver.poll() is None, "driver exited early"
        time.sleep(0.05)
    driver.send_signal(signal.SIGTERM)
    assert driver.wait(timeout=60) == 128 + signal.SIGTERM

    manifest = yaml.safe_load((_only_capsule(base) / "capsule.yaml").read_text())
    assert manifest["status"] == "aborted"
    assert manifest["exit_code"] == 128 + signal.SIGTERM


# A signal that arrives after the workload exited, while its output is still being
# collected (a detached child holds the pipes, so collection waits), still
# interrupts the capture: the capsule is aborted, not a success. The driver sends
# the signal to itself as collection starts.
_COLLECT_DRIVER = textwrap.dedent(
    """
    import os, signal, sys
    from pathlib import Path
    from novafabric.runners import _local
    from novafabric.capture.orchestrator import CaptureOrchestrator
    _local.INTERRUPT_GRACE_S = 2.0
    signal.signal(signal.SIGINT, signal.default_int_handler)  # even if inherited ignored
    sig = getattr(signal, "SIG" + sys.argv[3])
    real_collect, fired = _local._collect, []

    def collect(*args, **kwargs):
        if not fired:
            fired.append(True)
            os.kill(os.getpid(), sig)  # the workload has exited; its pipes are still open
        return real_collect(*args, **kwargs)

    _local._collect = collect
    try:
        CaptureOrchestrator(base_dir=Path(sys.argv[1])).run(["sh", "-c", sys.argv[2]])
    except KeyboardInterrupt:
        sys.exit(130)  # as nova capture does
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize(("name", "exit_code"), [("TERM", 128 + signal.SIGTERM), ("INT", 130)])
def test_a_signal_while_the_output_is_collected_aborts_the_capture(
    tmp_path: Path, name: str, exit_code: int
) -> None:
    base, pidfile = tmp_path / "caps", tmp_path / "child.pid"
    env: dict[str, Any] = {k: v for k, v in os.environ.items() if k != "NOVAFABRIC_CAPSULE_DIR"}
    # The leader exits at once; its background child keeps stdout/stderr open.
    workload = f"sleep 60 & echo $! > {pidfile}; exit 0"
    driver = subprocess.Popen([sys.executable, "-c", _COLLECT_DRIVER, str(base), workload, name], env=env)
    try:
        assert driver.wait(timeout=60) == exit_code
        manifest = yaml.safe_load((_only_capsule(base) / "capsule.yaml").read_text())
        assert manifest["status"] == "aborted"
        assert manifest["exit_code"] == exit_code
        assert _gone(int(pidfile.read_text()), within=10), "the background child kept running"
    finally:
        if driver.poll() is None:
            driver.kill()
            driver.wait()
        if pidfile.is_file() and pidfile.read_text().strip():
            try:  # never leak the child when an assertion failed
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def _gone(pid: int, within: float) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(143)], ids=["ctrl-c", "sigterm"])
def test_an_interrupted_container_capture_says_output_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    """``docker`` and ``kubernetes`` store no output when interrupted; the CLI says so."""
    from typer.testing import CliRunner

    from novafabric.cli.main import app
    from novafabric.runners._types import interrupted_job_result

    def interrupted(self: CaptureOrchestrator, *args: object, **kwargs: object) -> None:
        attach_interrupted_result(exc, interrupted_job_result(exc, runner_metadata={
            "output_capture": "incomplete", "incomplete_streams": ["stdout", "stderr"],
        }))
        raise exc

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(CaptureOrchestrator, "run", interrupted)

    done = CliRunner().invoke(
        app, ["capture", "--output-dir", str(tmp_path / "runs"), "true"]
    )

    assert "Output is incomplete: part of the command's stdout and stderr" in " ".join(
        done.output.split()
    )
