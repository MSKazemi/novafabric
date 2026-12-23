"""A command recorded with a masked argument is not reported re-runnable.

``nova capture`` records ``pw.py --password X`` with the value masked. Re-running
that copy would pass the marker as the password and report ``diverged`` without
saying why. Every value here is synthetic.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._errors import CapsuleNotReplayableError
from novafabric.replay._replayability import (
    not_reexecutable_reason,
    require_reexecution_plan,
)

PW = "synthetic-pw-NOT-REAL"


@pytest.mark.parametrize(
    "command",
    [
        ["tool", "--password", "[REDACTED:secret-flag-value]"],
        ["tool", "--api-key=[REDACTED:secret-flag-value]"],
        ["sh", "-c", "tool --token [REDACTED:secret-flag-value]"],
        ["tool", "[REDACTED:github-token]"],
    ],
)
def test_a_masked_command_is_not_reexecutable(command: list[str]) -> None:
    manifest: dict[str, Any] = {"capture_mode": "cli-wrapper", "command": command}
    reason = not_reexecutable_reason(manifest)
    assert reason is not None and "redacted" in reason
    assert "framework" not in reason
    with pytest.raises(CapsuleNotReplayableError) as err:
        require_reexecution_plan(manifest, "mocked")
    assert err.value.guard == "argv_redacted"
    assert "redacted" in str(err.value)


def test_a_captured_password_run_is_refused_before_anything_is_spawned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = [sys.executable, "-c", "pass", "--password", PW]
    capsule = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=command).capsule_dir
    calls: list[Any] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError(f"replay spawned a process: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse)
    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="mocked"), base_dir=tmp_path / "replays"
    ).run()

    assert calls == []
    assert result.status == "aborted"
    assert result.error is not None
    assert result.error["type"] == "CapsuleNotReplayable"
    assert result.error["guard"] == "argv_redacted"
