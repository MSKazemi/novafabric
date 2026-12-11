"""How a batch job that did not finish normally is reported."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import PBSRunner, SlurmRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec


def _spec(tmp_path: Path, **options: object) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir(exist_ok=True)
    return RunnerJobSpec(
        run_id="01RUN", command=["true"], capsule_dir=capsule, env={},
        runner_options=options,
    )


def _slurm(tmp_path: Path, state: str, exit_code: str) -> RunnerJobResult:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        out = b""
        if argv[0] == "sbatch":
            out = b"7\n"
        elif argv[0] == "scontrol" and "job" in argv:
            out = f"JobState={state} ExitCode={exit_code}".encode()
        return subprocess.CompletedProcess(argv, 0, out, b"")

    with patch("subprocess.run", side_effect=fake):
        return SlurmRunner().run(_spec(tmp_path, partition="p"))


@pytest.mark.parametrize(
    "state", ["TIMEOUT", "CANCELLED", "PREEMPTED", "NODE_FAIL", "BOOT_FAIL", "DEADLINE"]
)
def test_slurm_job_ended_by_the_scheduler_is_killed(tmp_path: Path, state: str) -> None:
    result = _slurm(tmp_path, state, "0:0")

    assert (result.exit_code, result.runner_status) == (1, "killed")
    assert result.runner_error and state in result.runner_error


@pytest.mark.parametrize(
    ("state", "exit_code", "expected"),
    [("COMPLETED", "0:0", 0), ("FAILED", "3:0", 3), ("FAILED", "0:0", 1)],
)
def test_slurm_job_that_ran_to_its_end_is_completed(
    tmp_path: Path, state: str, exit_code: str, expected: int
) -> None:
    result = _slurm(tmp_path, state, exit_code)

    assert (result.exit_code, result.runner_status) == (expected, "completed")
    assert result.runner_error is None


def _pbs(
    tmp_path: Path, qstat: bytes = b"job_state = F\nExit_status = 0\n", **options: object
) -> tuple[RunnerJobResult, str]:
    """The result and the job script (empty when ``qsub`` was never run)."""
    script = {"text": ""}

    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "qsub":
            script["text"] = Path(argv[-1]).read_text()
        out = b"7.server\n" if argv[0] == "qsub" else qstat
        return subprocess.CompletedProcess(argv, 0, out, b"")

    with patch("subprocess.run", side_effect=fake):
        result = PBSRunner().run(_spec(tmp_path, **options))
    return result, script["text"]


@pytest.mark.parametrize("value", ["4x", "0", "-1", "1.5", 0])
@pytest.mark.parametrize("option", ["nodes", "ppn"])
def test_pbs_unusable_count_is_a_setup_failure(
    tmp_path: Path, option: str, value: object
) -> None:
    result, script = _pbs(tmp_path, **{option: value})

    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert result.runner_error and option in result.runner_error
    assert script == ""  # nothing was submitted


@pytest.mark.parametrize(
    ("options", "expected"),
    [({}, "nodes=1:ppn=1"), ({"nodes": "", "ppn": ""}, "nodes=1:ppn=1"),
     ({"nodes": "2", "ppn": 4}, "nodes=2:ppn=4")],
)
def test_pbs_counts_reach_the_job_script(
    tmp_path: Path, options: dict[str, object], expected: str
) -> None:
    _, script = _pbs(tmp_path, **options)

    assert f"#PBS -l {expected}\n" in script


@pytest.mark.parametrize(
    ("raw", "expected"), [(-1, 1), (-11, 1), (256, 128), (265, 137), (271, 143)]
)
def test_pbs_special_exit_status_is_killed(tmp_path: Path, raw: int, expected: int) -> None:
    result, _ = _pbs(tmp_path, f"job_state = F\nExit_status = {raw}\n".encode())

    assert (result.exit_code, result.runner_status) == (expected, "killed")
    assert result.runner_error and f"exit status {raw}" in result.runner_error
    assert result.runner_metadata["pbs_exit_status"] == str(raw)


@pytest.mark.parametrize("raw", [0, 3, 137, 255])
def test_pbs_ordinary_exit_status_is_the_exit_code(tmp_path: Path, raw: int) -> None:
    result, _ = _pbs(tmp_path, f"job_state = F\nExit_status = {raw}\n".encode())

    assert (result.exit_code, result.runner_status) == (raw, "completed")
    assert result.runner_error is None
