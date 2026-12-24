"""The requeue proof of the Slurm test bed, rehearsed without Slurm.

The job script and ``requeue_check.py`` are the real ones, and so are the capsules. Slurm's
variables are set by hand, as Slurm 23.11 sets them, so this shows that the script checks
what it says, not that the test bed works.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

import novafabric

BED = Path(__file__).resolve().parents[2] / "deploy" / "hpc" / "slurm-testbed"
SRC = str(Path(novafabric.__file__).parents[1])


@pytest.fixture(scope="module")
def requeued(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("requeue")
    for folder in ("runs", "attempts"):
        (base / folder).mkdir()
    nova = base / "nova"
    nova.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -c "from novafabric.cli.main import app; app()" "$@"\n'
    )
    nova.chmod(0o755)
    script = (BED / "requeue.sh").read_text(encoding="utf-8")
    match = re.search(r"cat > \$P/job\.sh\" <<'JOB'\n(.*?)^JOB$", script, re.M | re.S)
    assert match
    job = match[1]
    for real, here in (("/shared/venv/bin/nova", str(nova)), ("/usr/bin/python3", sys.executable),
                       ("sleep 600", "true")):
        assert real in job
        job = job.replace(real, here)
    (base / "job.sh").write_text(job)
    for slurm in ({}, {"SLURM_RESTART_COUNT": "1"}):
        done = subprocess.run(
            ["bash", str(base / "job.sh"), str(base)],
            env={**_env(base), "SLURM_JOB_ID": "71", **slurm},
            capture_output=True, text=True, timeout=300, check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    return base


def _env(base: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(base), "PYTHONPATH": SRC,
            "NOVAFABRIC_HOME": str(base / "home")}


def _check(base: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BED / "requeue_check.py"), str(base), "71"],
        env=_env(base), capture_output=True, text=True, timeout=300, check=False,
    )


def test_two_attempts_of_one_job_are_told_apart(requeued: Path) -> None:
    done = _check(requeued)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("PASS: ") == 3


def test_a_second_attempt_without_a_count_fails_the_proof(requeued: Path) -> None:
    (manifest,) = (
        p for p in requeued.glob("runs/*/capsule.yaml") if "restart_count" in p.read_text()
    )
    before = manifest.read_text()
    manifest.write_text(re.sub(r"^ +restart_count: 1\n", "", before, flags=re.M))
    try:
        done = _check(requeued)
    finally:
        manifest.write_text(before)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: restart count in the second capsule" in done.stdout
