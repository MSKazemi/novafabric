"""A Kubernetes pod that can never start ends the run as ``failed_setup`` (A37).

A missing Secret or key (``secret_env``) or an unparseable image leaves the
container Waiting with ``CreateContainerConfigError`` / ``InvalidImageName``; the
Job neither succeeds nor fails. Before, the runner polled until its timeout and
reported a timeout, which names the wrong cause. Now the wait loop also reads the
pod: a stuck reason held for ``_POD_SETUP_GRACE_S`` without a gap deletes the Job
and returns ``failed_setup`` (exit 127) with the reason and Kubernetes' message.
Pull back-offs are often transient, so they never end the run early; they are only
named in the timeout error. A failing pod lookup never ends the run.

kubectl is faked by argv; the clock only moves when the loop sleeps, so the tests
do not depend on how many times the runner reads it.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from novafabric.runners import KubernetesRunner, RunnerJobResult, RunnerJobSpec
from novafabric.runners._kubernetes import _POD_SETUP_GRACE_S

POLL_S = 10.0
SECRET_MISSING = ("CreateContainerConfigError", 'secret "llm-creds" not found')
KEY_MISSING = ("CreateContainerConfigError", "couldn't find key api-key in Secret ns/llm-creds")
BAD_IMAGE = ("InvalidImageName", 'Failed to apply default image tag "Agent:1"')
PULL_BACKOFF = ("ImagePullBackOff", 'Back-off pulling image "agent:1"')
RUNNING = None  # a container with no waiting state
LOOKUP_FAILS = "lookup-fails"


def _pods(*waiting: tuple[str, str] | None) -> subprocess.CompletedProcess[bytes]:
    statuses: list[dict[str, Any]] = []
    for w in waiting:
        state = {"running": {}} if w is None else {"waiting": {"reason": w[0], "message": w[1]}}
        statuses.append({"name": "workload", "state": state})
    body = {"items": [{"metadata": {"name": "nf-pod"}, "status": {"containerStatuses": statuses}}]}
    return subprocess.CompletedProcess([], 0, json.dumps(body).encode(), b"")


class _Cluster:
    """A fake kubectl and clock. ``pod_states`` is consumed one per in-loop lookup
    (the last one repeats); the Job reports succeeded after ``succeed_after`` polls."""

    def __init__(
        self, pod_states: list[object], succeed_after: int | None = None
    ) -> None:
        self.now = 0.0
        self.calls: list[list[str]] = []
        self.lookups_at: list[float] = []
        self._pod_states = pod_states
        self._succeed_after = succeed_after
        self._job_polls = 0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, *_a: object, **_k: object) -> None:
        self.now += POLL_S

    def run(self, argv: list[str], *_a: object, **_k: object) -> subprocess.CompletedProcess[bytes]:
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[1:3] == ["get", "job"]:
            self._job_polls += 1
            done = self._succeed_after is not None and self._job_polls > self._succeed_after
            status = {"succeeded": 1} if done else {"active": 1}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"status": status}).encode(), b"")
        if argv[1:3] == ["get", "pods"] and argv[-2:] == ["-o", "json"]:
            index = min(len(self.lookups_at), len(self._pod_states) - 1)
            self.lookups_at.append(self.now)
            state = self._pod_states[index]
            if state == LOOKUP_FAILS:
                return subprocess.CompletedProcess(argv, 1, b"", b"Error from server (Forbidden)")
            assert isinstance(state, subprocess.CompletedProcess)
            return state
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    def deletes(self) -> list[list[str]]:
        return [c for c in self.calls if c[1:3] == ["delete", "job"]]


def _run(tmp_path: Path, cluster: _Cluster, timeout_s: float = 600.0) -> RunnerJobResult:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir(parents=True, exist_ok=True)
    spec = RunnerJobSpec(
        run_id="01TESTK8SPODWAIT0000000000",
        command=["python", "agent.py"],
        capsule_dir=capsule_dir,
        env={"NOVAFABRIC_CAPSULE_DIR": str(capsule_dir)},
        timeout_s=timeout_s,
        runner_options={"image": "agent:1", "namespace": "ns", "poll_interval_s": POLL_S},
    )
    with (
        patch("subprocess.run", side_effect=cluster.run),
        patch("time.monotonic", side_effect=cluster.monotonic),
        patch("novafabric.runners._kubernetes.jittered_sleep", side_effect=cluster.sleep),
    ):
        return KubernetesRunner().run(spec)


class TestStuckContainerFailsSetup:
    def test_a_missing_secret_fails_setup_after_the_grace_period(self, tmp_path: Path) -> None:
        cluster = _Cluster([_pods(SECRET_MISSING)])
        result = _run(tmp_path, cluster)
        assert result.runner_status == "failed_setup"
        assert result.exit_code == 127
        assert result.runner_error is not None
        assert "CreateContainerConfigError" in result.runner_error
        assert 'secret "llm-creds" not found' in result.runner_error
        # First seen at t=0; it ends at the first lookup at or past the grace period.
        assert cluster.lookups_at[0] == 0.0
        assert cluster.lookups_at[-1] == _POD_SETUP_GRACE_S
        assert cluster.deletes(), "the Job must be deleted"
        assert result.runner_metadata["job_name"].startswith("nf-")

    def test_not_before_the_grace_period(self, tmp_path: Path) -> None:
        # The deadline comes before the grace period: a timeout, not failed_setup.
        cluster = _Cluster([_pods(SECRET_MISSING)])
        result = _run(tmp_path, cluster, timeout_s=_POD_SETUP_GRACE_S - 5)
        assert result.runner_status == "timeout"
        assert result.exit_code == 124
        assert all(t < _POD_SETUP_GRACE_S for t in cluster.lookups_at)

    def test_a_missing_key_names_the_key_not_a_value(self, tmp_path: Path) -> None:
        result = _run(tmp_path, _Cluster([_pods(KEY_MISSING)]))
        assert result.runner_status == "failed_setup"
        assert "couldn't find key api-key" in (result.runner_error or "")

    def test_an_invalid_image_name_fails_setup(self, tmp_path: Path) -> None:
        result = _run(tmp_path, _Cluster([_pods(BAD_IMAGE)]))
        assert result.runner_status == "failed_setup"
        assert "InvalidImageName" in (result.runner_error or "")

    def test_a_stuck_container_wins_over_a_pulling_one(self, tmp_path: Path) -> None:
        result = _run(tmp_path, _Cluster([_pods(PULL_BACKOFF, SECRET_MISSING)]))
        assert result.runner_status == "failed_setup"
        assert "CreateContainerConfigError" in (result.runner_error or "")


class TestTransientStatesDoNotEndTheRun:
    def test_a_stuck_reason_that_clears_lets_the_run_finish(self, tmp_path: Path) -> None:
        cluster = _Cluster(
            [_pods(SECRET_MISSING), _pods(SECRET_MISSING), _pods(RUNNING)], succeed_after=5,
        )
        result = _run(tmp_path, cluster)
        assert result.runner_status == "completed", result.runner_error

    def test_the_reason_must_hold_without_a_gap(self, tmp_path: Path) -> None:
        # Stuck at t=0,10, running at t=20, stuck again from t=30: the timer
        # restarts at 30, so t=50 (20 s later) is still inside the grace period.
        cluster = _Cluster(
            [_pods(SECRET_MISSING), _pods(SECRET_MISSING), _pods(RUNNING),
             _pods(SECRET_MISSING), _pods(SECRET_MISSING), _pods(SECRET_MISSING)],
            succeed_after=6,
        )
        result = _run(tmp_path, cluster)
        assert result.runner_status == "completed", result.runner_error

    def test_image_pull_backoff_never_exits_early(self, tmp_path: Path) -> None:
        cluster = _Cluster([_pods(PULL_BACKOFF)])
        result = _run(tmp_path, cluster, timeout_s=100.0)
        assert result.runner_status == "timeout"
        assert result.exit_code == 124
        assert max(cluster.lookups_at) > _POD_SETUP_GRACE_S
        error = result.runner_error or ""
        assert "did not complete within" in error
        assert "ImagePullBackOff" in error
        assert 'Back-off pulling image "agent:1"' in error

    def test_a_pull_backoff_that_cleared_is_not_named(self, tmp_path: Path) -> None:
        cluster = _Cluster([_pods(PULL_BACKOFF), _pods(RUNNING)])
        result = _run(tmp_path, cluster, timeout_s=50.0)
        assert result.runner_status == "timeout"
        assert "ImagePullBackOff" not in (result.runner_error or "")


class TestPodLookupFailures:
    def test_a_failing_lookup_keeps_polling_the_job(self, tmp_path: Path) -> None:
        cluster = _Cluster([LOOKUP_FAILS], succeed_after=4)
        result = _run(tmp_path, cluster)
        assert result.runner_status == "completed", result.runner_error
        assert len([c for c in cluster.calls if c[1:3] == ["get", "job"]]) == 5
        assert len(cluster.lookups_at) == 4

    def test_a_lookup_failure_restarts_the_grace_period(self, tmp_path: Path) -> None:
        # Stuck at 0, unknown at 10, stuck from 20: it fails at 50, not at 30.
        cluster = _Cluster([_pods(SECRET_MISSING), LOOKUP_FAILS, _pods(SECRET_MISSING)])
        result = _run(tmp_path, cluster)
        assert result.runner_status == "failed_setup"
        assert cluster.lookups_at[-1] == 20.0 + _POD_SETUP_GRACE_S

    def test_a_lookup_that_returns_garbage_keeps_polling(self, tmp_path: Path) -> None:
        garbage = subprocess.CompletedProcess([], 0, b"<html>", b"")
        cluster = _Cluster([garbage], succeed_after=2)
        result = _run(tmp_path, cluster)
        assert result.runner_status == "completed", result.runner_error
