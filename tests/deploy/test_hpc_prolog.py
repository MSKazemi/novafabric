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

import _fake_logger
import pytest

PROLOG = Path(__file__).resolve().parents[2] / "deploy" / "hpc" / "prolog.sh"


def _run(
    spool_base: Path, *, bin_dir: Path | None = None, **extra: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = bin_dir or spool_base.parent / "bin"
    if not (bin_dir / "logger").exists():
        _fake_logger.install(bin_dir)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "SLURM_CONF": "/none",
        **extra,
        "HOME": os.fspath(spool_base.parent),
        "SLURM_JOB_ID": "4242",
        "SLURM_JOB_UID": str(os.getuid()),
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
    conf = (tmp_path / "spool" / "4242.conf").read_text(encoding="utf-8")
    assert "job_id=4242" in conf
    assert f"spool_dir={tmp_path}/spool/4242\n" in conf
    # The job's own directory starts empty, and is closed to every other user.
    assert list((tmp_path / "spool" / "4242").iterdir()) == []
    assert (tmp_path / "spool" / "4242").stat().st_mode & 0o777 == 0o700


def test_unusable_spool_does_not_drain_the_node(tmp_path: Path) -> None:
    # A regular file where the base directory should be: mkdir fails for any user.
    not_a_dir = tmp_path / "spool"
    not_a_dir.write_text("", encoding="utf-8")
    result = _run(not_a_dir)
    assert result.returncode == 0, result.stderr
    assert "without a NovaFabric spool" in result.stderr
    # Slurm shows the stderr of a prolog that exits 0 only at debug2.
    (told,) = (tmp_path / "bin" / "syslog").read_text(encoding="utf-8").splitlines()
    assert told.startswith("-t novafabric -p daemon.warning -- [prolog] no spool at ")
    assert "without a NovaFabric spool" in told


@pytest.mark.parametrize("then", ["exit 1", "exec sleep 60"], ids=["refuses", "hangs"])
def test_a_syslog_that_does_not_work_holds_nothing_up(tmp_path: Path, then: str) -> None:
    log = _fake_logger.install(tmp_path / "bin", then=then)
    not_a_dir = tmp_path / "spool"
    not_a_dir.write_text("", encoding="utf-8")
    start = time.monotonic()
    result = _run(not_a_dir)
    assert result.returncode == 0, result.stderr
    assert "without a NovaFabric spool" in result.stderr
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    assert time.monotonic() - start < 20


def _base(tmp_path: Path) -> Path:
    """A base that is there already: with a new one the prolog also names /tmp/novafabric, if any."""
    base = tmp_path / "spool"
    base.mkdir()
    base.chmod(0o711)
    return base


@pytest.mark.parametrize("line", ["SlurmdSpoolDir={d}/slurmd", "  slurmdspooldir = {d}/slurmd # x",
                                  "SlurmdSpoolDir={d}/slurmd.%n"])
def test_a_spool_on_slurms_disk_is_named_once(tmp_path: Path, line: str) -> None:
    (tmp_path / "slurmd").mkdir()
    conf = tmp_path / "slurm.conf"
    conf.write_text(f"ClusterName=c\n#SlurmdSpoolDir=/proc\n{line.format(d=tmp_path)}\n", encoding="utf-8")
    base = _base(tmp_path)
    said = [_run(base, SLURM_CONF=str(conf)) for _ in range(2)]
    assert [r.returncode for r in said] == [0, 0]
    assert "is on the same disk as Slurm's SlurmdSpoolDir" in said[0].stderr
    assert said[1].stderr == ""
    assert len((tmp_path / "bin" / "syslog").read_text(encoding="utf-8").splitlines()) == 1
    assert (tmp_path / "spool" / "4242").is_dir()


@pytest.mark.parametrize("elsewhere", ["/proc", "/no/such/directory"])
def test_a_spool_on_another_disk_is_not_named(tmp_path: Path, elsewhere: str) -> None:
    conf = tmp_path / "slurm.conf"
    conf.write_text(f"SlurmdSpoolDir={elsewhere}\n", encoding="utf-8")
    assert _run(_base(tmp_path), SLURM_CONF=str(conf)).stderr == ""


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
    assert "--spool" not in used  # it runs as root and has no business in the job's directory
    assert (tmp_path / "spool" / "4242.hub.pid").read_text().strip().isdigit()


def test_a_link_in_the_place_of_the_jobs_directory_is_moved_aside(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    base = tmp_path / "spool"
    base.mkdir()
    base.chmod(0o755)
    (base / "4242").symlink_to(elsewhere)
    result = _run(base)
    assert result.returncode == 0, result.stderr
    assert "was not this job's; kept as" in result.stderr
    assert list(elsewhere.iterdir()) == []
    assert (base / "4242").is_dir()
    assert not (base / "4242").is_symlink()


def test_a_base_that_others_can_write_to_is_not_used(tmp_path: Path) -> None:
    base = tmp_path / "spool"
    base.mkdir()
    base.chmod(0o1777)
    bin_dir, argv_log = _fake_hub(tmp_path)
    result = _run(base, bin_dir=bin_dir, HUB_ARGV_LOG=os.fspath(argv_log))
    assert result.returncode == 0, result.stderr
    assert "other users can write to it" in result.stderr
    assert "without a NovaFabric spool" in result.stderr
    assert list(base.iterdir()) == []
    assert not _wait_for(argv_log, 0.5)


def test_files_in_the_jobs_directory_are_not_touched(tmp_path: Path) -> None:
    """A requeued job finds its directory again; the names an older prolog used are the job's."""
    other = tmp_path / "other"
    other.write_text("untouched\n", encoding="utf-8")
    spool = tmp_path / "spool" / "4242"
    spool.mkdir(parents=True)
    spool.parent.chmod(0o755)
    names = ["novafabric-job.conf", "hpc-hub.log", "hpc-hub.pid"]
    for name in names:
        (spool / name).symlink_to(other)
    bin_dir, argv_log = _fake_hub(tmp_path)
    result = _run(spool.parent, bin_dir=bin_dir, HUB_ARGV_LOG=os.fspath(argv_log))
    assert result.returncode == 0, result.stderr
    assert _wait_for(argv_log)
    assert other.read_text(encoding="utf-8") == "untouched\n"
    assert sorted(p.name for p in spool.iterdir()) == sorted(names)
