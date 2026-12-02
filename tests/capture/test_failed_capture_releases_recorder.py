"""A capture that raises part way releases its process-wide recorder (#273).

``CaptureOrchestrator.run`` installs its ``EventRecorder`` as the process
singleton and used to clear it only at the end of a normal run. A run that
raised in between -- the runner failed, the disk filled while the capsule was
written, an interruption arrived before the workload stopped -- left the
finished run's recorder installed, so the next in-process capture (or test)
filed its events into a dead capsule. ``run`` now executes inside
``process_recorder_scope``, which releases the recorder on every exit path.

The autouse fixture in ``tests/conftest.py`` resets the singleton between tests,
so each assertion here runs inside the test, right after the failed run.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import capsule as capsule_mod
from novafabric.capture.event_recorder import (
    EventRecorder,
    get_process_recorder,
    install_process_recorder,
    process_recorder_scope,
    set_current_recorder,
)
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

_OK_WORKLOAD = [sys.executable, "-c", "print('ok')"]


class _FailingRunner:
    name = "local"
    description = "test double"

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc
        self.seen: EventRecorder | None = None

    def supports(self) -> tuple[bool, str]:
        return True, ""

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        self.seen = get_process_recorder()  # the run's recorder is installed here
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [RuntimeError("runner broke"), KeyboardInterrupt()],
    ids=["runner-error", "interrupt-before-the-workload-stopped"],
)
def test_a_runner_that_raises_releases_the_recorder(
    tmp_path: Path, exc: BaseException
) -> None:
    runner = _FailingRunner(exc)
    with pytest.raises(type(exc)):
        CaptureOrchestrator(base_dir=tmp_path / "runs", runner=runner).run(["true"])
    assert runner.seen is not None  # it was installed during the run
    assert get_process_recorder() is None  # and released when run() raised


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX rename semantics")
def test_a_full_disk_during_finalization_releases_the_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = capsule_mod.replace_capsule_file

    def replace(root: Path, rel: Any, data: Any, **kwargs: Any) -> None:
        if str(rel) == "env.lock":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(root, rel, data, **kwargs)

    monkeypatch.setattr(capsule_mod, "replace_capsule_file", replace)
    with pytest.raises(OSError) as raised:
        CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    assert raised.value.errno == errno.ENOSPC
    assert get_process_recorder() is None


def test_a_finished_capture_still_releases_the_recorder(tmp_path: Path) -> None:
    CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    assert get_process_recorder() is None


def test_the_scope_releases_on_an_exception(tmp_path: Path) -> None:
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r", capsule_id="r")
    with pytest.raises(ValueError), process_recorder_scope():
        install_process_recorder(recorder)
        assert get_process_recorder() is recorder
        raise ValueError("boom")
    assert get_process_recorder() is None


def test_the_scope_leaves_a_recorder_another_capture_installed(tmp_path: Path) -> None:
    ours = EventRecorder(capsule_dir=tmp_path, run_id="a", capsule_id="a")
    theirs = EventRecorder(capsule_dir=tmp_path, run_id="b", capsule_id="b")
    with process_recorder_scope():
        install_process_recorder(ours)
        set_current_recorder(theirs)  # another capture started meanwhile
    assert get_process_recorder() is theirs


def test_install_outside_a_scope_is_a_plain_set(tmp_path: Path) -> None:
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r", capsule_id="r")
    install_process_recorder(recorder)
    assert get_process_recorder() is recorder  # the caller clears it (conftest does)
