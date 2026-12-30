"""Different causes of a failed Kubernetes run read differently, and none of them as success.

``kubectl`` is faked at ``subprocess.run``; no live cluster was used.
"""
from __future__ import annotations

import json
import re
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
# What kubectl 1.37.1 prints for the pod query on an empty list: the cause comes
# first, and more than 300 characters of debugging text follow it.
NO_POD = (
    b'error: error executing jsonpath "{.items[0].metadata.name}{\\"\\\\t\\"}'
    b'{.items[0].status.containerStatuses[0].imageID}{\\"\\\\t\\"}{.items[*].metadata.name}": '
    b'Error executing template: array index out of bounds: index 0, length 0. '
    b'Printing more information for debugging the template:\n\ttemplate was:\n\t\t'
    b'{.items[0].metadata.name}{"\\t"}{.items[0].status.containerStatuses[0].imageID}'
    b'{"\\t"}{.items[*].metadata.name}\n'
    b'\tobject given to jsonpath engine was:\n\t\tmap[string]interface {}{"apiVersion":"v1", '
    b'"items":[]interface {}{}, "kind":"List", '
    b'"metadata":map[string]interface {}{"resourceVersion":""}}\n\n\n'
)
# Longer than the 300 characters of a pod message that are kept.
TOKEN = "tok-" + "A" * 40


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


