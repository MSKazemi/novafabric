"""Different causes of a failed Kubernetes run read differently, and none of them as success.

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

FORBIDDEN = b'Error from server (Forbidden): pods is forbidden: User "x" cannot list'
NO_POD = b"error: error executing jsonpath: array index out of bounds: index 0, length 0"


class _Kubectl:
    """A fake ``kubectl``. ``pods`` answers both pod queries; ``None`` means forbidden."""

    def __init__(
        self,
        *,
        job: dict[str, int] | None,
        pods: dict[str, Any] | None = None,
        pod_line: bytes = b"pod-1\t\tpod-1",
        final_lookup_stderr: bytes = b"",
    ) -> None:
        self.job = job
        self.pods = pods
        self.pod_line = pod_line
        self.final_lookup_stderr = final_lookup_stderr
        self.manifest: dict[str, Any] = {}

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        def done(code: int, out: bytes = b"", err: bytes = b"") -> Any:
            return subprocess.CompletedProcess(argv, code, out, err)

        if argv[1] == "apply":
            self.manifest = json.loads(kwargs["input"])
        elif argv[1:3] == ["get", "job"]:
            if self.job is None:
                return done(1, err=b"Error from server (Forbidden): jobs.batch is forbidden")
            return done(0, json.dumps({"status": self.job}).encode())
        elif argv[1:3] == ["get", "pods"]:
            if argv[-1] == "name":
                if self.pods is None:
                    return done(1, err=FORBIDDEN)
                return done(0, b"pod/pod-1\n" * len(self.pods["items"]))
            if argv[-1] == "json":
                if self.pods is None:
                    return done(1, err=FORBIDDEN)
                return done(0, json.dumps(self.pods).encode())
            if self.final_lookup_stderr:
                return done(1, err=self.final_lookup_stderr)
            return done(0, self.pod_line)
        return done(0)


def _spec(tmp_path: Path, *, env: dict[str, str] | None = None, **options: Any) -> RunnerJobSpec:
    return RunnerJobSpec(
        run_id="01RUN", command=["agent"], capsule_dir=tmp_path, env=env or {},
        timeout_s=30.0,
        runner_options={"image": "img", "namespace": "ns", "poll_interval_s": 1.0, **options},
    )


def _run(tmp_path: Path, fake: _Kubectl, **options: Any) -> RunnerJobResult:
    clock = {"now": 0.0}

    def sleep(*_: object) -> None:
        clock["now"] += 10.0

    with (
        patch("subprocess.run", side_effect=fake),
        patch("time.monotonic", side_effect=lambda: clock["now"]),
        patch("novafabric.runners._kubernetes.jittered_sleep", side_effect=sleep),
    ):
        return KubernetesRunner().run(_spec(tmp_path, **options))


def _terminated(**end: Any) -> dict[str, Any]:
    return {"items": [{"status": {
        "containerStatuses": [{"name": "workload", "state": {"terminated": end}}]
    }}]}


@pytest.mark.parametrize("reason", ["StartError", "ContainerCannotRun"])
def test_a_command_the_image_cannot_start_is_not_a_workload_failure(
    tmp_path: Path, reason: str
) -> None:
    fake = _Kubectl(job={"failed": 1}, pods=_terminated(
        exitCode=128, reason=reason, message='exec: "agent": executable file not found'
    ))

    result = _run(tmp_path, fake)

    assert result.runner_status == "failed_setup"
    assert result.exit_code == 127
    assert reason in (result.runner_error or "")
    assert "executable file not found" in (result.runner_error or "")


def test_a_job_status_that_was_never_read_is_not_called_an_unfinished_workload(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, _Kubectl(job=None, pods={"items": []}, pod_line=b""))

    assert result.runner_status == "timeout"
    error = result.runner_error or ""
    assert "never read" in error
    assert "did not complete" not in error
    assert "Forbidden" in error


def test_a_job_that_never_had_a_pod_says_so(tmp_path: Path) -> None:
    fake = _Kubectl(job={}, pods={"items": []}, final_lookup_stderr=NO_POD)

    result = _run(tmp_path, fake)

    assert result.runner_status == "timeout"
    assert "the job had no pod" in (result.runner_error or "")
    assert result.runner_metadata["capsule_sync_error"] == "the workload pod was not found"


def test_a_pending_pod_without_a_container_status_is_not_called_no_pod(
    tmp_path: Path,
) -> None:
    # The jsonpath query fails on such a pod the same way it does on an empty list.
    fake = _Kubectl(
        job={}, pods={"items": [{"status": {"phase": "Pending"}}]}, final_lookup_stderr=NO_POD
    )

    result = _run(tmp_path, fake)

    assert result.runner_status == "timeout"
    assert "the job had no pod" not in (result.runner_error or "")


def test_a_forbidden_pod_lookup_is_not_reported_as_a_missing_pod(tmp_path: Path) -> None:
    fake = _Kubectl(job={"succeeded": 1}, final_lookup_stderr=FORBIDDEN)

    result = _run(tmp_path, fake)

    assert result.runner_status == "completed"
    error = result.runner_metadata["capsule_sync_error"]
    assert "could not be looked up" in error
    assert "Forbidden" in error
    assert "not found" not in error
    assert b"the workload's output was not captured" in result.stderr
    assert "the job had no pod" not in (result.runner_error or "")


def test_output_read_from_one_of_several_pods_is_marked_incomplete(tmp_path: Path) -> None:
    fake = _Kubectl(job={"succeeded": 1}, pod_line=b"pod-1\t\tpod-1 pod-2")

    result = _run(tmp_path, fake)

    assert result.runner_metadata["pods_seen"] == 2
    assert result.runner_metadata["output_capture"] == "incomplete"
    assert b"the job had 2 pods" in result.stderr


def test_one_pod_is_not_flagged(tmp_path: Path) -> None:
    result = _run(tmp_path, _Kubectl(job={"succeeded": 1}))

    assert "pods_seen" not in result.runner_metadata
    assert "output_capture" not in result.runner_metadata


def test_the_default_manifest_is_unchanged(tmp_path: Path) -> None:
    fake = _Kubectl(job={"succeeded": 1})

    _run(tmp_path, fake)

    pod = fake.manifest["spec"]["template"]["spec"]
    assert "securityContext" not in pod
    assert pod["containers"][0]["securityContext"]["runAsNonRoot"] is False


def test_the_restricted_profile_asks_for_a_non_root_pod_with_no_capabilities(
    tmp_path: Path,
) -> None:
    fake = _Kubectl(job={"succeeded": 1})

    _run(tmp_path, fake, security_profile="restricted")

    pod = fake.manifest["spec"]["template"]["spec"]
    assert pod["securityContext"] == {
        "runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["containers"][0]["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "privileged": False,
        "readOnlyRootFilesystem": False,
        "runAsNonRoot": True,
        "capabilities": {"drop": ["ALL"]},
    }
    # No fixed user id: OpenShift assigns one from the namespace's range.
    assert "runAsUser" not in json.dumps(pod)


@pytest.mark.parametrize("value", ["privileged", "", 1])
def test_an_unknown_security_profile_is_refused_before_anything_is_submitted(
    tmp_path: Path, value: Any
) -> None:
    fake = _Kubectl(job={"succeeded": 1})

    result = _run(tmp_path, fake, security_profile=value)

    assert result.runner_status == "failed_setup"
    assert "security_profile" in (result.runner_error or "")
    assert fake.manifest == {}


def test_no_credential_of_the_submitting_shell_is_written_into_the_job(tmp_path: Path) -> None:
    value = "not-" + "a-real-credential-value"
    env = {
        "NOVAFABRIC_SERVER_TOKEN": value, "NOVAFABRIC_POSTGRES_DSN": value,
        "NOVAFABRIC_API_KEY": value, "OPENAI_API_KEY": value, "HOME": "/home/x",
    }
    fake = _Kubectl(job={"succeeded": 1})

    _run(tmp_path, fake, env=env)

    assert fake.manifest
    assert value not in json.dumps(fake.manifest)


def test_the_capsule_of_a_command_that_could_not_start_says_it_never_ran(
    tmp_path: Path,
) -> None:
    fake = _Kubectl(job={"failed": 1}, pods=_terminated(exitCode=128, reason="StartError"))

    client = SimpleNamespace(run=fake, TimeoutExpired=subprocess.TimeoutExpired)
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs", runner=KubernetesRunner())
    with patch("novafabric.runners._kubernetes.subprocess", client):
        captured = orch.run(
            command=["agent"],
            runner_options={"image": "img", "namespace": "ns", "poll_interval_s": 0.01},
        )

    manifest = yaml.safe_load((captured.capsule_dir / "capsule.yaml").read_text())
    assert manifest["status"] == "failure"
    assert manifest["error"]["type"] == "WorkloadNotStarted"
    assert "StartError" in manifest["error"]["message"]
