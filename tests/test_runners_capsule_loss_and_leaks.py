"""Scheduler and Kubernetes runner defects: spool secrets, lost capsules, unreported jobs."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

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

    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "qsub":
            submitted.append(Path(argv[1]).read_text())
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
