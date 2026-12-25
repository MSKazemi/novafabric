"""A completed erasure the fingerprint replay cannot match is not undone in silence.

An ``erasure.request`` entry without a key fingerprint was only counted, and a
queue erasure whose audit entry was never written was not seen at all: restoring
an older set brought the key back and reported success.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreResult
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import place_hold

STEP = "erasure-record-check"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = home / "capsules" / "run1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run1\n", encoding="utf-8")
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    _add_key(home, "subj-erased")
    _add_key(home, "subj-kept")
    return home


def _add_key(home: Path, subject: str) -> None:
    store = DEKStore(home / "dek.db")
    try:
        store.get_or_create_dek(subject)
    finally:
        store.close()


def _subjects(home: Path) -> set[str]:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return {r[0] for r in conn.execute("SELECT subject_id FROM data_subject_deks")}
    finally:
        conn.close()


def _backup(home: Path, tmp_path: Path) -> Path:
    return create_backup(tmp_path / "set.tar.gz", home=home).archive_path


def _erase_through_the_queue(home: Path) -> eq.ErasureRequestRecord:
    """What the dashboard route runs, without the audit entry it then appends."""
    queue = eq.ErasureQueue(home / "erasure.db")
    try:
        request = queue.create_request(subject_id="subj-erased", capsule_ids=["run1"])
        final = eq.execute_request(queue, request, home=home, retention_months=0)
    finally:
        queue.close()
    assert final.state == eq.STATE_COMPLETED
    return final


def _log(tmp_path: Path, receipt_sha256: str | None, resource_id: str = "request-1") -> None:
    """A completed entry as releases before the fingerprint wrote it."""
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ERASURE_REQUEST,
        actor="dashboard:test",
        resource_id=resource_id,
        details={"state": "COMPLETED", "subject_ref": None, "receipt_sha256": receipt_sha256},
    )


def _detail(result: RestoreResult) -> str:
    [step] = [s for s in result.steps if s.name == STEP]
    assert step.ok is result.ok, [s for s in result.steps if not s.ok]
    assert "subj-" not in step.detail  # never names a subject
    return step.detail


def test_a_key_its_receipt_and_the_log_prove_erased_is_destroyed_again(
    home: Path, tmp_path: Path
) -> None:
    archive = _backup(home, tmp_path)
    _log(tmp_path, _erase_through_the_queue(home).receipt_sha256)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "1 erased DEK(s)" in _detail(result)
    assert _subjects(home) == {"subj-kept"}
    # An erasure destroys a key; it never removes a capsule.
    assert (home / "capsules" / "run1" / "capsule.yaml").is_file()


def test_a_logged_repeat_is_followed_back_to_the_erasure(home: Path, tmp_path: Path) -> None:
    archive = _backup(home, tmp_path)
    _erase_through_the_queue(home)
    repeat = _erase_through_the_queue(home)
    assert (repeat.receipt or {})["kind"] == "already_erased"
    _log(tmp_path, repeat.receipt_sha256)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert _subjects(home) == {"subj-kept"}


def test_a_repeat_records_the_fingerprint_of_the_first_erasure(home: Path) -> None:
    first = (_erase_through_the_queue(home).receipt or {})["dek_fingerprint"]
    assert first
    for _ in range(2):  # a repeat of a repeat too
        assert (_erase_through_the_queue(home).receipt or {})["dek_fingerprint"] == first


def test_an_erasure_only_the_queue_recorded_fails_and_is_named(
    home: Path, tmp_path: Path
) -> None:
    archive = _backup(home, tmp_path)
    request = _erase_through_the_queue(home)  # its audit entry was never written

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert request.request_id in _detail(result)
    assert _subjects(home) == {"subj-erased", "subj-kept"}


def test_an_edited_receipt_destroys_nothing(home: Path, tmp_path: Path) -> None:
    archive = _backup(home, tmp_path)
    request = _erase_through_the_queue(home)
    _log(tmp_path, request.receipt_sha256)
    conn = sqlite3.connect(home / "erasure.db")
    with conn:
        conn.execute(
            "UPDATE erasure_requests SET subject_id = 'subj-kept', "
            "receipt_json = replace(receipt_json, 'subj-erased', 'subj-kept')"
        )
    conn.close()

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert request.request_id in _detail(result)
    assert _subjects(home) == {"subj-erased", "subj-kept"}


def test_a_logged_receipt_that_names_no_subject_destroys_nothing(
    home: Path, tmp_path: Path
) -> None:
    archive = _backup(home, tmp_path)
    queue = eq.ErasureQueue(home / "erasure.db")
    request = queue.create_request(subject_id="subj-kept")
    done = queue.finalize(
        request.request_id, state=eq.STATE_COMPLETED, receipt={"kind": "erasure"}
    )
    queue.close()
    _log(tmp_path, done.receipt_sha256)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert request.request_id in _detail(result)
    assert _subjects(home) == {"subj-erased", "subj-kept"}


def test_a_hold_keeps_the_key_and_the_capsule_and_fails(home: Path, tmp_path: Path) -> None:
    archive = _backup(home, tmp_path)
    _log(tmp_path, _erase_through_the_queue(home).receipt_sha256)
    hold = place_hold("default", "litigation", actor="legal")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert hold.hold_id in _detail(result)
    assert _subjects(home) == {"subj-erased", "subj-kept"}
    assert (home / "capsules" / "run1" / "capsule.yaml").is_file()


def test_an_unexplained_erasure_newer_than_the_set_fails_and_is_named(
    home: Path, tmp_path: Path
) -> None:
    archive = _backup(home, tmp_path)
    _log(tmp_path, "0" * 64, resource_id="erasure-receipt:sha256:000000000000")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    assert "erasure-receipt:sha256:000000000000" in _detail(result)
    assert _subjects(home) == {"subj-erased", "subj-kept"}


def test_a_set_taken_after_the_erasures_restores(home: Path, tmp_path: Path) -> None:
    _log(tmp_path, _erase_through_the_queue(home).receipt_sha256)
    _log(tmp_path, "0" * 64)
    archive = _backup(home, tmp_path)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "0 erased DEK(s)" in _detail(result)
    assert _subjects(home) == {"subj-kept"}


def test_a_key_made_after_the_erasure_is_kept(home: Path, tmp_path: Path) -> None:
    _log(tmp_path, _erase_through_the_queue(home).receipt_sha256)
    _add_key(home, "subj-erased")  # the subject was captured again
    archive = _backup(home, tmp_path)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert _subjects(home) == {"subj-erased", "subj-kept"}


def test_an_unreadable_queue_fails_the_step(home: Path, tmp_path: Path) -> None:
    archive = _backup(home, tmp_path)
    (home / "erasure.db").write_bytes(b"not a database, long enough to be read as one" * 40)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok is False
    [step] = [s for s in result.steps if s.name == STEP]
    assert step.ok is False and "cannot be read" in step.detail
