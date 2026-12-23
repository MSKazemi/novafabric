"""A wait with no deadline still ends, and an LSF job array is refused.

With ``--time=unlimited`` the Slurm wait has no deadline: a job whose state could
no longer be read (forgotten by ``slurmctld``, no ``slurmdbd``) was polled for
ever and its capsule was never finalised. A ``job_name`` such as ``x[1-5]``
submits an LSF job array, whose tasks would all write into one capsule.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import LSFRunner, RunnerJobSpec, SlurmRunner


def _spec(tmp_path: Path, **options: object) -> RunnerJobSpec:
    cap = tmp_path / "capsule"
    cap.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTSTATE000000000000000A",
        command=["true"],
        capsule_dir=cap,
        env={},
        timeout_s=None,
        runner_options=dict(options),
    )


class _Forgotten:
    """A job whose state reads as *answers* in turn, then not at all; sleep is 600 s."""

    def __init__(self, *answers: bytes, cancel_rc: int = 0) -> None:
        self.answers = list(answers)
        self.cancel_rc = cancel_rc
        self.now, self.cancelled_at = 0.0, -1.0

    def run(self, argv: list[str], *_a: Any, **_k: Any) -> subprocess.CompletedProcess[bytes]:
        tool = Path(str(argv[0])).name
        if tool == "sbatch":
            return subprocess.CompletedProcess(argv, 0, b"42", b"")
        if tool == "scancel":
            self.cancelled_at = self.now
            return subprocess.CompletedProcess(argv, self.cancel_rc, b"", b"")
        if tool == "scontrol" and self.answers:
            return subprocess.CompletedProcess(argv, 0, self.answers.pop(0), b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"Invalid job id specified")

    def sleep(self, _seconds: float) -> None:
        self.now += 600.0
        assert self.now < 100_000, "the poll loop does not end"


def _run(fake: _Forgotten, spec: RunnerJobSpec) -> Any:
    with (
        patch("subprocess.run", side_effect=fake.run),
        patch("time.sleep", side_effect=fake.sleep),
        patch("time.monotonic", side_effect=lambda: fake.now),
    ):
        return SlurmRunner().run(spec)


@pytest.mark.parametrize("limit", ["unlimited", "0"])
def test_an_unreadable_state_ends_a_wait_without_a_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.delenv("SBATCH_TIMELIMIT", raising=False)
    fake = _Forgotten(b"JobState=RUNNING")
    result = _run(fake, _spec(tmp_path, partition="p", time=limit))
    assert result.runner_status == "timeout" and result.exit_code == 124
    assert fake.cancelled_at == 4200.0  # read at 0, unreadable from 600 for 3600 s
    assert result.runner_metadata["final_state"] == "UNKNOWN"
    assert result.runner_metadata["last_state_read"] == "RUNNING"
    assert "could not be read" in str(result.runner_error)
    assert "outcome is unknown" in str(result.runner_error)


def test_a_state_never_read_is_not_reported_as_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SBATCH_TIMELIMIT", raising=False)
    result = _run(_Forgotten(cancel_rc=1), _spec(tmp_path, partition="p", time="unlimited"))
    assert result.runner_metadata["final_state"] == "UNKNOWN"
    assert result.runner_metadata["last_state_read"] is None
    assert "PENDING" not in str(result.runner_error)


def test_a_state_that_comes_back_starts_the_count_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SBATCH_TIMELIMIT", raising=False)

    class _Outage(_Forgotten):
        def run(self, argv: list[str], *a: Any, **k: Any) -> subprocess.CompletedProcess[bytes]:
            if Path(str(argv[0])).name == "scontrol":
                # Unreadable for 3000 s, readable once, unreadable for 3000 s, done.
                if self.now in (0.0, 3600.0):
                    return subprocess.CompletedProcess(argv, 0, b"JobState=RUNNING", b"")
                if self.now >= 7200.0:
                    done = b"JobState=COMPLETED ExitCode=0:0"
                    return subprocess.CompletedProcess(argv, 0, done, b"")
                return subprocess.CompletedProcess(argv, 1, b"", b"down")
            return super().run(argv, *a, **k)

    fake = _Outage()
    result = _run(fake, _spec(tmp_path, partition="p", time="unlimited"))
    assert result.runner_status == "completed" and result.exit_code == 0
    assert fake.cancelled_at == -1.0


@pytest.mark.parametrize("name", ["x[1-5]", "x[1]", "sweep[1-10]%2", "x[1,3]"])
def test_an_lsf_job_array_is_refused(tmp_path: Path, name: str) -> None:
    with patch("subprocess.run") as run:
        result = LSFRunner().run(_spec(tmp_path, job_name=name))
    assert result.runner_status == "failed_setup" and result.exit_code == 127
    assert "job array" in str(result.runner_error)
    run.assert_not_called()


def test_an_lsf_job_name_without_brackets_is_submitted(tmp_path: Path) -> None:
    refused = subprocess.CompletedProcess(["bsub"], 1, b"", b"no queue")
    with patch("subprocess.run", return_value=refused) as run:
        result = LSFRunner().run(_spec(tmp_path, job_name="train-1.5_%J"))
    assert run.call_count == 1
    assert b"#BSUB -J train-1.5_%J\n" in run.call_args.kwargs["input"]
    assert result.runner_status == "failed_setup" and result.exit_code == 125
