"""What the connection a server holds on the registry does to copies of ``registry.db``.

It keeps ``-wal`` alive: a copy missed recent commits, and a saved file put back was undone
by the old WAL. An idle registry is now whole in its one file. The files are read by another
process here, as ``cp`` and an operator's ``sqlite3`` are.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from novafabric.registry import hold
from novafabric.registry.hold import registry_held_open
from novafabric.registry.store import get_connection

_READ = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
print(conn.execute("PRAGMA integrity_check").fetchone()[0],
      *(r[0] for r in conn.execute("SELECT DISTINCT substr(x, 1, 1) FROM t ORDER BY 1")))
"""

_COMMIT = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("INSERT INTO t VALUES (?)", (sys.argv[2],))
conn.commit()
conn.close()
"""


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hold, "POLL_S", 0.05)


def _put(db: Path, value: str, rows: int = 1) -> None:
    conn = get_connection(db)
    conn.execute("CREATE TABLE IF NOT EXISTS t (x)")
    conn.executemany("INSERT INTO t VALUES (?)", [(value * 500,)] * rows)
    conn.commit()
    conn.close()


def _read(db: Path) -> str:
    done = subprocess.run(
        [sys.executable, "-c", _READ, str(db)], capture_output=True, text=True, check=False
    )
    return (done.stdout or done.stderr).strip()


def _until(what: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not what():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def _side(db: Path, end: str) -> Path:
    return db.with_name(db.name + end)


def _wal_is_empty(db: Path) -> bool:
    return _side(db, "-wal").exists() and _side(db, "-wal").stat().st_size == 0


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_copy_of_an_idle_registry_has_every_commit(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        _put(db, "b")
        _until(lambda: _wal_is_empty(db))
        shutil.copyfile(db, tmp_path / "copy.db")
        assert _side(db, "-shm").exists()  # what lets a full volume be read
    assert _read(tmp_path / "copy.db") == "ok a b"


def test_an_open_transaction_is_waited_for_and_kept(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        writer = get_connection(db)
        writer.execute("INSERT INTO t VALUES ('b')")
        _put_failed = sqlite3.connect(db, timeout=0)
        with pytest.raises(sqlite3.OperationalError):
            _put_failed.execute("BEGIN IMMEDIATE")  # the writer has the lock
        _put_failed.close()
        time.sleep(0.4)  # several looks
        writer.commit()
        writer.close()
        _until(lambda: _wal_is_empty(db))
    assert _read(db) == "ok a b"


@pytest.mark.parametrize("put_back", [shutil.copyfile, shutil.move], ids=["cp", "mv"])
@pytest.mark.parametrize(
    ("saved_rows", "rows"), [(3000, 1), (1, 3000), (1, 1)], ids=["larger", "smaller", "same"]
)
def test_a_saved_file_put_back_over_an_idle_registry_stays(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    put_back: Callable[[Path, Path], Any],
    saved_rows: int,
    rows: int,
) -> None:
    db, saved = tmp_path / "registry.db", tmp_path / "saved.db"
    _put(db, "a", rows)
    _put(saved, "s", saved_rows)
    with registry_held_open(db):
        _put(db, "b")
        _until(lambda: _wal_is_empty(db))
        put_back(saved, db)
        _until(lambda: bool(_errors(caplog)))
        _until(lambda: _read(db) == "ok s")
        _put(db, "z")
        assert not _side(db, "-wal").exists()  # not held again: each writer empties its own
    assert _read(db) == "ok s z"
    assert len(_errors(caplog)) == 1
    assert "Stop the server" in _errors(caplog)[0]


def test_the_error_names_the_files_beside_a_linked_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(hold, "POLL_S", 60)
    real, saved = tmp_path / "data.db", tmp_path / "saved.db"
    link = tmp_path / "registry.db"
    _put(real, "a")
    _put(saved, "s")
    link.symlink_to(real)
    with registry_held_open(link):
        shutil.move(saved, real)
    assert "delete data.db-wal and data.db-shm" in _errors(caplog)[0]


def test_the_old_content_is_not_written_over_a_new_file_at_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With commits still in the WAL. The next reader applies them: SQLite cannot know."""
    monkeypatch.setattr(hold, "POLL_S", 60)
    db, saved = tmp_path / "registry.db", tmp_path / "saved.db"
    _put(db, "a")
    _put(saved, "s")
    content = saved.read_bytes()
    with registry_held_open(db):
        _put(db, "b")
        assert _side(db, "-wal").stat().st_size
        shutil.move(saved, db)
    assert db.read_bytes() == content
    assert "was replaced" in _errors(caplog)[0]
    for end in ("-wal", "-shm"):  # what the message asks for
        _side(db, end).unlink(missing_ok=True)
    assert _read(db) == "ok s"