def _spec(
    tmp_path: Path, *, env: dict[str, str] | None = None, timeout_s: float = 30.0, **options: Any
) -> RunnerJobSpec:
    return RunnerJobSpec(
        run_id="01RUN", command=["agent"], capsule_dir=tmp_path, env=env or {},
        timeout_s=timeout_s,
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


def test_a_value_crossing_the_length_limit_of_a_start_error_is_not_stored_in_part(
    tmp_path: Path,
) -> None:
    fake = _Kubectl(job={"failed": 1}, pods=_terminated(
        exitCode=128, reason="StartError", message="x" * 280 + TOKEN + " rejected"
    ))

    result = _run(tmp_path, fake, extra_env={"API_TOKEN": TOKEN})

    error = result.runner_error or ""
    assert "StartError" in error
    assert "x" * 280 in error
    assert "tok-" not in error


def test_a_value_quoted_in_a_waiting_message_is_masked(tmp_path: Path) -> None:
    waiting = {"reason": "ImagePullBackOff", "message": "x" * 280 + TOKEN + " rejected"}
    fake = _Kubectl(job={}, pods={"items": [{"status": {
        "containerStatuses": [{"name": "workload", "state": {"waiting": waiting}}]
    }}]})

    result = _run(tmp_path, fake, extra_env={"API_TOKEN": TOKEN})

    error = result.runner_error or ""
    assert "ImagePullBackOff" in error
    assert "x" * 280 in error
    assert "tok-" not in error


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


def test_a_mistyped_option_is_refused_before_anything_is_submitted(tmp_path: Path) -> None:
    fake = _Kubectl(job={"succeeded": 1})

    result = _run(tmp_path, fake, security_profil="restricted")

    assert result.runner_status == "failed_setup"
    assert result.exit_code == 127
    assert "security_profil" in (result.runner_error or "")
    assert fake.manifest == {}


def test_every_documented_option_is_accepted(tmp_path: Path) -> None:
    guide = Path(__file__).parents[1] / "docs" / "operator-guide.md"
    table = guide.read_text().split("**All `runner_options` for KubernetesRunner:**")[1]
    documented = re.findall(r"^\| `([a-z_]+)`", table.split("\n\n")[1], re.MULTILINE)
    values = {
        "image": "img", "namespace": "ns", "service_account": "sa",
        "node_selector": "disk=ssd", "resources": '{"limits": {"memory": "1Gi"}}',
        "poll_interval_s": 1.0, "extra_env": "A=b", "security_profile": "restricted",
        "secret_env": "KEY=secret:key",
    }
    assert sorted(documented) == sorted(values)

    result = _run(tmp_path, _Kubectl(job={"succeeded": 1}), **values)

    assert result.runner_status == "completed", result.runner_error


@pytest.mark.parametrize(
    ("options", "recorded"), [({}, "unset"), ({"security_profile": "restricted"}, "restricted")]
)
def test_the_security_profile_is_recorded(
    tmp_path: Path, options: dict[str, str], recorded: str
) -> None:
    result = _run(tmp_path, _Kubectl(job={"succeeded": 1}), **options)

    assert result.runner_metadata["security_profile"] == recorded


class _LeakyKubectl(_Kubectl):
    """A ``kubectl`` whose named verbs fail with a text that quotes ``TOKEN``.

    The value starts more than 300 characters before the end of the text, so cutting
    first would keep the end of it.
    """

    ERROR = b"error: object given to jsonpath engine was: value:%s %s" % (
        TOKEN.encode(), b"y" * 270
    )

    def __init__(self, *failing: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.failing = failing

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        verb = " ".join(argv[1:3]) if argv[1] == "get" else argv[1]
        if argv[1:3] == ["get", "pods"]:
            verb = "get pods " + ("jsonpath" if argv[-1].startswith("jsonpath") else argv[-1])
        if verb in self.failing:
            return subprocess.CompletedProcess(argv, 1, b"", self.ERROR)
        return super().__call__(argv, **kwargs)


@pytest.mark.parametrize(
    ("failing", "job", "pods"),
    [
        (("get pods jsonpath",), {"succeeded": 1}, {"items": []}),
        (("logs", "cp", "delete"), {"succeeded": 1}, {"items": []}),
        (("get job", "delete"), {}, {"items": []}),
        (("get pods json",), {}, {"items": []}),
    ],
    ids=["lookup", "logs-cp-delete", "poll", "waiting"],
)
def test_a_value_quoted_in_a_kubectl_error_is_masked_before_the_cut(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    failing: tuple[str, ...],
    job: dict[str, int],
    pods: dict[str, Any],
) -> None:
    fake = _LeakyKubectl(*failing, job=job, pods=pods)

    result = _run(tmp_path, fake, extra_env={"API_TOKEN": TOKEN})

    said = "\n".join([
        result.runner_error or "", result.stderr.decode(), repr(result.runner_metadata),
        caplog.text,
    ])
    assert "y" * 200 in said  # the error did reach what is kept
    assert "AAAAAAAA" not in said


def _calls(tmp_path: Path, fake: _Kubectl) -> list[list[str]]:
    seen: list[list[str]] = []

    def recording(argv: list[str], **kwargs: Any) -> Any:
        seen.append(argv)
        return fake(argv, **kwargs)

    _run(tmp_path, recording)  # type: ignore[arg-type]
    return seen


def test_output_and_capsule_are_read_from_the_workload_container(tmp_path: Path) -> None:
    """A cluster may add containers to the pod (a service mesh, a secrets agent)."""
    calls = _calls(tmp_path, _Kubectl(job={"succeeded": 1}))

    for verb in ("logs", "cp"):
        (argv,) = [c for c in calls if c[1] == verb]
        assert argv[argv.index("-c") + 1] == "workload", argv
    (lookup,) = [c for c in calls if c[-1].startswith("jsonpath")]
    assert 'containerStatuses[?(@.name=="workload")].imageID' in lookup[-1]
    assert "containerStatuses[0]" not in lookup[-1]


def _sidecar_stuck(reason: str = "CreateContainerConfigError") -> dict[str, Any]:
    return {"items": [{"status": {"containerStatuses": [
        {"name": "added-proxy", "state": {"waiting": {"reason": reason, "message": "no key"}}},
        {"name": "workload", "state": {"running": {}}},
    ]}}]}


def test_another_container_that_cannot_start_is_not_blamed_on_the_workload(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, _Kubectl(job={}, pods=_sidecar_stuck()), timeout_s=120.0)

    # The workload is running: the wait goes on to its own end, past the 30 s of a stuck pod.
    assert result.runner_status == "timeout"
    error = result.runner_error or ""
    assert "the workload container cannot start" not in error
    assert "last waiting on CreateContainerConfigError in container added-proxy (no key)" in error


def test_an_init_container_that_cannot_start_still_ends_the_run(tmp_path: Path) -> None:
    pods = {"items": [{"status": {"initContainerStatuses": [
        {"name": "setup", "state": {"waiting": {"reason": "CreateContainerConfigError"}}},
    ]}}]}

    result = _run(tmp_path, _Kubectl(job={}, pods=pods), timeout_s=120.0)

    assert result.runner_status == "failed_setup"
    assert "CreateContainerConfigError" in (result.runner_error or "")
