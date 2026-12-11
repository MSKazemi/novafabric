"""A WORM legal hold keeps a capsule undeletable after its retention date passes.

``LocalWormAdapter.lock(capsule_id, hold_id)`` records a legal hold in the row's
``hold_ids``. The deletion readers (``read_worm_entries`` → ``read_worm_locks`` →
``check_deletable`` and ``nova retention``) read only ``locked_until``: once the
retention date passed, a held capsule read as unlocked and the governed delete
core let it go. A held row now reads as locked indefinitely.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.retention.worm_state import read_worm_locks
from novafabric.server import capsule_delete
from novafabric.server.capsule_delete import DeleteBlockedError
from novafabric.storage._local_worm import (
    HELD_INDEFINITELY,
    LocalWormAdapter,
    WormDatabaseUnreadableError,
    read_worm_entries,
)

RUN = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
OTHER = "01M5JDD2Y0VKD0XK5YZ4CZNND9"
PAST = datetime.now(tz=timezone.utc) - timedelta(days=1)


def _expire(db: Path, capsule_id: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE worm_capsules SET locked_until = ? WHERE capsule_id = ?",
        (PAST.isoformat(), capsule_id),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _worm_db(home: Path) -> Path:
    registry = home / "registries" / "prod"
    registry.mkdir(parents=True, exist_ok=True)
    return registry / "worm.db"


def _capsule(home: Path, run_id: str = RUN) -> Path:
    capsules = home / "capsules"
    d = capsules / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    return capsules


def test_held_capsule_is_refused_after_retention_expires(home: Path) -> None:
    capsules = _capsule(home)
    db = _worm_db(home)
    adapter = LocalWormAdapter(db)
    adapter.put(RUN, b"x", retention_days=1)
    adapter.lock(RUN, "lh-2026-001")
    _expire(db, RUN)

    with pytest.raises(DeleteBlockedError) as exc:
        capsule_delete.check_deletable(capsules, RUN)
    assert exc.value.code == "worm_hold"
    assert exc.value.details["locked_until"] == HELD_INDEFINITELY.isoformat()


def test_expired_unheld_capsule_is_still_deletable(home: Path) -> None:
    capsules = _capsule(home)
    db = _worm_db(home)
    LocalWormAdapter(db).put(RUN, b"x", retention_days=1)
    _expire(db, RUN)
    capsule_delete.check_deletable(capsules, RUN)  # does not raise


def test_entries_report_the_effective_lock(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    adapter = LocalWormAdapter(db)
    adapter.put(RUN, b"held", retention_days=1)
    adapter.put(OTHER, b"plain", retention_days=1)
    adapter.lock(RUN, "lh-1")
    _expire(db, RUN)
    _expire(db, OTHER)

    by_id = {e.capsule_id: e for e in read_worm_entries(db)}
    assert by_id[RUN].locked_until == HELD_INDEFINITELY
    assert by_id[OTHER].locked_until == PAST
    assert by_id[RUN].size_bytes == len(b"held")

    locks = read_worm_locks([db])
    assert locks[RUN] > datetime.now(tz=timezone.utc)
    assert locks[OTHER] < datetime.now(tz=timezone.utc)


def test_a_table_without_hold_ids_reads_its_stored_dates(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE worm_capsules (capsule_id TEXT PRIMARY KEY, data BLOB NOT NULL, "
        "sha256 TEXT NOT NULL, locked_until TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO worm_capsules VALUES (?, ?, ?, ?)",
        (RUN, b"x", "0" * 64, PAST.isoformat()),
    )
    conn.commit()
    conn.close()

    [entry] = read_worm_entries(db)
    assert entry.locked_until == PAST


def test_a_held_row_with_a_damaged_date_still_fails_closed(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    adapter = LocalWormAdapter(db)
    adapter.put(RUN, b"x", retention_days=1)
    adapter.lock(RUN, "lh-1")
    conn = sqlite3.connect(db)
    conn.execute("UPDATE worm_capsules SET locked_until = 'not-a-date'")
    conn.commit()
    conn.close()

    with pytest.raises(WormDatabaseUnreadableError):
        read_worm_entries(db)
