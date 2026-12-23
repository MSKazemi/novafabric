"""A submit that times out is not "never started", and the default wait honours the time asked for.

``kubectl apply`` and ``sbatch`` can time out on the client after the server took
the job, so the capsule said ``failed_setup`` while the job ran. With no
``--timeout`` the batch runners stopped waiting after 3600 s and cancelled jobs
that had asked for longer.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import (
    KubernetesRunner,
    LSFRunner,
    PBSRunner,
    RunnerJobSpec,
    SlurmRunner,
)
from novafabric.runners._poll import lsf_walltime_s, pbs_walltime_s, slurm_time_s

RUN_ID = "01TESTSUBMIT00000000000000A"
NAME = f"nf-{RUN_ID}"


def _spec(tmp_path: Path, timeout_s: float | None = None, **options: object) -> RunnerJobSpec:
    cap = tmp_path / "capsule"
    cap.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id=RUN_ID,
        command=["true"],
        capsule_dir=cap,
        env={},
        timeout_s=timeout_s,
        runner_options=dict(options),
    )


class _Client:
    """Fake client commands: the submit times out; the rest answer as told."""

    def __init__(self, *, queued: bytes = b"", delete_rc: int = 0) -> None:
        self.queued, self.delete_rc = queued, delete_rc
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], *_a: Any, **_k: Any) -> subprocess.CompletedProcess[bytes]:
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        tool = Path(argv[0]).name
        if tool == "sbatch" or argv[1] == "apply":
            raise subprocess.TimeoutExpired(argv, 30)
        if tool == "squeue":
            return subprocess.CompletedProcess(argv, 0, self.queued, b"")
        if tool == "scontrol":
            return subprocess.CompletedProcess(argv, 0, b"JobState=CANCELLED", b"")
        if tool == "kubectl":
            return subprocess.CompletedProcess(argv, self.delete_rc, b"", b"NotFound")
        return subprocess.CompletedProcess(argv, 0, b"", b"")


@pytest.mark.parametrize("delete_rc", [0, 1])
def test_kubectl_apply_timeout_deletes_the_job(tmp_path: Path, delete_rc: int) -> None:
    fake = _Client(delete_rc=delete_rc)
    with patch("subprocess.run", side_effect=fake):
        result = KubernetesRunner().run(_spec(tmp_path, image="i", namespace="n"))
    assert result.runner_status == "timeout" and result.exit_code == 124
    assert fake.calls[-1][1:3] == ["delete", "job"]
    assert result.runner_metadata["cancelled"] is (delete_rc == 0)
    assert ("may still be running" in str(result.runner_error)) is (delete_rc != 0)


def test_sbatch_timeout_cancels_the_job_found_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SBATCH_JOB_NAME", raising=False)
    fake = _Client(queued=b"4242\n")
    with patch("subprocess.run", side_effect=fake), patch("time.sleep"):
        result = SlurmRunner().run(_spec(tmp_path, partition="p"))
    assert f"--job-name={NAME}" in fake.calls[0]
    assert ["scancel", "4242"] in fake.calls
    assert result.runner_status == "timeout" and result.exit_code == 124
    assert result.runner_metadata["cancelled"] is True
    assert result.runner_metadata["job_id"] == "4242"


def test_sbatch_timeout_with_no_job_seen_does_not_claim_a_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SBATCH_JOB_NAME", raising=False)
    fake = _Client()
    with patch("subprocess.run", side_effect=fake):
        result = SlurmRunner().run(_spec(tmp_path, partition="p"))
    assert result.runner_status == "timeout"
    assert result.runner_metadata["cancelled"] is False
    assert "may still be running" in str(result.runner_error)


def test_sbatch_timeout_never_cancels_by_a_name_the_user_chose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SBATCH_JOB_NAME", "train")
    fake = _Client(queued=b"4242\n")
    with patch("subprocess.run", side_effect=fake):
        result = SlurmRunner().run(_spec(tmp_path, partition="p"))
    assert [Path(c[0]).name for c in fake.calls] == ["sbatch"]
    assert not any(a.startswith("--job-name") for a in fake.calls[0])
    assert result.runner_metadata["cancelled"] is False


@pytest.mark.parametrize(
    ("parse", "text", "seconds"),
    [
        (slurm_time_s, "90", 5400), (slurm_time_s, "90:30", 5430),
        (slurm_time_s, "10:00:00", 36000), (slurm_time_s, "1-2", 93600),
        (slurm_time_s, "1-2:30:15", 95415), (slurm_time_s, "UNLIMITED", float("inf")),
        (slurm_time_s, "0", float("inf")), (slurm_time_s, "soon", None),
        (lsf_walltime_s, "90", 5400), (lsf_walltime_s, "48:00/host1", 172800),
        (lsf_walltime_s, "1:2:3", None),
        (pbs_walltime_s, "7200", 7200), (pbs_walltime_s, "10:00:00", 36000),
        (pbs_walltime_s, "", None),
    ],
)
def test_time_limit_formats(parse: Any, text: str, seconds: float | None) -> None:
    assert parse(text) == seconds


class _Running:
    """A job that stays running until cancelled, under a clock that sleep advances."""

    def __init__(self, submit: bytes, running: bytes, stopped: bytes) -> None:
        self.submit, self.running, self.stopped = submit, running, stopped
        self.now, self.cancelled_at = 0.0, -1.0

    def run(self, argv: list[str], *_a: Any, **_k: Any) -> subprocess.CompletedProcess[bytes]:
        tool = Path(str(argv[0])).name
        out = self.running if self.cancelled_at < 0 else self.stopped
        if tool in ("sbatch", "bsub", "qsub"):
            out = self.submit
        elif tool in ("scancel", "bkill", "qdel"):
            self.cancelled_at = self.now
        return subprocess.CompletedProcess(argv, 0, out, b"")

    def sleep(self, _seconds: float) -> None:
        self.now += 600.0


_SCHEDULERS = {
    "slurm": (SlurmRunner, b"42", b"JobState=RUNNING", b"JobState=CANCELLED"),
    "lsf": (LSFRunner, b"Job <77> is submitted.", b"77 u RUN q h h j", b"77 u EXIT q h h j"),
    "pbs": (PBSRunner, b"88.server", b"job_state = R", b"job_state = F"),
}


@pytest.mark.parametrize(
    ("scheduler", "options", "timeout_s", "cancelled_at"),
    [
        ("slurm", {"time": "10:00:00"}, None, 39600.0),
        ("lsf", {"walltime": "10:00"}, None, 39600.0),
        ("pbs", {"walltime": "10:00:00"}, None, 39600.0),
        ("slurm", {}, None, 3600.0),
        ("slurm", {"time": "10:00:00"}, 1200.0, 1200.0),  # --timeout stays the deadline
    ],
)
def test_the_wait_covers_the_time_asked_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheduler: str,
    options: dict[str, str],
    timeout_s: float | None,
    cancelled_at: float,
) -> None:
    monkeypatch.delenv("SBATCH_TIMELIMIT", raising=False)
    runner, *answers = _SCHEDULERS[scheduler]
    fake = _Running(*answers)  # type: ignore[arg-type]
    spec = _spec(tmp_path, timeout_s, partition="p", **options)
    with (
        patch("subprocess.run", side_effect=fake.run),
        patch("time.sleep", side_effect=fake.sleep),
        patch("time.monotonic", side_effect=lambda: fake.now),
    ):
        result = runner().run(spec)
    assert result.runner_status == "timeout"
    assert fake.cancelled_at == cancelled_at


def test_sbatch_timelimit_from_the_environment_extends_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SBATCH_TIMELIMIT", "600")
    runner, *answers = _SCHEDULERS["slurm"]
    fake = _Running(*answers)  # type: ignore[arg-type]
    with (
        patch("subprocess.run", side_effect=fake.run),
        patch("time.sleep", side_effect=fake.sleep),
        patch("time.monotonic", side_effect=lambda: fake.now),
    ):
        runner().run(_spec(tmp_path, partition="p"))
    assert fake.cancelled_at == 39600.0
