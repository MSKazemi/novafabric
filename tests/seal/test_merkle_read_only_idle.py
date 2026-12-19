"""A log with no ``-wal`` is read in place, and a read a writer overtakes is repeated.

In place means ``immutable=1``: no locks and no copy, so its cost does not grow with
the log. SQLite then never notices a change itself; each read is checked against the
file as it was opened.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from novafabric import _sqlite_snapshot
from novafabric.trust.novaseal import merkle
from novafabric.trust.novaseal.merkle import MerkleLog


def _append(db: Path, count: int) -> None:
    """Append as another writer would: connect, write, disconnect (which checkpoints)."""
    log = MerkleLog(db)
    for i in range(count):
        log.append({"note": "x" * 2000, "i": i})
    log.close()


@pytest.fixture
def idle(tmp_path: Path) -> Path:
    db = tmp_path / "log.db"
    _append(db, 20)
    return db


def _no_copy(db: Path) -> None:
    raise AssertionError("an idle log was copied")


def test_an_idle_log_is_read_in_place(idle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_sqlite_snapshot, "_open_snapshot", _no_copy)
    before = (idle.stat().st_mtime_ns, idle.read_bytes())

    log = MerkleLog(idle, read_only=True)
    result = log.verify_consistency()
    log.close()

    assert result.consistent and result.leaf_count == 20
    assert [p.name for p in idle.parent.iterdir()] == ["log.db"]
    assert (idle.stat().st_mtime_ns, idle.read_bytes()) == before


def test_a_read_after_a_writer_has_been_and_gone_sees_the_new_state(idle: Path) -> None:
    log = MerkleLog(idle, read_only=True)
    assert log.verify_consistency().leaf_count == 20
    _append(idle, 30)

    result = log.verify_consistency()
    log.close()

    assert result.consistent, result.errors
    assert result.leaf_count == 50


@pytest.mark.parametrize("appends", [1, 100], ids=["once", "on every attempt"])
def test_a_read_a_writer_overtakes_is_repeated(
    idle: Path, monkeypatch: pytest.MonkeyPatch, appends: int
) -> None:
    """The writer strikes between the two queries of one check."""
    real, struck = merkle.compute_root, []

    def overtaken(hashes: Sequence[str], **kwargs: int) -> str:
        if len(struck) < appends and not getattr(overtaken, "writing", False):
            overtaken.writing = True  # type: ignore[attr-defined]
            struck.append(True)
            _append(idle, 5)
            overtaken.writing = False  # type: ignore[attr-defined]
        return real(hashes, **kwargs)

    log = MerkleLog(idle, read_only=True)
    monkeypatch.setattr(merkle, "compute_root", overtaken)

    result = log.verify_consistency()
    log.close()

    assert result.consistent, result.errors
    # One strike: repeated in place. A strike per attempt: the last one reads a copy.
    assert len(struck) == min(appends, 3)
    assert result.leaf_count == 20 + 5 * min(appends, 2)


def test_an_error_from_an_unchanged_log_is_raised_not_retried(idle: Path) -> None:
    reader = _sqlite_snapshot.NoWriteReader(idle)
    calls = []

    def broken(connection: object) -> None:
        calls.append(True)
        raise ValueError("damaged entry")

    with pytest.raises(ValueError, match="damaged entry"):
        reader.read(broken)
    reader.close()

    assert len(calls) == 1


def test_a_writer_that_connects_during_an_in_place_read_keeps_its_locks(idle: Path) -> None:
    """Closing the reader must not drop the locks of a writer in this process."""
    log = MerkleLog(idle, read_only=True)
    log.verify_consistency()
    writer = MerkleLog(idle)
    try:
        writer.append({"i": 1})
        log.close()
        # Another process opens and closes the log; with the writer's lock held it is
        # not the last user, so it must leave the WAL alone.
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
                " c.execute('SELECT count(*) FROM leaves'); c.close()",
                str(idle),
            ],
            check=True,
            timeout=60,
        )
        assert Path(f"{idle}-wal").exists()
    finally:
        writer.close()


def _rewrite(db: Path, offset: int, data: bytes) -> None:
    """Write *data* at *offset* in place, then put the access and modification times back."""
    before = db.stat()
    with open(db, "r+b") as handle:
        handle.seek(offset)
        handle.write(data)
    os.utime(db, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = db.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )


def test_a_page_rewritten_with_the_same_size_and_mtime_is_read_again(idle: Path) -> None:
    # Every match, not the first: a page split can leave a dead copy of an entry in a
    # page's unused space (it does with SQLite 3.53), and rewriting that changes nothing.
    offsets = [m.end() for m in re.finditer(rb'"note":"', idle.read_bytes())]
    assert len(offsets) >= 20
    reader = _sqlite_snapshot.NoWriteReader(idle)
    notes: list[str] = []

    def query(connection: sqlite3.Connection) -> None:
        rows = connection.execute("SELECT entry_json FROM leaves ORDER BY leaf_index")
        notes.append("".join(entry for (entry,) in rows))
        if len(notes) == 1:  # SQLite now holds the old page in its cache
            for offset in offsets:
                _rewrite(idle, offset, b"y")

    reader.read(query)
    reader.close()

    assert len(notes) == 2, "the rewrite was not noticed"
    assert notes[0].count('"note":"y') == 0
    assert notes[1].count('"note":"y') == 20, "the second read was answered from the old pages"


def test_the_change_counter_is_part_of_what_is_compared(idle: Path) -> None:
    before = _sqlite_snapshot._idle_state(idle)
    assert before is not None
    _rewrite(idle, 24, b"\xff\xff\xff\xff")
    after = _sqlite_snapshot._idle_state(idle)

    assert after is not None
    assert after.counter == b"\xff\xff\xff\xff" != before.counter