def test_a_removed_registry_is_reported_and_usable_when_it_is_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        _until(lambda: _side(db, "-shm").exists())
        db.rename(tmp_path / "away.db")
        _until(lambda: bool(_errors(caplog)))
        time.sleep(0.3)
        assert not db.exists()  # never created again
        for end in ("-wal", "-shm"):
            _side(db, end).unlink(missing_ok=True)
        (tmp_path / "away.db").rename(db)
        _put(db, "b")
        time.sleep(0.3)
    assert _read(db) == "ok a b"
    assert len(_errors(caplog)) == 1
    assert "was removed" in _errors(caplog)[0]


def test_a_checkpoint_that_fails_is_tried_again_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Full:
        tries = 0

        def execute(self, sql: str) -> None:
            Full.tries += 1
            raise sqlite3.OperationalError("database or disk is full")

    db = tmp_path / "registry.db"
    _put(db, "a")
    keep = get_connection(db)
    _put(db, "b")
    held = hold._Hold(db)
    held.open()
    real, held._conn = held._conn, Full()  # type: ignore[assignment]
    for _ in range(5):
        held.look()
    assert Full.tries == 1
    monkeypatch.setattr(hold.time, "monotonic", lambda: held._retry_at)
    held._conn = real
    keep.close()
    held.look()
    assert _wal_is_empty(db)
    held.close()


def test_ordinary_writes_are_never_taken_for_a_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(hold, "POLL_S", 0.001)
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        for number in range(150):
            conn = get_connection(db)
            conn.execute("INSERT INTO t VALUES ('b')")
            conn.commit()
            if number % 3 == 0:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            conn.close()
    assert _errors(caplog) == []
    assert _read(db) == "ok a b"


@pytest.mark.parametrize("poll", [0.05, 60], ids=["seen-while-running", "seen-at-the-stop"])
def test_commits_after_the_side_files_were_deleted_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, poll: float
) -> None:
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        _until(lambda: _wal_is_empty(db))
        monkeypatch.setattr(hold, "POLL_S", poll)
        time.sleep(0.2)  # the wait that has begun still has the old length
        for end in ("-wal", "-shm"):
            _side(db, end).unlink()
        if poll < 1:
            _until(lambda: bool(_errors(caplog)))
        for value in "bcde":  # as `nova` in a terminal does, with a new WAL of its own
            subprocess.run([sys.executable, "-c", _COMMIT, str(db), value], check=True)
    assert _read(db) == "ok a b c d e"
    assert len(_errors(caplog)) == 1
    assert "-wal or -shm file" in _errors(caplog)[0]


def test_a_file_restored_after_the_side_files_were_deleted_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(hold, "POLL_S", 60)
    db, saved = tmp_path / "registry.db", tmp_path / "saved.db"
    _put(db, "a")
    _put(saved, "s")
    with registry_held_open(db):
        _put(db, "b")
        assert _side(db, "-wal").stat().st_size
        for end in ("-wal", "-shm"):
            _side(db, end).unlink()
        shutil.copyfile(saved, db)
    assert db.read_bytes() == saved.read_bytes()
    assert _read(db) == "ok s"
    assert len(_errors(caplog)) == 1


def test_the_old_commits_are_not_written_into_a_new_file_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The hold does not open the new file: that would apply the old WAL to it."""
    monkeypatch.setattr(hold, "POLL_S", 0.3)
    db, saved = tmp_path / "registry.db", tmp_path / "saved.db"
    _put(db, "a")
    _put(saved, "s")
    content = saved.read_bytes()
    with registry_held_open(db):
        _put(db, "b")
        assert _side(db, "-wal").stat().st_size
        shutil.move(saved, db)
        _until(lambda: bool(_errors(caplog)))
        time.sleep(1.5)  # five looks
        assert db.read_bytes() == content
    assert db.read_bytes() == content
    assert len(_errors(caplog)) == 1


def test_a_stop_right_after_a_commit_leaves_one_whole_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hold, "POLL_S", 60)
    db = tmp_path / "registry.db"
    _put(db, "a")
    with registry_held_open(db):
        _put(db, "b")
        assert _side(db, "-wal").stat().st_size
    assert not _side(db, "-wal").exists()
    assert _read(db) == "ok a b"
