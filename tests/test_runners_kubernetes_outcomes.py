"""A Kubernetes run says what it could not learn about how the workload ended.

``kubectl`` is faked at ``subprocess.run``; no live cluster was used.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners import KubernetesRunner, RunnerJobResult, RunnerJobSpec


def _pods(
    terminated: dict[str, Any] | None, *, pod_reason: str | None = None
) -> bytes:
    status: dict[str, Any] = {}
    if pod_reason:
        status["reason"] = pod_reason
    if terminated is not None:
        status["containerStatuses"] = [{"name": "workload", "state": {"terminated": terminated}}]
    return json.dumps({"items": [{"status": status}]}).encode()


def _kubectl(
    *, job: str, pods_json: bytes, pod_line: bytes = b"pod-1\t", log: bytes = b""
) -> Any:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        out = b""
        if argv[1:3] == ["get", "job"]:
            out = json.dumps({"status": {job: 1}}).encode()
        elif argv[1:3] == ["get", "pods"]:
            out = pods_json if argv[-1] == "json" else pod_line
        elif argv[1] == "logs":
            out = log
        return subprocess.CompletedProcess(argv, 0, out, b"")

    return fake


def _run(tmp_path: Path, fake: Any) -> RunnerJobResult:
    with patch("subprocess.run", side_effect=fake):
        return KubernetesRunner().run(RunnerJobSpec(
            run_id="01RUN", command=["true"], capsule_dir=tmp_path, env={},
            runner_options={"image": "img", "namespace": "ns", "poll_interval_s": 0.01},
        ))


@pytest.mark.parametrize(
    "pods_json",
    [
        # deleted or replaced after a node drain: nothing left to ask
        b'{"items": []}',
        # the kubelet's placeholder for a container it can no longer find
        _pods({"exitCode": 137, "reason": "ContainerStatusUnknown"}),
        # the Job failed although the container did not (a sidecar, a deadline)
        _pods({"exitCode": 0, "reason": "Completed"}),
        _pods(None),
        b"<html>proxy error</html>",
        b"\xff\xfe",
    ],
    ids=["pod-gone", "status-unknown", "container-exit-0", "no-status", "not-json", "bytes"],
)
def test_a_failed_job_whose_pod_cannot_say_how_is_unknown(
    tmp_path: Path, pods_json: bytes
) -> None:
    result = _run(tmp_path, _kubectl(job="failed", pods_json=pods_json))

    assert result.runner_status == "unknown"
    assert result.exit_code == 1
    assert "placeholder" in (result.runner_error or "")


@pytest.mark.parametrize(
    "terminated",
    [{"exitCode": 137, "reason": "Error"}, {"exitCode": 2, "reason": "Error"}],
)
def test_an_evicted_pod_is_reported_as_evicted(
    tmp_path: Path, terminated: dict[str, Any]
) -> None:
    result = _run(tmp_path, _kubectl(
        job="failed", pods_json=_pods(terminated, pod_reason="Evicted")
    ))

    assert result.runner_status == "killed"
    assert result.exit_code == terminated["exitCode"]
    assert "Evicted" in (result.runner_error or "")


def test_the_pod_is_asked_before_the_job_is_deleted(tmp_path: Path) -> None:
    """Deleting the Job deletes its pod, and with it the only record of the exit code."""
    calls: list[str] = []
    answer = _kubectl(job="failed", pods_json=_pods({"exitCode": 7, "reason": "Error"}))
    gone = _kubectl(job="failed", pods_json=b'{"items": []}')

    def cluster(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv[1])
        reply: subprocess.CompletedProcess[bytes] = (
            gone if "delete" in calls else answer
        )(argv, **kwargs)
        return reply

    result = _run(tmp_path, cluster)

    assert (result.runner_status, result.exit_code) == ("completed", 7)
    assert calls[-1] == "delete"


def test_corrupt_pod_lookup_output_does_not_lose_the_run(tmp_path: Path) -> None:
    """Bytes that are not UTF-8 raised out of the runner, so no capsule was finished."""
    result = _run(tmp_path, _kubectl(job="succeeded", pods_json=b"", pod_line=b"pod-1\t\xff"))

    assert result.runner_status == "completed", result.runner_error
    assert result.exit_code == 0


def test_the_workload_log_is_kept_byte_for_byte(tmp_path: Path) -> None:
    log = b"ok\n\x00\xff\xfe half a li"

    result = _run(tmp_path, _kubectl(job="succeeded", pods_json=b"", log=log))

    assert result.stdout == log


def test_the_warning_does_not_pass_the_environment_lock_off_as_the_pods(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, _kubectl(job="succeeded", pods_json=b""))

    assert b"env.lock describes the machine that ran nova, not the pod" in result.stderr
    assert b"environment lock are still captured" not in result.stderr


def test_the_capsule_does_not_state_an_exit_code_nobody_saw(tmp_path: Path) -> None:
    client = SimpleNamespace(
        run=_kubectl(job="failed", pods_json=b'{"items": []}'),
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs", runner=KubernetesRunner())
    with patch("novafabric.runners._kubernetes.subprocess", client):
        result = orch.run(command=["true"], runner_options={"image": "img", "namespace": "ns"})

    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    assert result.exit_code == 1
    assert manifest["status"] == "aborted"
    assert manifest["error"]["type"] == "OutcomeUnknown"
    assert "placeholder" in manifest["error"]["message"]
