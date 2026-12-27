"""A batch job's log files are kept up to the same cap as the local runner's output."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import LSFRunner, PBSRunner, SlurmRunner, _local
from novafabric.runners._types import RunnerJobSpec

CAP = 8


def _fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
    replies = {
        "sbatch": b"7\n",
        "scontrol": b"JobState=COMPLETED ExitCode=0:0",
        "qsub": b"7.server\n",
        "qstat": b"job_state = F\nExit_status = 0\n",
        "bsub": b"Job <7> is submitted to queue <normal>.\n",
        "bjobs": b"7 u DONE normal h h job Oct 24 10:00\n",
    }
    return subprocess.CompletedProcess(argv, 0, replies.get(argv[0], b""), b"")


@pytest.mark.parametrize(
    ("runner", "logs"),
    [
        (SlurmRunner(), ("slurm-7.out", "slurm-7.err")),
        (PBSRunner(), ("stdout.01RUN.log", "stderr.01RUN.log")),
        (LSFRunner(), ("stdout.7.log", "stderr.7.log")),
    ],
    ids=["slurm", "pbs", "lsf"],
)
def test_job_logs_are_capped_and_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any, logs: tuple[str, str]
) -> None:
    monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", CAP)
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / logs[0]).write_bytes(b"0123456789abc")  # 5 bytes over
    (capsule / logs[1]).write_bytes(b"01234567")  # exactly the cap

    with patch("subprocess.run", side_effect=_fake):
        result = runner.run(RunnerJobSpec(
            run_id="01RUN", command=["true"], capsule_dir=capsule, env={},
            runner_options={"partition": "p"},
        ))

    assert result.runner_metadata["incomplete_streams"] == ["stdout"]
    assert result.stdout == (
        b"01234567\n[novafabric] 5 byte(s) of stdout not kept "
        b"(capture keeps the first 8)\n"
    )
    assert result.stderr == b"01234567"
