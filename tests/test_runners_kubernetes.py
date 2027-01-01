"""Unit tests for the KubernetesRunner (ADR-0025 Runners.3).

Mocks subprocess.run so they pass without a kubectl binary or a
cluster. Live-cluster integration tests are out of scope for CI.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from novafabric.runners import KubernetesRunner, RunnerJobSpec, RunnerSpec
from novafabric.runners._kubernetes import _build_job_manifest


def _spec(
    tmp_path: Path, command: list[str], **kwargs: object
) -> RunnerJobSpec:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTK8S00000000000000000",
        command=command,
        capsule_dir=capsule_dir,
        env={
            "NOVAFABRIC_CAPSULE_DIR": str(capsule_dir),
            "NOVAFABRIC_SPAN_ID": "0" * 16,
            "PATH": "/usr/bin",
        },
        **kwargs,  # type: ignore[arg-type]
    )


class TestKubernetesRunnerProtocol:
    def test_satisfies_runner_spec(self) -> None:
        runner: RunnerSpec = KubernetesRunner()
        assert runner.name == "kubernetes"
        assert "Kubernetes" in runner.description or "kubernetes" in runner.description.lower()


class TestKubernetesRunnerSupports:
    def test_returns_false_when_kubectl_not_on_path(self) -> None:
        with patch("shutil.which", return_value=None):
            ok, why = KubernetesRunner().supports()
        assert ok is False
        assert "not found" in why

    def test_returns_false_when_cluster_unreachable(self) -> None:
        client_ok = subprocess.CompletedProcess([], 0, b"{}", b"")
        cluster_fail = subprocess.CompletedProcess(
            [], 1, b"", b"Unable to connect to the server\n",
        )
        with patch("shutil.which", return_value="/usr/local/bin/kubectl"), \
             patch("subprocess.run", side_effect=[client_ok, cluster_fail]):
            ok, why = KubernetesRunner().supports()
        assert ok is False
        assert "cluster" in why.lower() or "kubeconfig" in why.lower()

    def test_returns_true_when_cluster_reachable(self) -> None:
        client_ok = subprocess.CompletedProcess([], 0, b"{}", b"")
        cluster_ok = subprocess.CompletedProcess(
            [], 0, b"Kubernetes control plane is running at https://...\n", b"",
        )
        with patch("shutil.which", return_value="/usr/local/bin/kubectl"), \
             patch("subprocess.run", side_effect=[client_ok, cluster_ok]):
            ok, why = KubernetesRunner().supports()
        assert ok is True
        assert why == ""


class TestKubernetesRunnerErrorPaths:
    def test_missing_image_returns_failed_setup(self, tmp_path: Path) -> None:
        result = KubernetesRunner().run(_spec(
            tmp_path, ["python"], runner_options={"namespace": "default"},
        ))
        assert result.exit_code == 127
        assert result.runner_status == "failed_setup"
        assert "image" in (result.runner_error or "").lower()

    def test_missing_namespace_returns_failed_setup(self, tmp_path: Path) -> None:
        result = KubernetesRunner().run(_spec(
            tmp_path, ["python"], runner_options={"image": "x"},
        ))
        assert result.exit_code == 127
        assert result.runner_status == "failed_setup"
        assert "namespace" in (result.runner_error or "").lower()

    def test_apply_failure_returns_failed_setup(self, tmp_path: Path) -> None:
        apply_fail = subprocess.CompletedProcess(
            [], 1, b"", b"the namespace doesn't exist\n",
        )
        with patch("subprocess.run", return_value=apply_fail):
            result = KubernetesRunner().run(_spec(
                tmp_path, ["python", "x"],
                runner_options={"image": "myorg/img", "namespace": "ns"},
            ))
        assert result.runner_status == "failed_setup"
        assert result.exit_code == 125


class TestKubernetesRunnerSuccessPath:
    def test_completed_job_returns_completed(self, tmp_path: Path) -> None:
        apply_ok = subprocess.CompletedProcess([], 0, b"job/x created\n", b"")
        # Job status: succeeded.
        job_status = subprocess.CompletedProcess(
            [], 0,
            json.dumps({"status": {"succeeded": 1}}).encode(),
            b"",
        )
        # Pod listing.
        pods = subprocess.CompletedProcess([], 0, b"my-pod-abc", b"")
        # kubectl logs.
        logs = subprocess.CompletedProcess([], 0, b"hello from pod\n", b"")
        # kubectl cp.
        cp = subprocess.CompletedProcess([], 0, b"", b"")
        # kubectl delete.
        delete = subprocess.CompletedProcess([], 0, b"job deleted\n", b"")

        with patch("subprocess.run", side_effect=[
            apply_ok, job_status, pods, logs, cp, delete,
        ]):
            result = KubernetesRunner().run(_spec(
                tmp_path, ["python", "x.py"],
                runner_options={"image": "myorg/img", "namespace": "ns"},
            ))
        assert result.runner_status == "completed"
        assert result.exit_code == 0
        assert b"hello from pod" in result.stdout
        assert result.runner_metadata.get("namespace") == "ns"
        assert result.runner_metadata.get("pod_name") == "my-pod-abc"

    def test_failed_job_returns_completed_with_nonzero(self, tmp_path: Path) -> None:
        apply_ok = subprocess.CompletedProcess([], 0, b"", b"")
        job_status = subprocess.CompletedProcess(
            [], 0,
            json.dumps({"status": {"failed": 1}}).encode(),
            b"",
        )
        pods = subprocess.CompletedProcess([], 0, b"pod1", b"")
        logs = subprocess.CompletedProcess([], 0, b"", b"workload failed\n")
        cp = subprocess.CompletedProcess([], 0, b"", b"")
        delete = subprocess.CompletedProcess([], 0, b"", b"")

        ended = subprocess.CompletedProcess([], 0, json.dumps({"items": [{"status": {
            "containerStatuses": [
                {"name": "workload", "state": {"terminated": {"exitCode": 1}}},
            ],
        }}]}).encode(), b"")

        with patch("subprocess.run", side_effect=[
            apply_ok, job_status, pods, logs, cp, ended, delete,
        ]):
            result = KubernetesRunner().run(_spec(
                tmp_path, ["python", "x"],
                runner_options={"image": "i", "namespace": "n"},
            ))
        assert result.runner_status == "completed"
        assert result.exit_code == 1


class TestKubernetesRunnerTransientPollFailure:
    """Review capture-runners-15: one failed ``kubectl get job`` (an API-server blip, a
    throttled kubectl, an expired token) left the poll loop, deleted the still-running
    Job and reported a timeout after seconds."""

    def _fake(self, polls: list[object]) -> tuple[list[list[str]], object]:
        calls: list[list[str]] = []
        replies = iter(polls)

        def run(argv: list[str], *_a: object, **_k: object) -> subprocess.CompletedProcess[bytes]:
            argv = [str(a) for a in argv]
            calls.append(argv)
            if argv[1:3] == ["get", "job"]:
                reply = next(replies)
                if isinstance(reply, BaseException):
                    raise reply
                assert isinstance(reply, subprocess.CompletedProcess)
                return reply
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        return calls, run

    @staticmethod
    def _job(status: dict[str, int], rc: int = 0) -> subprocess.CompletedProcess[bytes]:
        body = json.dumps({"status": status}).encode() if rc == 0 else b""
        return subprocess.CompletedProcess([], rc, body, b"Unable to connect" if rc else b"")

    @pytest.mark.parametrize("blip", [
        "rc1", "timeout", "not-json", "not-an-object",
    ])
    def test_a_failed_poll_is_retried_not_treated_as_a_timeout(
        self, tmp_path: Path, blip: str
    ) -> None:
        failure: object = {
            "rc1": self._job({}, rc=1),
            "timeout": subprocess.TimeoutExpired(cmd="kubectl", timeout=10),
            "not-json": subprocess.CompletedProcess([], 0, b"<html>", b""),
            "not-an-object": subprocess.CompletedProcess([], 0, b"[1]", b""),
        }[blip]
        calls, fake = self._fake([self._job({"active": 1}), failure, self._job({"succeeded": 1})])
        with patch("subprocess.run", side_effect=fake), patch("time.sleep"):
            result = KubernetesRunner().run(_spec(
                tmp_path, ["python", "agent.py"], timeout_s=600.0,
                runner_options={"image": "agent:1", "namespace": "ci", "poll_interval_s": 0.01},
            ))
        assert result.runner_status == "completed", result.runner_error
        assert result.runner_metadata["poll_errors"] == 1
        deletes = [i for i, c in enumerate(calls) if c[1:3] == ["delete", "job"]]
        polls = [i for i, c in enumerate(calls) if c[1:3] == ["get", "job"]]
        assert len(polls) == 3 and all(d > polls[-1] for d in deletes)


    def test_a_timeout_after_failed_polls_says_so(self, tmp_path: Path) -> None:
        clock = iter([0.0, 1.0, 2.0] + [999.0] * 100)
        calls, fake = self._fake([self._job({}, rc=1)] * 3)
        with (
            patch("subprocess.run", side_effect=fake), patch("time.sleep"),
            patch("time.monotonic", side_effect=lambda: next(clock)),
        ):
            result = KubernetesRunner().run(_spec(
                tmp_path, ["python", "agent.py"], timeout_s=600.0,
                runner_options={"image": "agent:1", "namespace": "ci", "poll_interval_s": 0.01},
            ))
        assert result.runner_status == "timeout"
        assert result.runner_error and "status poll(s) failed" in result.runner_error
        assert "Unable to connect" in result.runner_metadata["last_poll_error"]


class TestJobManifest:
    """Direct tests of the manifest builder so anti-pattern enforcement
    is verified at the JSON level without round-tripping through kubectl."""

    def test_no_privileged_security_context(self) -> None:
        manifest = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={"K": "V"}, in_pod_capsule_dir="/c",
            service_account=None, node_selector=None, resources=None,
        )
        sec = manifest["spec"]["template"]["spec"]["containers"][0]["securityContext"]
        assert sec["privileged"] is False
        assert sec["allowPrivilegeEscalation"] is False

    def test_no_host_namespaces(self) -> None:
        manifest = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={}, in_pod_capsule_dir="/c",
            service_account=None, node_selector=None, resources=None,
        )
        pod_spec = manifest["spec"]["template"]["spec"]
        assert pod_spec["hostNetwork"] is False
        assert pod_spec["hostPID"] is False
        assert pod_spec["hostIPC"] is False

    def test_a_pod_is_never_restarted(self) -> None:
        """A restarted container would leave a log and exit code of the last attempt only."""
        manifest = _build_job_manifest(
            job_name="j", namespace="n", image="i", command=["true"], env={},
            in_pod_capsule_dir="/c", service_account=None, node_selector=None,
            resources=None,
        )
        assert manifest["spec"]["template"]["spec"]["restartPolicy"] == "Never"

    def test_backoff_limit_zero(self) -> None:
        """Capsule semantics require one shot — no retries (otherwise we'd
        get multiple capsules for the same run_id)."""
        manifest = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={}, in_pod_capsule_dir="/c",
            service_account=None, node_selector=None, resources=None,
        )
        assert manifest["spec"]["backoffLimit"] == 0

    def test_service_account_only_set_when_provided(self) -> None:
        m_default = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={}, in_pod_capsule_dir="/c",
            service_account=None, node_selector=None, resources=None,
        )
        assert "serviceAccountName" not in m_default["spec"]["template"]["spec"]
        assert m_default["spec"]["template"]["spec"]["automountServiceAccountToken"] is False

        m_explicit = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={}, in_pod_capsule_dir="/c",
            service_account="agent-runner", node_selector=None, resources=None,
        )
        assert m_explicit["spec"]["template"]["spec"]["serviceAccountName"] == "agent-runner"
        assert "automountServiceAccountToken" not in m_explicit["spec"]["template"]["spec"]

    def test_env_vars_passed_as_list_of_dicts(self) -> None:
        """Serialisation shape only. `_build_job_manifest` is a pure builder and
        is NOT the allowlist gate — `K: V` reaching the manifest here is correct.
        The gate is in `run()`, where spec.env is filtered before it ever gets
        here (ADR-0270); it is asserted in tests/test_runners_env_forwarding.py.
        Filtering in both places would be the duplicated-check anti-pattern."""
        manifest = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={"NOVAFABRIC_SPAN_ID": "abc", "K": "V"},
            in_pod_capsule_dir="/c",
            service_account=None, node_selector=None, resources=None,
        )
        envs = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        assert {"name": "NOVAFABRIC_SPAN_ID", "value": "abc"} in envs
        assert {"name": "K", "value": "V"} in envs

    def test_capsule_volume_is_emptydir(self) -> None:
        manifest = _build_job_manifest(
            job_name="x", namespace="ns", image="i", command=["echo"],
            env={}, in_pod_capsule_dir="/novafabric/capsule",
            service_account=None, node_selector=None, resources=None,
        )
        vols = manifest["spec"]["template"]["spec"]["volumes"]
        assert any(v["name"] == "capsule" and "emptyDir" in v for v in vols)


@pytest.mark.skipif(
    os.environ.get("NOVAFABRIC_TEST_LIVE_KUBERNETES", "") != "1",
    reason="opt-in: set NOVAFABRIC_TEST_LIVE_KUBERNETES=1 to run against a real cluster",
)
class TestKubernetesRunnerLiveSmoke:
    """Opt-in. Requires a reachable cluster + a namespace where the
    executing principal can create/get/delete jobs and pods."""

    def test_alpine_echo_succeeds_in_default_namespace(self, tmp_path: Path) -> None:
        result = KubernetesRunner().run(_spec(
            tmp_path, ["echo", "hello-from-job"],
            runner_options={"image": "alpine:3.20", "namespace": "default"},
            timeout_s=120.0,
        ))
        stderr_tail = result.stderr.decode(errors="replace")[:500]
        assert result.exit_code == 0, (
            f"runner_status={result.runner_status} stderr={stderr_tail}"
        )
