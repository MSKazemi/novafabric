"""``restore --force`` never weakens a hold or lock the home has, or says it did not apply."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreResult
from novafabric.pii import erasure_queue as eq
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import active_hold_ids, place_hold, release_hold
from novafabric.retention.worm_state import read_worm_locks
from novafabric.storage._local_worm import HELD_INDEFINITELY, LocalWormAdapter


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


def _backup(home: Path) -> Path:
    return create_backup(home.parent / "set.tar.gz", home=home).archive_path


def _ledger(home: Path) -> Path:
    return home / "registries" / "prod" / "holds.jsonl"


def _detail(result: RestoreResult, step: str) -> str:
    [found] = [s for s in result.steps if s.name == step]
    return found.detail


@pytest.mark.parametrize("live", ["empty", "other-hold"])
def test_a_hold_of_the_set_is_added_to_the_live_ledger(home: Path, live: str) -> None:
    held = place_hold("prod", "litigation", actor="legal").hold_id
    archive = _backup(home)
    _ledger(home).write_text("")
    other = place_hold("prod", "audit", actor="legal").hold_id if live == "other-hold" else None

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert sorted(active_hold_ids("prod")) == sorted(filter(None, [held, other]))
    assert held in _detail(result, "extract")


def test_a_hold_released_after_the_backup_stays_released(home: Path) -> None:
    held = place_hold("prod", "litigation", actor="legal").hold_id
    archive = _backup(home)
    release_hold(held, actor="legal")
    before = _ledger(home).read_bytes()

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert active_hold_ids("prod") == []
    assert _ledger(home).read_bytes() == before
    assert "left released" in _detail(result, "extract")


def test_a_release_that_only_the_set_has_does_not_release(home: Path) -> None:
    held = place_hold("prod", "litigation", actor="legal").hold_id
    active_copy = _ledger(home).read_text()
    release_hold(held, actor="legal")
    archive = _backup(home)
    _ledger(home).write_text(active_copy)

    result = restore_backup(archive, home=home, force=True)

    assert active_hold_ids("prod") == [held]
    assert "left active" in _detail(result, "extract")


def test_a_release_older_than_the_set_does_not_drop_the_sets_hold(home: Path) -> None:
    """The set has it active after the live release: the two histories differ, so it holds."""
    record = {
        "hold_id": "hold-0001", "registry": "prod", "reason": "r", "duration_days": None,
        "created_at": "2026-01-01T00:00:00+00:00", "released_at": None,
    }
    _ledger(home).parent.mkdir(parents=True)
    _ledger(home).write_text(json.dumps(record) + "\n")
    archive = _backup(home)
    record["released_at"] = "2026-01-02T00:00:00+00:00"
    _ledger(home).write_text(json.dumps(record) + "\n")

    restore_backup(archive, home=home, force=True)

    assert active_hold_ids("prod") == ["hold-0001"]


def test_an_unreadable_live_ledger_fails_the_restore(home: Path) -> None:
    place_hold("prod", "litigation", actor="legal")
    archive = _backup(home)
    _ledger(home).write_bytes(b"\xff\xfe damaged\n")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert "registries/prod/holds.jsonl: cannot be merged" in _detail(result, "live-state")
    assert _ledger(home).read_bytes() == b"\xff\xfe damaged\n"
    assert active_hold_ids("prod")  # a ledger that cannot be read still holds


def test_worm_locks_are_added_and_extended_never_shortened(home: Path) -> None:
    db = home / "registries" / "prod" / "worm.db"
    worm = LocalWormAdapter(db)
    worm.put("gone-later", b"a", 30)
    worm.put("shorter-live", b"b", 60)
    worm.put("held", b"c", 1)
    worm.lock("held", "case-7")
    archive = _backup(home)
    db.unlink()
    for extra in db.parent.glob("worm.db-*"):
        extra.unlink()
    worm = LocalWormAdapter(db)
    worm.put("shorter-live", b"b", 1)
    worm.put("held", b"c", 90)
    worm.put("live-only", b"d", 10)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    locks = read_worm_locks([db])
    days = {run: (until - datetime.now(tz=timezone.utc)).days for run, until in locks.items()
            if until != HELD_INDEFINITELY}
    assert set(locks) == {"gone-later", "shorter-live", "held", "live-only"}
    assert days["shorter-live"] >= 59
    assert locks["held"] == HELD_INDEFINITELY


def test_an_erasure_request_of_the_set_is_added_to_the_live_queue(home: Path) -> None:
    queue = eq.open_erasure_queue(home)
    lost = queue.create_request(subject_id="subject-1")
    queue.finalize(lost.request_id, state=eq.STATE_HELD, receipt={"kind": "held"})
    queue.close()
    archive = _backup(home)
    conn = sqlite3.connect(home / "erasure.db")
    with conn:
        conn.execute("DELETE FROM erasure_requests")
    conn.close()

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    queue = eq.open_erasure_queue(home)
    assert [r.request_id for r in queue.list_requests()] == [lost.request_id]
    queue.close()


def test_a_finished_live_request_is_not_reopened(home: Path) -> None:
    queue = eq.open_erasure_queue(home)
    request = queue.create_request(subject_id="subject-1")
    queue.close()
    archive = _backup(home)
    queue = eq.open_erasure_queue(home)
    queue.finalize(request.request_id, state=eq.STATE_FAILED, receipt={"kind": "error"})
    queue.close()

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    queue = eq.open_erasure_queue(home)
    assert [r.state for r in queue.list_requests()] == [eq.STATE_FAILED]
    queue.close()


def test_a_differing_policy_is_kept_and_fails_the_restore(home: Path) -> None:
    policy = home / "registries" / "prod" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("at-backup\n")
    archive = _backup(home)
    policy.write_text("live\n")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert policy.read_text() == "live\n"
    assert "registries/prod/retention-policy.yaml" in _detail(result, "live-state")


def test_identical_live_files_need_nothing(home: Path) -> None:
    place_hold("prod", "litigation", actor="legal")
    archive = _backup(home)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert [s.name for s in result.steps if s.name == "live-state"] == []
