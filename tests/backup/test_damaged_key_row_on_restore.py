"""A restore handles the keys it can read, and says that one of them could not be read.

The key store of the set can hold a row that is not UTF-8 text. No step may stop there and
leave the erased keys of other subjects in place, nor call a key absent that it may hold.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.registry.store import get_connection, init_schema

SUBJECTS = ("subj-bad", "subj-erased", "subj-kept")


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
    for subject in SUBJECTS:
        store.get_or_create_dek(subject)
    store.close()
    return home


def _sql(home: Path, statement: str) -> None:
    conn = sqlite3.connect(home / "dek.db")
    conn.execute(statement)
    conn.commit()
    conn.close()


def _damage(home: Path, column: str) -> None:
    _sql(
        home,
        f"UPDATE data_subject_deks SET {column} = CAST(CAST({column} AS BLOB) || x'ff' AS TEXT) "
        "WHERE subject_id = 'subj-bad'",
    )


def _subjects(home: Path) -> set[bytes]:
    conn = sqlite3.connect(home / "dek.db")
    try:
        rows = conn.execute("SELECT CAST(subject_id AS BLOB) FROM data_subject_deks")
        return {r[0] for r in rows}
    finally:
        conn.close()


def _restore(archive: Path, home: Path, step: str) -> tuple[RestoreStepResult, set[bytes]]:
    target = home.parent / "restored"
    result = restore_backup(
        archive, home=target, force=True, decision_log_path=home.parent / "audit.jsonl"
    )
    [found] = [s for s in result.steps if s.name == step]
    assert "subj-" not in found.detail
    return found, _subjects(target)


def _erase(subject: str) -> None:
    done = CliRunner().invoke(app, ["pii", "erase", subject, "--retention-months", "0"])
    assert done.exit_code == 0, done.output


def test_a_damaged_key_does_not_keep_the_erased_key_of_another_subject(home: Path) -> None:
    _damage(home, "dek_hex")
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    _erase("subj-erased")
    step, left = _restore(archive, home, "crypto-shred-replay")
    assert left == {b"subj-bad", b"subj-kept"}
    # The damaged key may be an erased one: nothing can compare it.
    assert not step.ok and "1 key(s) in the DEK store cannot be read" in step.detail


@pytest.mark.parametrize("erased", ["subj-bad", "subj-erased"])
def test_an_erased_key_is_destroyed_also_under_a_damaged_name(home: Path, erased: str) -> None:
    whole = (home / "dek.db").read_bytes()
    _damage(home, "subject_id")
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    if erased == "subj-bad":
        (home / "dek.db").write_bytes(whole)
    _erase(erased)
    step, left = _restore(archive, home, "crypto-shred-replay")
    names = {"subj-bad": b"subj-bad\xff", "subj-erased": b"subj-erased"}
    assert left == {*names.values(), b"subj-kept"} - {names[erased]}
    assert step.ok, step.detail  # each key was compared with the erased one
    assert "1 erased DEK(s) re-destroyed by fingerprint" in step.detail


@pytest.mark.parametrize("column", ["subject_id", "dek_hex"])
def test_a_shredded_key_is_not_called_absent_when_a_name_cannot_be_read(
    home: Path, column: str
) -> None:
    receipt = home / "evidence" / "erasure" / "run-1.receipt.json"
    store = DEKStore(home / "dek.db")
    result = store.erase_subject("subj-erased", ["run-1"], 0)
    store.close()
    receipt.parent.mkdir(parents=True)
    receipt.write_text(result.model_dump_json())
    _damage(home, column)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-1",
        details={
            "record_id": "r1", "item_id": "run-1", "action": "crypto-shred",
            "outcome": "applied", "erasure_receipt_ref": str(receipt),
        },
    )
    step, _ = _restore(archive, home, "crypto-shred-replay")
    assert "1 already absent" in step.detail
    assert step.ok is (column == "dek_hex"), step.detail


@pytest.mark.parametrize("column", ["subject_id", "created_at"])
def test_the_queue_check_destroys_what_it_can_read(home: Path, column: str) -> None:
    _damage(home, column)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    queue = eq.ErasureQueue(home / "erasure.db")
    final = eq.execute_request(
        queue, queue.create_request(subject_id="subj-erased", capsule_ids=["run"]),
        home=home, retention_months=0,
    )
    queue.close()
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.ERASURE_REQUEST, actor="dashboard:test", resource_id="r",
        details={
            "state": "COMPLETED", "subject_ref": None, "receipt_sha256": final.receipt_sha256,
        },
    )
    target = home.parent / "restored"
    target.mkdir()
    (target / "erasure.db").write_bytes((home / "erasure.db").read_bytes())
    step, left = _restore(archive, home, "erasure-record-check")
    assert b"subj-erased" not in left and len(left) == 2, step.detail
    assert step.ok is (column == "created_at"), step.detail
    assert ("1 key(s) in the DEK store cannot be read" in step.detail) is not step.ok


def test_a_destroyed_key_does_not_hide_another_one_under_a_damaged_name(home: Path) -> None:
    """The set holds two keys of the subject: the name of the first was damaged, then a capture."""
    receipt = home / "evidence" / "erasure" / "run-1.receipt.json"
    _damage(home, "subject_id")
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj-bad")
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    result = store.erase_subject("subj-bad", ["run-1"], 0)
    store.close()
    receipt.parent.mkdir(parents=True)
    receipt.write_text(result.model_dump_json())
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-1",
        details={
            "record_id": "r1", "item_id": "run-1", "action": "crypto-shred",
            "outcome": "applied", "erasure_receipt_ref": str(receipt),
        },
    )
    step, left = _restore(archive, home, "crypto-shred-replay")
    assert "1 resurrected DEK(s) re-destroyed" in step.detail
    assert b"subj-bad" not in left and b"subj-bad\xff" in left
    assert not step.ok, step.detail
