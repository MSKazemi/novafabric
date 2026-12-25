"""``restore --force`` must not mix newer data into a restored database, and a
backup set must carry the legal-hold store (``<home>/registries``)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from novafabric.backup import create_backup, restore_backup
from novafabric.registry.store import get_connection, init_schema


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


def _rows(db: Path) -> list[tuple[str]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT x FROM t ORDER BY rowid").fetchall()
    finally:
        conn.close()


def _leave_row_in_wal(db: Path, value: str) -> None:
    """Commit a row and die before the checkpoint, as a killed writer does."""
    script = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1])\n"
        "c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('PRAGMA wal_autocheckpoint=0')\n"
        "c.execute('INSERT INTO t VALUES (?)', (sys.argv[2],))\n"
        "c.commit()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", script, str(db), value], check=True)


def _make_db(db: Path, value: str) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (x TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (value,))
    conn.commit()
    conn.close()


def test_force_restore_moves_the_wal_aside_with_its_database(home: Path, tmp_path: Path) -> None:
    _make_db(home / "incidents.db", "at-backup")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _leave_row_in_wal(home / "incidents.db", "after-backup")
    assert os.path.getsize(home / "incidents.db-wal") > 0

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert result.moved_aside is not None
    assert _rows(home / "incidents.db") == [("at-backup",)]
    assert _rows(Path(result.moved_aside) / "incidents.db") == [("at-backup",), ("after-backup",)]


def test_holds_and_worm_state_round_trip_into_an_empty_home(home: Path, tmp_path: Path) -> None:
    registry = home / "registries" / "prod"
    registry.mkdir(parents=True)
    (registry / "holds.jsonl").write_text('{"hold_id": "h1"}\n')
    _make_db(registry / "worm.db", "locked")
    _leave_row_in_wal(registry / "worm.db", "locked-later")
    created = create_backup(tmp_path / "set.tar.gz", home=home)

    assert [c.status for c in created.manifest.coverage if c.component == "registries"] == [
        "included"
    ]
    target = tmp_path / "target"
    restore_backup(created.archive_path, home=target)

    assert (target / "registries" / "prod" / "holds.jsonl").read_text() == '{"hold_id": "h1"}\n'
    assert _rows(target / "registries" / "prod" / "worm.db") == [("locked",), ("locked-later",)]


def test_force_restore_keeps_newer_live_holds(home: Path, tmp_path: Path) -> None:
    prod = home / "registries" / "prod"
    prod.mkdir(parents=True)
    (prod / "holds.jsonl").write_text('{"hold_id": "h1"}\n')
    gone = home / "registries" / "old"
    gone.mkdir()
    (gone / "holds.jsonl").write_text('{"hold_id": "h0"}\n')
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    newer = '{"hold_id": "h1"}\n{"hold_id": "h2"}\n'
    (prod / "holds.jsonl").write_text(newer)
    (gone / "holds.jsonl").unlink()

    result = restore_backup(archive, home=home, force=True)

    assert (prod / "holds.jsonl").read_text() == newer
    assert (gone / "holds.jsonl").read_text() == '{"hold_id": "h0"}\n'
    extract = next(s for s in result.steps if s.name == "extract")
    assert "1 live registries/ file(s) kept" in extract.detail


@pytest.mark.parametrize("live_home", [True, False], ids=["force", "new-home"])
def test_restore_keeps_the_registry_database_closed_to_other_users(
    home: Path, tmp_path: Path, live_home: bool
) -> None:
    """It can hold webhook signing secrets; the set does not mark it as sensitive."""
    (home / "registry.db").chmod(0o600)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    target = home if live_home else tmp_path / "target"

    result = restore_backup(archive, home=target, force=live_home)

    assert result.ok is True, [s for s in result.steps if not s.ok]
    for name in ("registry.db", "registry.db-wal", "registry.db-shm"):
        if (target / name).exists():
            assert (target / name).stat().st_mode & 0o077 == 0, name
    assert (target / "registry.db").stat().st_mode & 0o777 == 0o600


def test_force_restore_closes_the_registry_database_it_moves_aside(
    home: Path, tmp_path: Path
) -> None:
    """The old copy holds the same webhook secrets, and no later check looks at it."""
    _make_db(home / "incidents.db", "at-backup")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _make_db(home / "registry.db", "live")
    _leave_row_in_wal(home / "registry.db", "later")
    for name in ("registry.db", "registry.db-wal", "registry.db-shm"):
        (home / name).chmod(0o644)
    (home / "incidents.db").chmod(0o644)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is True, [s for s in result.steps if not s.ok]
    aside = Path(result.moved_aside or "")
    for name in ("registry.db", "registry.db-wal", "registry.db-shm"):
        assert (aside / name).stat().st_mode & 0o777 == 0o600, name
    assert (aside / "incidents.db").stat().st_mode & 0o777 == 0o644


def test_force_restore_leaves_the_target_of_a_linked_registry_database_as_it_is(
    home: Path, tmp_path: Path
) -> None:
    """Only the link is moved aside; the file stays where somebody else may use it."""
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    elsewhere = tmp_path / "elsewhere.db"
    (home / "registry.db").rename(elsewhere)
    elsewhere.chmod(0o640)
    (home / "registry.db").symlink_to(elsewhere)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is True, [s for s in result.steps if not s.ok]
    assert elsewhere.stat().st_mode & 0o777 == 0o640
    assert not (home / "registry.db").is_symlink()
