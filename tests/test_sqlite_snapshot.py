"""The no-write SQLite reader: rollback-journal locking, and a bounded wait for WAL copies."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

import pytest

from novafabric import _sqlite_snapshot
from novafabric._sqlite_snapshot import (
    CopyLimit,
    NoWriteReader,
    SnapshotTooLargeError,
    read_without_writing,
)


def _database(path: Path, *, journal_mode: str) -> sqlite3.Connection:
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute(f"PRAGMA journal_mode={journal_mode}")
    writer.execute("CREATE TABLE t (x INTEGER)")
    writer.execute("INSERT INTO t VALUES (1)")
    return writer


def test_a_rollback_journal_database_is_read_under_sqlites_own_locks(tmp_path: Path) -> None:
    writer = _database(tmp_path / "store.db", journal_mode="DELETE")
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("INSERT INTO t VALUES (2)")

    reader = NoWriteReader(tmp_path / "store.db").connection
    reader.execute("PRAGMA busy_timeout=0")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        reader.execute("SELECT x FROM t").fetchall()
    writer.execute("COMMIT")

    assert reader.execute("SELECT x FROM t").fetchall() == [(1,), (2,)]
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        reader.execute("DELETE FROM t")
    reader.close()
    writer.close()
    assert [p.name for p in tmp_path.iterdir()] == ["store.db"]


def test_a_database_that_never_holds_still_is_an_error_not_a_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _database(tmp_path / "store.db", journal_mode="WAL")  # a -wal: the copy path
    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", lambda db, target, limit: False)
    monkeypatch.setattr(_sqlite_snapshot, "_DEADLINE_SECONDS", 0.05)

    with pytest.raises(OSError, match="kept changing"):
        NoWriteReader(tmp_path / "store.db")
    writer.close()


def _with_a_wal(path: Path) -> sqlite3.Connection:
    writer = _database(path, journal_mode="WAL")
    assert Path(f"{path}-wal").stat().st_size
    return writer


def test_only_the_owner_can_read_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _with_a_wal(tmp_path / "store.db")
    modes: list[int] = []
    real = _sqlite_snapshot._copy_once

    def copy_once(db: Path, target: Path, limit: CopyLimit) -> bool:
        done = real(db, target, limit)
        modes.extend(p.stat().st_mode & 0o777 for p in target.parent.iterdir())
        return done

    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", copy_once)
    old = os.umask(0)
    try:
        NoWriteReader(tmp_path / "store.db").close()
    finally:
        os.umask(old)
    writer.close()
    assert modes == [0o600, 0o600]


@pytest.mark.parametrize("grows", [False, True])
def test_a_database_over_the_copy_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grows: bool
) -> None:
    db = tmp_path / "store.db"
    writer = _with_a_wal(db)
    size = db.stat().st_size + Path(f"{db}-wal").stat().st_size
    if grows:  # after its size was looked at
        monkeypatch.setattr(_sqlite_snapshot, "_copy_size", lambda db: 0)

    def count(conn: sqlite3.Connection) -> int:
        return len(conn.execute("SELECT x FROM t").fetchall())

    with pytest.raises(SnapshotTooLargeError):
        read_without_writing(db, count, limit=CopyLimit(size - 1))
    assert read_without_writing(db, count) == 1
    if not grows:
        assert read_without_writing(db, count, limit=CopyLimit(size)) == 1
    writer.close()
    # Read in place, without a copy, it has no limit.
    assert read_without_writing(db, count, limit=CopyLimit(1)) == 1


@pytest.mark.parametrize("step", ["_copy_size", "_state", "_same_bytes", "backup"])
def test_a_copy_stops_at_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """However far it is when the deadline passes, it ends there and leaves nothing."""
    db, copies = tmp_path / "store.db", tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(copies))
    writer = _with_a_wal(db)
    if step == "_same_bytes":  # looked at only when no WAL covers the database
        monkeypatch.setattr(_sqlite_snapshot, "_in_wal_mode", lambda db, limit: True)
        monkeypatch.setattr(_sqlite_snapshot, "_idle_state", lambda db, limit: None)
        writer.close()
    clock = [0.0]
    monkeypatch.setattr(_sqlite_snapshot.time, "monotonic", lambda: clock[0])
    name = "_copy_once" if step == "backup" else step
    real = getattr(_sqlite_snapshot, name)

    def then_late(*args: object) -> object:
        if step == "backup":
            done = real(*args)
            clock[0] = 11.0
            return done
        clock[0] = 11.0
        return real(*args)

    monkeypatch.setattr(_sqlite_snapshot, name, then_late)
    with pytest.raises(TimeoutError):
        read_without_writing(db, lambda c: c.execute("SELECT 1"), limit=CopyLimit(deadline=10.0))
    writer.close()
    assert list(copies.iterdir()) == []


def test_a_copy_that_waits_for_another_stops_at_its_deadline(tmp_path: Path) -> None:
    writer = _with_a_wal(tmp_path / "store.db")
    copy = threading.Thread(target=_sqlite_snapshot._LOCK.acquire)
    copy.start()
    copy.join()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            _sqlite_snapshot._copy_database(
                tmp_path / "store.db", tmp_path / "copy", CopyLimit(deadline=started + 0.1)
            )
        assert time.monotonic() - started < 5
    finally:
        _sqlite_snapshot._LOCK.release()
        writer.close()


@pytest.mark.parametrize("step", ["_in_wal_mode", "_idle_state", "query"])
def test_an_in_place_read_that_waits_for_a_copy_stops_at_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Another thread's copy holds the lock from *step* on, long after the deadline."""
    db = tmp_path / "store.db"
    _database(db, journal_mode="WAL").close()
    lock = _sqlite_snapshot._LOCK
    copy_ends = threading.Timer(3, lock.release)

    def another_copy_starts() -> None:
        lock.acquire()
        copy_ends.start()

    def query(conn: sqlite3.Connection) -> None:
        conn.execute("SELECT x FROM t").fetchall()
        if step == "query":  # and then the look at whether the file changed
            another_copy_starts()

    if step != "query":
        real = getattr(_sqlite_snapshot, step)

        def then_waits(*args: object) -> object:
            monkeypatch.setattr(_sqlite_snapshot, step, real)  # the first time only
            another_copy_starts()
            return real(*args)

        monkeypatch.setattr(_sqlite_snapshot, step, then_waits)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            read_without_writing(db, query, limit=CopyLimit(deadline=started + 0.5))
        assert time.monotonic() - started < 2.5
    finally:
        copy_ends.join()
    assert not lock.locked()


