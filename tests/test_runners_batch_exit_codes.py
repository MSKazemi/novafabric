"""The Kubernetes and LSF runners report the workload's exit code, not 1 for every failure.

Both clusters are faked at ``subprocess.run``; no live cluster was used.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import KubernetesRunner, LSFRunner, RunnerJobResult, RunnerJobSpec


def _spec(tmp_path: Path, **options: object) -> RunnerJobSpec:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTEXIT0000000000000000", command=["false"], capsule_dir=capsule_dir,
        env={"PATH": "/usr/bin"}, runner_options={"poll_interval_s": 0, **options},
    )


def _done(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess([], returncode, stdout.encode(), b"")


def _run_kubernetes(tmp_path: Path, terminated: dict[str, Any] | None) -> RunnerJobResult:
    pods = {"items": [] if terminated is None else [{"status": {"containerStatuses": [
        {"name": "workload", "state": {"terminated": terminated}},
    ]}}]}

    def kubectl(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if "job" in argv and "get" in argv:
            return _done(json.dumps({"status": {"failed": 1}}))
        if "get" in argv and "pods" in argv:
            return _done(json.dumps(pods) if argv[-1] == "json" else "nova-pod\t")
        return _done()

    with patch("subprocess.run", side_effect=kubectl):
        return KubernetesRunner().run(_spec(tmp_path, image="busybox", namespace="ns"))


def test_kubernetes_reports_the_containers_exit_code(tmp_path: Path) -> None:
    result = _run_kubernetes(tmp_path, {"exitCode": 7, "reason": "Error"})

    assert result.exit_code == 7
    assert result.runner_status == "completed"


def test_kubernetes_out_of_memory_kill_is_reported_as_killed(tmp_path: Path) -> None:
    result = _run_kubernetes(tmp_path, {"exitCode": 137, "reason": "OOMKilled"})

    assert result.exit_code == 137
    assert result.runner_status == "killed"
    assert "OOMKilled" in (result.runner_error or "")


def test_kubernetes_without_a_pod_still_fails_with_1(tmp_path: Path) -> None:
    result = _run_kubernetes(tmp_path, None)

    assert result.exit_code == 1
    assert result.runner_status == "unknown"  # the 1 is a placeholder, and says so


@pytest.mark.parametrize(("answer", "expected"), [("7\n", 7), ("-\n", 1), ("", 1)])
def test_lsf_reports_the_jobs_exit_code(tmp_path: Path, answer: str, expected: int) -> None:
    def scheduler(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "bsub":
            return _done("Job <20> is submitted to default queue <normal>.\n")
        if "exit_code" in argv:
            return _done(answer)
        return _done("20  user1  EXIT  normal  headnode  exec01  nova-job  May 17 10:00\n")

    with patch("subprocess.run", side_effect=scheduler):
        result = LSFRunner().run(_spec(tmp_path))

    assert result.exit_code == expected
