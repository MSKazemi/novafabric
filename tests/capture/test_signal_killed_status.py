"""A signal-killed workload is ``aborted``, and every reader that fails on ``failure`` fails on it."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.diagnose import verify
from novafabric.lineage._openlineage import _terminal_event_type
from novafabric.otel.genai_emitter import _RUN_FAILURES
from novafabric.science.fair_rocrate import _ACTION_STATUS
from novafabric.serve.routers import saved_views

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")


def _run(tmp_path: Path, script: str) -> dict[str, Any]:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        ["sh", "-c", script], timeout_s=30
    )
    return yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())


@posix
def test_signal_killed_workload_is_aborted(tmp_path: Path) -> None:
    manifest = _run(tmp_path, "kill -KILL $$")

    assert manifest["status"] == "aborted"
    assert manifest["exit_code"] == -9
    assert manifest["error"]["type"] == "KilledBySignal"


@posix
def test_workload_that_exits_137_itself_is_a_failure(tmp_path: Path) -> None:
    manifest = _run(tmp_path, "exit 137")

    assert manifest["status"] == "failure"
    assert manifest["error"]["type"] == "NonZeroExit"


def test_readers_treat_aborted_as_a_failed_run() -> None:
    # The readers that name statuses. The others compare with "success" (server and
    # analytics failed counts) or with the exit code (replay, evidence, reports),
    # and promote and assure do not read the run status.
    assert "aborted" in verify._FAILURE_STATUSES
    assert "success" not in verify._FAILURE_STATUSES
    assert _ACTION_STATUS["aborted"].endswith("FailedActionStatus")
    assert _ACTION_STATUS["failure"].endswith("FailedActionStatus")
    assert "aborted" in saved_views._STATUS_CHIPS
    assert "aborted" in _RUN_FAILURES
    assert _terminal_event_type({"status": "aborted", "exit_code": -9}) == "FAIL"
    assert _terminal_event_type({"status": "aborted"}) == "FAIL"