def _left_copy(folder: Path, *names: str, hours: float = 2) -> Path:
    folder.mkdir(mode=0o700)
    for name in names:
        (folder / name).write_bytes(b"left")
    then = time.time() - hours * 3600
    os.utime(folder, (then, then))
    return folder


def test_the_next_copy_removes_what_a_killed_process_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")
    copies = tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(copies))
    _left_copy(copies / "nova-read-dead", "copy.db", "copy.db-wal", "copy.db-shm")
    _left_copy(copies / "nova-read-empty")
    kept = {
        _left_copy(copies / "nova-read-recent", "copy.db", hours=0.5),
        _left_copy(copies / "nova-read-in-use", "copy.db"),
        _left_copy(copies / "nova-read-not-ours", "notes.txt"),
        _left_copy(copies / "other", "copy.db"),
    }
    outside = _left_copy(tmp_path / "outside", "copy.db")
    (copies / "nova-read-link").symlink_to(outside)
    linked = _left_copy(copies / "nova-read-holds-link")
    (linked / "copy.db").symlink_to(outside / "copy.db")
    os.utime(linked, (0, 0))
    in_use = os.open(copies / "nova-read-in-use", os.O_RDONLY)
    fcntl.flock(in_use, fcntl.LOCK_EX)
    writer = _with_a_wal(tmp_path / "store.db")
    try:
        NoWriteReader(tmp_path / "store.db").close()
    finally:
        os.close(in_use)
        writer.close()

    assert set(copies.iterdir()) == {*kept, copies / "nova-read-link"}
    for folder in kept:
        assert list(folder.iterdir()), folder
    assert (outside / "copy.db").read_bytes() == b"left"


def test_a_left_copy_of_another_user_is_not_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    folder = _left_copy(tmp_path / "nova-read-theirs", "copy.db")
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    _sqlite_snapshot._remove_left_copies()
    assert [p.name for p in folder.iterdir()] == ["copy.db"]


def test_a_copy_is_held_while_it_is_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy that takes over an hour is not taken for a left one."""
    pytest.importorskip("fcntl")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    writer = _with_a_wal(tmp_path / "store.db")
    real = _sqlite_snapshot._copy_once
    seen: list[bool] = []

    def copy_once(db: Path, target: Path, limit: CopyLimit) -> bool:
        os.utime(target.parent, (0, 0))
        _sqlite_snapshot._remove_left_copies()
        seen.append(target.parent.exists())
        return real(db, target, limit)

    monkeypatch.setattr(_sqlite_snapshot, "_copy_once", copy_once)
    NoWriteReader(tmp_path / "store.db").close()
    writer.close()
    assert seen == [True]
    assert not list(tmp_path.glob("nova-read-*"))
