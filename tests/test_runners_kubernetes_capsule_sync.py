"""A failed ``kubectl cp`` is reported, not passed off as a synced capsule."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import KubernetesRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

COMPLETED_POD = (
    b"error: cannot exec into a container in a completed pod; current phase is Succeeded\n"
)


def _run(tmp_path: Path, cp: Any, pods: bytes = b"pod-1") -> RunnerJobResult:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[1] == "cp":
            if isinstance(cp, BaseException):
                raise cp
            return subprocess.CompletedProcess(argv, cp[0], b"", cp[1])
        out = b""
        if argv[1:3] == ["get", "job"]:
            out = b'{"status": {"succeeded": 1}}'
        elif argv[1:3] == ["get", "pods"]:
            out = pods
        return subprocess.CompletedProcess(argv, 0, out, b"")

    with patch("subprocess.run", side_effect=fake):
        return KubernetesRunner().run(RunnerJobSpec(
            run_id="01RUN", command=["true"], capsule_dir=tmp_path, env={},
            runner_options={"image": "img", "namespace": "ns"},
        ))


@pytest.mark.parametrize(
    ("cp", "reason"),
    [
        ((1, COMPLETED_POD), "completed pod"),
        ((3, b""), "exit 3"),
        (subprocess.TimeoutExpired("kubectl", 120), "TimeoutExpired"),
        (OSError("no kubectl"), "no kubectl"),
    ],
    ids=["completed-pod", "silent-exit", "timeout", "oserror"],
)
def test_failed_copy_back_is_flagged(tmp_path: Path, cp: Any, reason: str) -> None:
    result = _run(tmp_path, cp)

    assert result.exit_code == 0  # the workload's own outcome stands
    assert result.runner_metadata["capsule_sync"] == "failed"
    assert reason in result.runner_metadata["capsule_sync_error"]
    assert b"[novafabric] WARNING: the in-pod capsule was not copied back" in result.stderr
    assert reason.encode() in result.stderr


def test_missing_pod_is_flagged(tmp_path: Path) -> None:
    result = _run(tmp_path, (0, b""), pods=b"")

    assert result.runner_metadata["capsule_sync"] == "failed"
    assert b"not copied back" in result.stderr


def test_successful_copy_back_is_not_flagged(tmp_path: Path) -> None:
    result = _run(tmp_path, (0, b""))

    assert "capsule_sync" not in result.runner_metadata
    assert b"not copied back" not in result.stderr
