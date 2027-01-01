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


_GONE = b'Error from server (NotFound): jobs.batch "nova-01run" not found'


def _deleting_kubectl(*answers: str) -> tuple[Any, list[list[str]]]:
    """``get job`` answers in turn with ``running``, ``gone`` or ``succeeded``; the last repeats."""
    calls: list[list[str]] = []
    left = list(answers)

    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        if argv[1:3] == ["get", "job"]:
            answer = left.pop(0) if len(left) > 1 else left[0]
            if answer == "gone":
                return subprocess.CompletedProcess(argv, 1, b"", _GONE)
            status = {"succeeded": 1} if answer == "succeeded" else {"active": 1}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"status": status}).encode(), b"")
        if argv[1:3] == ["get", "pods"]:
            out = b'{"items": []}' if argv[-1] == "json" else b""
            return subprocess.CompletedProcess(argv, 0, out, b"")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    return fake, calls


def test_a_job_deleted_by_someone_else_is_killed_with_an_unknown_exit_code(
    tmp_path: Path,
) -> None:
    fake, calls = _deleting_kubectl("running", "gone")

    result = _run(tmp_path, fake)

    assert result.runner_status == "killed"
    assert result.exit_code == 1
    error = result.runner_error or ""
    assert "was deleted before it was seen to finish" in error
    assert "exit code is unknown" in error
    # The wait ends at the second NotFound in a row, not at the run's timeout.
    assert sum(argv[1:3] == ["get", "job"] for argv in calls) == 3


def test_one_not_found_answer_is_not_a_deleted_job(tmp_path: Path) -> None:
    fake, _ = _deleting_kubectl("running", "gone", "succeeded")

    result = _run(tmp_path, fake)

    assert result.runner_status == "completed"
    assert "was deleted" not in (result.runner_error or "")


def test_a_pod_log_longer_than_the_cap_is_cut_and_said_to_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.runners._kubernetes.OUTPUT_CAP_BYTES", 16)
    asked: list[list[str]] = []
    fake = _kubectl(job="succeeded", pods_json=_pods({"exitCode": 0}), log=b"x" * 100)

    def recording(argv: list[str], **kwargs: Any) -> Any:
        asked.append(argv)
        return fake(argv, **kwargs)

    result = _run(tmp_path, recording)

    [logs] = [argv for argv in asked if argv[1] == "logs"]
    assert logs[-1].startswith("--limit-bytes=")
    assert result.stdout.startswith(b"x" * 16 + b"\n[novafabric] ")
    assert result.runner_metadata["output_capture"] == "incomplete"
    assert result.runner_metadata["incomplete_streams"] == ["stdout"]


def test_a_cut_log_does_not_narrow_what_two_pods_left_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.runners._kubernetes.OUTPUT_CAP_BYTES", 16)
    fake = _kubectl(
        job="succeeded", pods_json=_pods({"exitCode": 0}),
        pod_line=b"pod-1\t\tpod-1 pod-2", log=b"x" * 100,
    )

    result = _run(tmp_path, fake)

    assert result.runner_metadata["output_capture"] == "incomplete"
    assert "incomplete_streams" not in result.runner_metadata  # both streams
