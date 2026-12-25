"""The ranks case of the Slurm test bed, rehearsed without Slurm or MLflow.

The capture script, the job that kills a capture and ``ranks_check.py`` are the real ones, and
so are the capsules and their seals. Slurm's variables, its signal and the MLflow server and
client are stand-ins, so this shows that the script checks what it says, not that the test
bed works.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from deploy.test_slurm_testbed_offline_mlflow import BED, Bed, _executable

FILES = ("payload.py", "capture.sh", "killed.job")
JOBS = {"ranks": "71", "stopped": "72", "killed": "73"}


def _script(name: str) -> str:
    text = (BED / "ranks.sh").read_text(encoding="utf-8")
    match = re.search(rf"cat > \$P/{re.escape(name)}\" <<'(\w+)'\n(.*?)^\1$", text, re.M | re.S)
    assert match, name
    return match[2]


def _check(bed: Bed, action: str) -> list[str]:
    # sys.executable is what the check looks beside for ``nova`` and ``mlflow``.
    start = (f"import runpy, sys; sys.executable = {str(bed.bin / 'python')!r}; "
             f"sys.path.insert(0, {str(BED)!r}); "
             f"sys.argv = ['check', {action!r}, {str(bed.base)!r}]; "
             f"runpy.run_path({str(BED / 'ranks_check.py')!r}, run_name='__main__')")
    return [sys.executable, "-c", start]


def _stop_half_way(bed: Bed, env: dict[str, str]) -> int:
    """``scancel --signal=TERM --full``: the signal goes to nova and to its workload."""
    capture = subprocess.Popen(
        ["bash", str(bed.base / "capture.sh"), str(bed.base), "stopped", "1"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    deadline = time.monotonic() + 120
    while not (bed.base / "started" / "stopped").exists():
        assert time.monotonic() < deadline and capture.poll() is None
        time.sleep(0.05)
    os.killpg(capture.pid, signal.SIGTERM)
    return capture.wait(timeout=120)


@pytest.fixture(scope="module")
def captured(tmp_path_factory: pytest.TempPathFactory) -> Bed:
    bed = Bed(tmp_path_factory.mktemp("ranks"))
    for folder in ("jobs", "attempts", "started", "measured"):
        (bed.base / folder).mkdir()
    for name, job in JOBS.items():
        (bed.base / "jobs" / name).write_text(job + "\n")
    for name in FILES:
        text = _script(name)
        for real, here in (("/shared/venv/bin/nova", bed.bin / "nova"),
                           ("/usr/bin/python3", sys.executable)):
            text = text.replace(real, str(here))
        (bed.base / name).write_text(text)
    _executable(bed.bin / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    sealed = bed.run(str(bed.bin / "nova"), "seal", "init", NOVAFABRIC_HOME=str(bed.base / "seal"))
    assert sealed.returncode == 0, sealed.stderr

    def rank(attempt: str, number: int) -> None:
        restart = {"SLURM_RESTART_COUNT": "1"} if attempt == "2" else {}
        done = bed.run(
            "bash", str(bed.base / "capture.sh"), str(bed.base), "ranks", attempt,
            SLURM_JOB_ID=JOBS["ranks"], SLURM_NTASKS="4", SLURM_PROCID=str(number),
            SLURMD_NODENAME="c1" if number < 2 else "c2", **restart,
        )
        assert done.returncode == 0, done.stdout + done.stderr

    def measure(ranks: str, number: str) -> None:
        done = bed.run(*_check(bed, "measure"), SLURM_NTASKS=ranks, SLURM_PROCID=number,
                       TESTBED_ROUNDS="1")
        assert done.returncode == 0, done.stdout + done.stderr

    with ThreadPoolExecutor(4) as pool:
        work = [pool.submit(rank, a, n) for a in "12" for n in range(4)]
        work += [pool.submit(measure, r, str(n)) for r in "14" for n in range(int(r))]
        stopped = pool.submit(_stop_half_way, bed, {**bed.env, "SLURM_JOB_ID": JOBS["stopped"]})
        killed = pool.submit(bed.run, "bash", str(bed.base / "killed.job"), str(bed.base),
                             SLURM_JOB_ID=JOBS["killed"])
        for item in work:
            item.result()
        assert stopped.result() == 128 + signal.SIGTERM
        assert killed.result().returncode == 0, killed.result().stderr
    return bed


def _publish(bed: Bed) -> subprocess.CompletedProcess[str]:
    return bed.run(*_check(bed, "publish"))


def test_ranks_a_requeue_and_stopped_captures_are_checked_and_published(captured: Bed) -> None:
    done = _publish(captured)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("PASS: ") == 7, done.stdout
    lines = [line for line in done.stdout.splitlines() if line.startswith("MEASURED: ")]
    one, four, publish = (json.loads(line.removeprefix("MEASURED: ")) for line in lines)
    assert (one["ranks_at_once"], one["pairs"]) == (1, 1)
    assert (four["ranks_at_once"], four["pairs"]) == (4, 4)
    assert publish["capsules"] == 9


def test_a_capsule_that_claims_a_rank_fails_the_proof(captured: Bed) -> None:
    path = sorted(captured.base.glob("runs/ranks/*/capsule.yaml"))[0]
    before = path.read_text()
    path.write_text(before + "rank: 0\n")
    try:
        done = _publish(captured)
    finally:
        path.write_text(before)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: rank fields in the capsule of rank" in done.stdout


def test_a_missing_rank_fails_the_proof(captured: Bed, tmp_path: Path) -> None:
    # Folders only: a publish leaves its hidden lock file beside each capsule, and that sorts first.
    capsule = sorted(p for p in (captured.base / "runs" / "ranks").iterdir() if p.is_dir())[0]
    shutil.move(capsule, tmp_path / capsule.name)
    try:
        done = _publish(captured)
    finally:
        shutil.move(tmp_path / capsule.name, capsule)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: one capsule for each rank" in done.stdout


def test_a_killed_capture_that_looks_finished_fails_the_proof(captured: Bed) -> None:
    (killed,) = (p for p in (captured.base / "runs" / "killed").iterdir() if p.is_dir())
    (killed / "capsule.yaml").write_text("status: success\n")
    try:
        done = _publish(captured)
    finally:
        (killed / "capsule.yaml").unlink()
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: a manifest after SIGKILL" in done.stdout


def test_the_testbeds_run_includes_the_ranks_and_the_version_is_found() -> None:
    body = (BED / "testbed.sh").read_text(encoding="utf-8").split("cmd_test() {", 1)[1]
    assert 'bash "$HERE/ranks.sh"' in body.split("\n}\n", 1)[0]
    found = subprocess.run(
        ["sed", "-n", "s/^MLFLOW_VERSION=//p", str(BED / "offline-mlflow.sh")],
        capture_output=True, text=True, check=True,
    )
    assert re.fullmatch(r"\d+\.\d+\.\d+\n", found.stdout)
