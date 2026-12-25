"""``nova restore`` and a row of the erasure queue that cannot be read.

Such a row may be the only record of a completed erasure whose key the set brings back.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.registry.store import get_connection, init_schema

_BYTE = "{0} = CAST(CAST({0} AS BLOB) || x'ff' AS TEXT)"
NAMELESS = {
    "subject": _BYTE.format("subject_id"),
    "subject-type": "subject_id = CAST(subject_id AS BLOB)",
    "hash": _BYTE.format("subject_sha256"),
}
NAMED = {
    "state": _BYTE.format("state"),
    "state-word": "state = 'DONE'",
    "state-failed": "state = 'FAILED'",
    "state-held": "state = 'HELD'",
    "requested": _BYTE.format("requested_at"),
    "executed-word": "executed_at = 'yesterday'",
    "capsules": "capsule_ids = '{}'",
    "receipt": _BYTE.format("receipt_json"),
    "receipt-none": "receipt_json = NULL, receipt_sha256 = NULL",
    "id": _BYTE.format("request_id"),
}
ANY = {**NAMELESS, **NAMED}


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    store = DEKStore(home / "dek.db")
    for subject in ("subj-bad", "subj-erased", "subj-kept"):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _erase(home: Path, subject: str, *, logged: bool = False) -> eq.ErasureRequestRecord:
    """The dashboard's erasure, with or without the audit entry that it then appends."""
    queue = eq.open_erasure_queue(home)
    request = queue.create_request(subject_id=subject)
    done = eq.execute_request(queue, request, home=home, retention_months=0)
    queue.close()
    assert done.state == eq.STATE_COMPLETED
    if logged:  # as releases before the fingerprint wrote it
        AuditLog(home.parent / "audit.jsonl").append(
            event_type=AuditEventType.ERASURE_REQUEST, actor="test", resource_id=done.request_id,
            details={"state": "COMPLETED", "receipt_sha256": done.receipt_sha256},
        )
    return done


def _damage(home: Path, change: str) -> None:
    conn = sqlite3.connect(home / "erasure.db")
    with conn:
        done = conn.execute(f"UPDATE erasure_requests SET {change} WHERE subject_id = 'subj-bad'")
        assert done.rowcount == 1
    conn.close()


def _rows(home: Path) -> list[tuple[bytes, ...]]:
    conn = sqlite3.connect(home / "erasure.db")
    conn.text_factory = bytes
    try:
        return conn.execute("SELECT * FROM erasure_requests ORDER BY rowid").fetchall()
    finally:
        conn.close()


def _restore(archive: Path, home: Path) -> tuple[RestoreStepResult, set[str]]:
    target = home.parent / "restored"
    result = restore_backup(
        archive, home=target, force=True, decision_log_path=home.parent / "audit.jsonl"
    )
    [step] = [s for s in result.steps if s.name == "erasure-record-check"]
    assert "subj-" not in step.detail and result.ok is step.ok
    store = DEKStore(target / "dek.db")
    subjects = {r.subject_id for r in store.list_subjects()}
    store.close()
    return step, subjects


@pytest.mark.parametrize("damage", ANY)
def test_a_key_that_may_be_erased_is_not_passed_over(home: Path, damage: str) -> None:
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    _erase(home, "subj-erased", logged=True)
    damaged = _erase(home, "subj-bad")
    _damage(home, ANY[damage])

    step, left = _restore(archive, home)

    # The other erasure is done again; the key of the damaged one is not guessed at.
    assert left == {"subj-bad", "subj-kept"}
    assert "1 erased DEK(s) in the restored store destroyed again" in step.detail
    assert not step.ok
    assert "1 request(s) in the erasure queue cannot be read" in step.detail
    assert (damaged.request_id in step.detail) is (damage != "id")


@pytest.mark.parametrize("damage", ANY)
def test_a_set_made_after_the_erasure(home: Path, damage: str) -> None:
    _erase(home, "subj-bad")
    _damage(home, ANY[damage])
    before = _rows(home)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path

    step, left = _restore(archive, home)

    assert left == {"subj-erased", "subj-kept"}
    # Only a row that may be of a subject with a key leaves something to decide.
    assert step.ok is (damage in NAMED), step.detail
    assert _rows(home.parent / "restored") == before  # the backup and the restore keep it


@pytest.mark.parametrize("damage", ["subject", "state"])
def test_a_whole_copy_of_the_finished_request_explains_the_damaged_one(
    home: Path, damage: str
) -> None:
    _erase(home, "subj-bad")
    whole = (home / "erasure.db").read_bytes()
    _damage(home, ANY[damage])
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    for extra in home.glob("erasure.db-*"):
        extra.unlink()
    (home / "erasure.db").write_bytes(whole)

    step, left = _restore(archive, home)

    assert step.ok, step.detail
    assert left == {"subj-erased", "subj-kept"}


@pytest.mark.parametrize("logged", [True, False])
def test_a_row_repaired_from_another_copy_is_judged_as_any_other(
    home: Path, tmp_path: Path, logged: bool
) -> None:
    """Step 3 of "An erasure request that cannot be read" in the operations guide."""
    old_keys = (home / "dek.db").read_bytes()
    request = _erase(home, "subj-bad", logged=logged)
    other = tmp_path / "other.db"
    source = sqlite3.connect(home / "erasure.db")
    source.execute("VACUUM INTO ?", (str(other),))
    source.close()
    _damage(home, ANY["subject"])
    (home / "dek.db").write_bytes(old_keys)  # as a restore of an older set leaves it

    conn = sqlite3.connect(home / "erasure.db")
    conn.execute("ATTACH ? AS o", (str(other),))
    with conn:
        conn.execute(
            "REPLACE INTO erasure_requests SELECT * FROM o.erasure_requests WHERE request_id = ?",
            (request.request_id,),
        )
    conn.close()
    archive = create_backup(home.parent / "repaired.tar.gz", home=home).archive_path
    step, left = _restore(archive, home)

    assert step.ok is logged, step.detail
    assert ("subj-bad" in left) is not logged
    assert "cannot be read" not in step.detail
    assert (request.request_id in step.detail) is not logged


def test_an_open_copy_does_not_explain_it(home: Path) -> None:
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    queue = eq.open_erasure_queue(home)
    request = queue.create_request(subject_id="subj-bad")
    queue.close()
    (home.parent / "restored").mkdir()
    second = home.parent / "restored" / "erasure.db"
    second.write_bytes((home / "erasure.db").read_bytes())
    queue = eq.open_erasure_queue(home)
    eq.execute_request(queue, request, home=home, retention_months=0)
    queue.close()
    _damage(home, ANY["state"])

    step, left = _restore(archive, home)

    assert not step.ok and request.request_id in step.detail
    assert "subj-bad" in left
