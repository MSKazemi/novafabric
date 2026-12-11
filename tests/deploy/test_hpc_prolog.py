"""``deploy/hpc/prolog.sh``: a spool it cannot create must not fail the job.

A non-zero Slurm prolog exit drains the node and requeues the job held, so the
script promises to always exit 0.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

PROLOG = Path(__file__).resolve().parents[2] / "deploy" / "hpc" / "prolog.sh"


def _run(
    spool_base: Path, *, bin_dir: Path | None = None, **extra: str
) -> subprocess.CompletedProcess[str]:
    path = "/usr/bin:/bin" if bin_dir is None else f"{bin_dir}:/usr/bin:/bin"
    env = {
        "PATH": path,
        **extra,
        "HOME": os.fspath(spool_base.parent),
        "SLURM_JOB_ID": "4242",
        "NOVAFABRIC_SPOOL_BASE": os.fspath(spool_base),
    }
    return subprocess.run(
        ["sh", os.fspath(PROLOG)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_writes_the_job_config(tmp_path: Path) -> None:
    result = _run(tmp_path / "spool")
    assert result.returncode == 0, result.stderr
    conf = (tmp_path / "spool" / "4242" / "novafabric-job.conf").read_text(encoding="utf-8")
    assert "job_id=4242" in conf


def test_unusable_spool_does_not_drain_the_node(tmp_path: Path) -> None:
    # A regular file where the base directory should be: mkdir fails for any user.
    not_a_dir = tmp_path / "spool"
    not_a_dir.write_text("", encoding="utf-8")
    result = _run(not_a_dir)
    assert result.returncode == 0, result.stderr
    assert "without a NovaFabric spool" in result.stderr


HUB_SOURCE = (
    PROLOG.parents[2] / "collector" / "cmd" / "novafabric-hpc-hub" / "main.go"
)

#: Records its arguments, one per line, as the hub would receive them.
FAKE_HUB = """#!/bin/sh
printf '%s\\n' "$@" > "$HUB_ARGV_LOG.tmp"
mv "$HUB_ARGV_LOG.tmp" "$HUB_ARGV_LOG"
"""


def _fake_hub(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    hub = bin_dir / "novafabric-hpc-hub"
    hub.write_text(FAKE_HUB, encoding="utf-8")
    hub.chmod(0o755)
    return bin_dir, tmp_path / "hub-argv"


def _wait_for(path: Path, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return path.exists()


def test_the_hub_is_started_with_flags_it_defines(tmp_path: Path) -> None:
    defined = set(
        re.findall(r'fs\.(?:String|Bool)\("([^"]+)"', HUB_SOURCE.read_text(encoding="utf-8"))
    )
    assert {"cluster-id", "job-id"} <= defined
    bin_dir, argv_log = _fake_hub(tmp_path)
    result = _run(tmp_path / "spool", bin_dir=bin_dir, HUB_ARGV_LOG=os.fspath(argv_log))
    assert result.returncode == 0, result.stderr
    assert _wait_for(argv_log)
    argv = argv_log.read_text(encoding="utf-8").splitlines()
    used = {a[2:].split("=", 1)[0] for a in argv if a.startswith("--")}
    assert used <= defined, used - defined
    assert argv[argv.index("--cluster-id") + 1] == "local"
    assert (tmp_path / "spool" / "4242" / "hpc-hub.pid").read_text().strip().isdigit()


def test_a_linked_spool_directory_is_not_used(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "spool").mkdir()
    (tmp_path / "spool" / "4242").symlink_to(elsewhere)
    bin_dir, argv_log = _fake_hub(tmp_path)
    result = _run(tmp_path / "spool", bin_dir=bin_dir, HUB_ARGV_LOG=os.fspath(argv_log))
    assert result.returncode == 0, result.stderr
    assert "not a directory owned by this user" in result.stderr
    assert list(elsewhere.iterdir()) == []
    assert not _wait_for(argv_log, 0.5)


@pytest.mark.parametrize("name", ["novafabric-job.conf", "hpc-hub.log", "hpc-hub.pid"])
def test_a_linked_spool_file_is_not_written_through(tmp_path: Path, name: str) -> None:
    other = tmp_path / "other"
    other.write_text("untouched\n", encoding="utf-8")
    spool = tmp_path / "spool" / "4242"
    spool.mkdir(parents=True)
    (spool / name).symlink_to(other)
    bin_dir, argv_log = _fake_hub(tmp_path)
    result = _run(tmp_path / "spool", bin_dir=bin_dir, HUB_ARGV_LOG=os.fspath(argv_log))
    assert result.returncode == 0, result.stderr
    assert other.read_text(encoding="utf-8") == "untouched\n"
    assert name in result.stderr
    # Without a usable log or PID file the hub is not started: nothing would stop it.
    assert _wait_for(argv_log, 0.5) == (name == "novafabric-job.conf")
