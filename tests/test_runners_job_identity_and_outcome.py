"""The job a runner reports on is the job it submitted, with the argv it was given."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import KubernetesRunner, PBSRunner, SlurmRunner
from novafabric.runners._types import RunnerJobSpec


def _spec(tmp_path: Path, command: list[str] | None = None, **opts: Any) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    return RunnerJobSpec(
        run_id="01JZZZZZZZZZZZZZZZZZZZZZZZ",
        command=command or ["true"],
        capsule_dir=capsule,
        env={},
        runner_options=opts,
    )


def _done(argv: list[str], stdout: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(argv, 0, stdout, b"")


# -- PBS: a job that ended without ever recording an exit status did not succeed


@pytest.mark.parametrize(
    "record",
    [
        # OpenPBS: deleted while queued or held.
        b"Job Id: 88.server\n    job_state = F\n",
        # Torque: the same, in state C.
        b"Job Id: 88.server\n    job_state = C\n",
    ],
)
def test_pbs_finished_job_without_exit_status_is_not_success(
    tmp_path: Path, record: bytes
) -> None:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        return _done(argv, b"88.server\n" if argv[0] == "qsub" else record)

    with patch("subprocess.run", side_effect=fake):
        result = PBSRunner().run(_spec(tmp_path))

    assert result.exit_code != 0
    assert result.runner_error and "exit status" in result.runner_error


# -- Kubernetes: the pod receives the argv and env values unchanged


def _kubelet_expand(value: str, env: dict[str, str]) -> str:
    """Kubernetes' ``$(VAR)`` expansion, applied to ``command`` and env values."""

    def sub(m: re.Match[str]) -> str:
        if m.group(0) == "$$":
            return "$"
        return env.get(m.group(1), m.group(0))

    return re.sub(r"\$\$|\$\(([^()$]*)\)", sub, value)


def test_kubernetes_does_not_let_the_kubelet_rewrite_argv_or_env(tmp_path: Path) -> None:
    command = ["sh", "-c", "echo $$ $(NOVAFABRIC_CAPSULE_DIR) $$(date) $HOME"]
    secret = "pa$$word-$(NOVAFABRIC_CAPSULE_DIR)"
    manifests: list[dict[str, Any]] = []

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[1] == "apply":
            manifests.append(json.loads(kw["input"]))
        if argv[1:3] == ["get", "job"]:
            return _done(argv, b'{"status": {"succeeded": 1}}')
        return _done(argv)

    with patch("subprocess.run", side_effect=fake):
        KubernetesRunner().run(
            _spec(tmp_path, command, image="img", namespace="ns", extra_env={"PW": secret})
        )

    container = manifests[0]["spec"]["template"]["spec"]["containers"][0]
    env: dict[str, str] = {}
    for item in container["env"]:
        env[item["name"]] = _kubelet_expand(item["value"], env)
    assert [_kubelet_expand(a, env) for a in container["command"]] == command
    assert env["PW"] == secret


# -- Slurm: on a multi-cluster setup, ask the cluster sbatch submitted to


def test_slurm_queries_the_cluster_that_took_the_job(tmp_path: Path) -> None:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "sbatch":
            return _done(argv, b"42;gpu\n")
        remote = "-M" in argv and argv[argv.index("-M") + 1] == "gpu"
        if argv[0] == "scontrol" and "job" in argv:
            # Job ids are per cluster: the local cluster's job 42 is someone else's.
            return _done(
                argv,
                b"JobState=FAILED ExitCode=3:0" if remote
                else b"JobState=COMPLETED ExitCode=0:0",
            )
        return _done(argv)

    with patch("subprocess.run", side_effect=fake):
        result = SlurmRunner().run(_spec(tmp_path, partition="p"))

    assert result.exit_code == 3
