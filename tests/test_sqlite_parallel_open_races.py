"""Opening a local store from several writers at once must not raise.

Three windows, each open only on a database that is new or about to be
upgraded: the switch to WAL, ``ALTER TABLE ADD COLUMN`` for a column that was
missing a moment ago, and the insert of the default workspace.
"""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric._sqlite_util import add_column_if_missing

THREADS = 8
TRIALS = 40


def _race(action: Callable[[], object]) -> list[str]:
    """Run *action* from THREADS threads at once; return the failures."""
    barrier = threading.Barrier(THREADS)
    failures: list[str] = []

    def worker() -> None:
        barrier.wait(timeout=15)
        try:
            action()
        except sqlite3.Error as exc:
            failures.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return failures


def _seed(db: Path, ddl: str) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(ddl)
    conn.commit()
    conn.close()


def _open_store(name: str, db: Path) -> None:
    if name == "wal_queue":
        from novafabric.object_capsule_store.local_wal import LocalWal

        LocalWal(db).close()
    elif name == "promote_policy":
        from novafabric.promote.policy_store import PolicyStore

        PolicyStore(db).close()
    elif name == "dek":
        from novafabric.pii.dek.store import DEKStore

        DEKStore(db).close()
    elif name == "erasure_queue":
        from novafabric.pii.erasure_queue import ErasureQueue

        ErasureQueue(db).close()
    else:
        from novafabric.kg.ingest_tracker import IngestTracker

        IngestTracker(db).close()


@pytest.mark.parametrize(
    "store_name", ["wal_queue", "promote_policy", "dek", "erasure_queue", "ingest_tracker"]
)
def test_each_store_survives_a_concurrent_cold_start(
    store_name: str, tmp_path: Path
) -> None:
    for trial in range(TRIALS):
        db = tmp_path / f"{store_name}-{trial}.db"
        assert _race(lambda: _open_store(store_name, db)) == []


@pytest.mark.parametrize(
    "store_name", ["wal_queue", "promote_policy", "dek", "erasure_queue", "ingest_tracker"]
)
def test_a_filesystem_that_refuses_wal_does_not_stop_the_store(
    store_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite's ``unix-none`` VFS has no shared memory, so it refuses WAL for real."""
    db = tmp_path / f"{store_name}.db"
    real_connect = sqlite3.connect

    def connect_without_wal(path: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        uri = f"{Path(path).as_uri()}?vfs=unix-none"
        return real_connect(uri, *args, **{**kwargs, "uri": True})  # type: ignore[call-overload]

    monkeypatch.setattr(sqlite3, "connect", connect_without_wal)
    _open_store(store_name, db)
    monkeypatch.undo()

    conn = sqlite3.connect(str(db))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    conn.close()
    assert "WAL mode refused" in caplog.text


def test_upgrading_an_old_api_key_table_from_many_writers(tmp_path: Path) -> None:
    from novafabric.server import api_keys

    for trial in range(TRIALS):
        db = tmp_path / f"keys-{trial}.db"
        _seed(
            db,
            "CREATE TABLE api_keys (key_id TEXT PRIMARY KEY, secret_sha256 TEXT,"
            " owner TEXT, roles TEXT, workspace TEXT, expires_at TEXT,"
            " created_at TEXT, revoked_at TEXT)",
        )
        assert _race(lambda: api_keys.count_keys(db_path=db)) == []


def test_upgrading_an_old_signing_wal_from_many_writers(tmp_path: Path) -> None:
    from novafabric.object_capsule_store.local_wal import LocalWal

    for trial in range(TRIALS):
        db = tmp_path / f"wal-{trial}.db"
        _seed(
            db,
            "CREATE TABLE wal_entries (id INTEGER PRIMARY KEY, capsule_uri TEXT,"
            " capsule_sha256 TEXT, tenant TEXT, run_id TEXT, uploaded_at TEXT,"
            " drained INTEGER DEFAULT 0, created_at TEXT)",
        )
        assert _race(lambda: LocalWal(db).close()) == []


def test_first_bootstrap_of_the_default_workspace_from_many_writers(
    tmp_path: Path,
) -> None:
    from novafabric.server import workspace_store

    for trial in range(TRIALS):
        db = tmp_path / f"ws-{trial}.db"
        ids: list[tuple[str, str]] = []
        assert _race(lambda: ids.append(workspace_store.ensure_default(db_path=db))) == []
        assert len(set(ids)) == 1, "every caller gets the same org and workspace"


def test_a_column_that_already_exists_is_not_an_error() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (a TEXT)")
    add_column_if_missing(conn, "t", "b", "TEXT")
    add_column_if_missing(conn, "t", "b", "TEXT")
    assert [row[1] for row in conn.execute("PRAGMA table_info(t)")] == ["a", "b"]
    conn.close()


def test_any_other_alter_failure_still_raises() -> None:
    conn = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        add_column_if_missing(conn, "missing", "b", "TEXT")
    conn.close()
