"""A read-only open of a log with a pending WAL leaves every file beside it as it was.

``mode=ro`` alone creates the ``-shm`` index when only ``-wal`` is left, and writes
read marks into an existing one. So such a log is read from a private copy.

The copy has its own trap: closing *any* descriptor of a file drops every POSIX lock
the process holds on it, SQLite's included. A log this process is writing must keep
its locks, or another process takes itself for the last user and deletes the WAL.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from novafabric.trust.novaseal.merkle import MerkleError, MerkleLog


def _entry(i: int) -> dict[str, object]:
    return {"capsule_id": f"{i:064x}", "keyid": "k", "i": i}


def _files(directory: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()}


def _leaves(db: Path) -> int:
    log = MerkleLog(db, read_only=True)
    try:
        result = log.verify_consistency()
    finally:
        log.close()
    assert result.consistent, result.errors
    return result.leaf_count


@pytest.fixture
def written(tmp_path: Path) -> Path:
    """A directory holding a log whose writer is still connected."""
    logs = tmp_path / "logs"
    logs.mkdir()
    return logs


def test_an_open_writers_side_files_are_neither_written_nor_touched(written: Path) -> None:
    writer = MerkleLog(written / "log.db")
    try:
        for i in range(4):
            writer.append(_entry(i))
        before = _files(written)

        assert _leaves(written / "log.db") == 4
        assert _files(written) == before
    finally:
        writer.close()


def test_a_log_left_with_only_its_wal_gains_no_shm(written: Path, tmp_path: Path) -> None:
    """A writer that died: its leaves are in ``-wal`` and no index was left behind."""
    live = tmp_path / "live.db"
    writer = MerkleLog(live)
    try:
        for i in range(3):
            writer.append(_entry(i))
        shutil.copy(live, written / "log.db")
        shutil.copy(f"{live}-wal", written / "log.db-wal")
    finally:
        writer.close()
    before = _files(written)

    assert _leaves(written / "log.db") == 3
    assert _files(written) == before
    assert sorted(before) == ["log.db", "log.db-wal"]


def test_reading_leaves_this_processs_writer_its_locks(written: Path) -> None:
    db = written / "log.db"
    writer = MerkleLog(db)
    try:
        writer.append(_entry(0))
        assert _leaves(db) == 1

        # Another process opens and closes the log. Were our lock gone, it would be
        # the last user, checkpoint, and delete the WAL the writer still appends to.
        other = (
            "import sqlite3, sys\n"
            "c = sqlite3.connect(sys.argv[1])\n"
            "c.execute('SELECT count(*) FROM leaves').fetchone()\n"
            "c.close()\n"
        )
        subprocess.run([sys.executable, "-I", "-c", other, str(db)], check=True, timeout=60)

        assert Path(f"{db}-wal").exists()
        writer.append(_entry(1))
        assert _leaves(db) == 2
    finally:
        writer.close()


def test_the_private_copy_is_removed(
    written: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    writer = MerkleLog(written / "log.db")
    try:
        writer.append(_entry(0))
        assert _leaves(written / "log.db") == 1
    finally:
        writer.close()

    assert list(scratch.iterdir()) == []


def test_a_linked_wal_is_not_followed(written: Path, tmp_path: Path) -> None:
    db = written / "log.db"
    writer = MerkleLog(db)
    writer.append(_entry(0))
    writer.close()
    (tmp_path / "elsewhere").write_bytes(b"not a wal")
    Path(f"{db}-wal").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(MerkleError, match="cannot be read"):
        MerkleLog(db, read_only=True)
