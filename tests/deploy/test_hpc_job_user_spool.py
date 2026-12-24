"""The Slurm prolog and epilog as root, with the spool of an ordinary user.

They give the job's directory to its user and never act on what is inside it. That needs
root and several users, so the cases are in ``hpc_job_user_spool.sh``, run in a container.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from _docker_image import docker_daemon_answers, run_docker

REPO = Path(__file__).resolve().parents[2]
HPC = REPO / "deploy" / "hpc"
CASES = Path(__file__).with_name("hpc_job_user_spool.sh")


def _testbed_image() -> str:
    """The image the Slurm test bed is built from, so there is one pin to update."""
    dockerfile = (HPC / "slurm-testbed" / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^FROM (ubuntu:\S+) AS node$", dockerfile, re.MULTILINE)
    assert match
    return match.group(1)


@pytest.mark.container
@pytest.mark.parametrize("shell", ["dash", "bash"])
def test_the_spool_belongs_to_the_jobs_user_and_root_stays_out(shell: str) -> None:
    if not docker_daemon_answers():
        pytest.skip("no Docker daemon")
    image = _testbed_image()
    result = run_docker(
        "run", "--rm", "--network", "none",
        "-v", f"{HPC}:/hpc:ro", "-v", f"{CASES}:/cases.sh:ro",
        "--tmpfs", "/mnt/spool/9:uid=2001,mode=0700", "--tmpfs", "/mnt/full:nr_inodes=8,mode=0755",
        image, "sh", "/cases.sh", shell,
        timeout=180, check=False, image=image,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS [{shell}]" in result.stdout


def test_both_scripts_check_the_base_in_the_same_way() -> None:
    parts = [
        re.search(
            r"^# --- same in prolog\.sh and epilog\.sh ---$.*?^# --- end of the common part ---$",
            (HPC / name).read_text(encoding="utf-8"),
            re.MULTILINE | re.DOTALL,
        )
        for name in ("prolog.sh", "epilog.sh")
    ]
    assert parts[0] and parts[1]
    assert parts[0].group() == parts[1].group()
