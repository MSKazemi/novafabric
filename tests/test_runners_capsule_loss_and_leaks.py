"""Scheduler and Kubernetes runner defects: spool secrets, lost capsules, unreported jobs."""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners._kubernetes import KubernetesRunner
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner
from novafabric.runners._types import RunnerJobSpec

_RUN_ID = "01JABCDEFGHJKMNPQRSTVWXYZ0"


def _spec(tmp_path: Path, command: list[str], **options: Any) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir(exist_ok=True)
    return RunnerJobSpec(
        run_id=_RUN_ID, command=command, capsule_dir=capsule, env={},
        timeout_s=0.05, runner_options=options,
    )


def _done(argv: list[str], code: int = 0, out: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(argv, code, out, b"refused" if code else b"")


def _pbs_scripts(tmp_path: Path, qsub_code: int) -> tuple[str, str]:
    value = "hunter" + "2-plain"
    spec = _spec(tmp_path, ["agent", "--password", value], poll_interval_s=0.01)
    submitted: list[str] = []

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "qsub":
            submitted.append(kw["input"].decode())
            return _done(argv, qsub_code, b"7.head\n")
        return _done(argv, 0, b"job_state = C\nexit_status = 0\n")

    with patch("subprocess.run", fake):
        PBSRunner().run(spec)
    (kept,) = spec.capsule_dir.glob("*.pbs")
    assert value in submitted[0]  # the job itself gets the real argument
    return value, kept.read_text()


def test_pbs_script_kept_in_capsule_has_no_secret_flag_value(tmp_path: Path) -> None:
    value, kept = _pbs_scripts(tmp_path, 0)
    assert value not in kept
    assert "--password" in kept


def test_pbs_script_is_masked_when_qsub_fails(tmp_path: Path) -> None:
    value, kept = _pbs_scripts(tmp_path, 1)
    assert value not in kept


def test_unusable_output_dir_is_a_setup_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    for runner in (SlurmRunner(), PBSRunner(), LSFRunner()):
        spec = _spec(tmp_path, ["true"], partition="p", output_dir=str(blocker / "logs"))
        with patch("subprocess.run", side_effect=AssertionError("nothing may be submitted")):
            result = runner.run(spec)
        assert result.runner_status == "failed_setup", runner.name
        assert "output_dir" in (result.runner_error or ""), runner.name


def _k8s_timeout(tmp_path: Path, delete_code: int) -> dict[str, Any]:
    spec = _spec(tmp_path, ["true"], image="img", namespace="ns", poll_interval_s=0.01)

    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[1] == "delete":
            return _done(argv, delete_code)
        if argv[1:3] == ["get", "job"]:
            return _done(argv, 0, b'{"status": {}}')
        if argv[1:3] == ["get", "pods"]:
            return _done(argv, 0, b'{"items": []}' if "json" in argv else b"")
        return _done(argv)

    with patch("subprocess.run", fake):
        result = KubernetesRunner().run(spec)
    assert result.runner_status == "timeout"
    return {**result.runner_metadata, "error": result.runner_error}


def test_k8s_timeout_reports_a_job_it_could_not_delete(tmp_path: Path) -> None:
    got = _k8s_timeout(tmp_path, 1)
    assert got["cancelled"] is False
    assert got["cancel_error"] == "refused"
    assert "may still be running" in got["error"]


def test_k8s_timeout_records_a_successful_delete(tmp_path: Path) -> None:
    got = _k8s_timeout(tmp_path, 0)
    assert got["cancelled"] is True
    assert "may still be running" not in got["error"]


@pytest.mark.parametrize(
    ("runner", "options"),
    [
        (SlurmRunner(), {"partition": "p"}),
        (LSFRunner(), {}),
        (PBSRunner(), {}),
        (KubernetesRunner(), {"image": "img", "namespace": "ns"}),
    ],
    ids=["slurm", "lsf", "pbs", "kubernetes"],
)
def test_a_rejected_submit_that_quotes_the_job_records_no_secret(
    tmp_path: Path, runner: Any, options: dict[str, Any]
) -> None:
    password = "pa$$word" + " it's-plain"
    env_value = "hunter" + "2-from-extra-env"
    spec = _spec(
        tmp_path, ["agent", "--password", password], extra_env={"DB_PASSWORD": env_value},
        **options,
    )

    def reject(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        quoted = b"rejected: " + kw["input"]
        return subprocess.CompletedProcess(argv, 1, quoted, quoted)

    with patch("subprocess.run", reject):
        result = runner.run(spec)

    assert result.runner_status == "failed_setup"
    for output in (result.stdout, result.stderr):
        assert b"rejected: " in output  # the message itself is still recorded
        assert b"word" not in output.replace(b"--password", b"").replace(b"DB_PASSWORD", b"")
        assert env_value.encode() not in output


def test_pbs_exports_extra_env_and_keeps_no_value(tmp_path: Path) -> None:
    value = "key with spaces;" + "$(id)"
    spec = _spec(tmp_path, ["true"], extra_env={"API_KEY": value}, poll_interval_s=0.01)
    submitted: list[tuple[list[str], str]] = []

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "qsub":
            submitted.append((argv, kw["input"].decode()))
            return _done(argv, 0, b"7.head\n")
        return _done(argv, 0, b"job_state = C\nexit_status = 0\n")

    with patch("subprocess.run", fake):
        assert PBSRunner().run(spec).exit_code == 0

    ((argv, script),) = submitted
    assert argv == ["qsub"]
    assert f"export API_KEY={shlex.quote(value)}\n" in script
    assert script.index("export API_KEY=") < script.index("export PYTHONPATH=")
    (kept,) = spec.capsule_dir.glob("*.pbs")
    assert "export API_KEY='[REDACTED:extra_env]'\n" in kept.read_text()
    assert value not in kept.read_text()


def test_pbs_refuses_an_extra_env_name_that_is_shell_syntax(tmp_path: Path) -> None:
    spec = _spec(tmp_path, ["true"], extra_env={"A;rm": "x"})
    with patch("subprocess.run", side_effect=AssertionError("nothing may be submitted")):
        result = PBSRunner().run(spec)
    assert result.runner_status == "failed_setup"
    assert "extra_env" in (result.runner_error or "")
