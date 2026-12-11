"""The Slurm job runs where ``nova capture`` was run, like the local, LSF and PBS jobs."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import SlurmRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec


def _run_job_for_real(spec: RunnerJobSpec) -> RunnerJobResult:
    """``SlurmRunner.run`` against a fake ``sbatch`` that executes the script as Slurm
    would: in ``--chdir``, with ``--output`` / ``--error`` resolved against it."""
    real_run = subprocess.run
    code = {"job": 1}  # the job fails if its output files cannot be opened

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "sbatch":
            flags = dict(a.split("=", 1) for a in argv[1:] if "=" in a)
            job_dir = Path.cwd() / flags["--chdir"]
            out = job_dir / flags["--output"].replace("%j", "7")
            err = job_dir / flags["--error"].replace("%j", "7")
            if out.parent.is_dir():
                with out.open("wb") as o, err.open("wb") as e:
                    code["job"] = real_run(
                        ["/bin/sh"], input=kw["input"], cwd=job_dir, stdout=o, stderr=e,
                        env={"PATH": os.environ["PATH"]}, timeout=30, check=False,
                    ).returncode
            return subprocess.CompletedProcess(argv, 0, b"7\n", b"")
        if argv[0] == "scontrol" and "job" in argv:
            state = "COMPLETED" if code["job"] == 0 else "FAILED"
            reply = f"JobState={state} ExitCode={code['job']}:0".encode()
            return subprocess.CompletedProcess(argv, 0, reply, b"")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    with patch("subprocess.run", side_effect=fake):
        return SlurmRunner().run(spec)


@pytest.mark.parametrize("store", ["relative", "absolute"])
def test_a_relative_script_path_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "agent.py").write_text("print('agent ran')\n")
    monkeypatch.chdir(project)
    base = Path("runs") if store == "relative" else tmp_path / "store"
    capsule = base / "01RUN"
    capsule.mkdir(parents=True)

    result = _run_job_for_real(RunnerJobSpec(
        run_id="01RUN",
        command=[sys.executable, "agent.py"],
        capsule_dir=capsule,
        env={},
        runner_options={"partition": "p"},
    ))

    assert result.exit_code == 0, result.stderr
    assert result.stdout == b"agent ran\n"


def test_capture_paths_in_the_job_do_not_depend_on_its_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    capsule = Path("runs") / "01RUN"
    capsule.mkdir(parents=True)

    result = _run_job_for_real(RunnerJobSpec(
        run_id="01RUN",
        command=["sh", "-c", "cd / && echo $NOVAFABRIC_CAPSULE_DIR && echo $PYTHONPATH"],
        capsule_dir=capsule,
        env={},
        runner_options={"partition": "p"},
    ))

    absolute = str(tmp_path / "runs" / "01RUN")
    assert result.stdout.decode().splitlines() == [absolute, absolute]
