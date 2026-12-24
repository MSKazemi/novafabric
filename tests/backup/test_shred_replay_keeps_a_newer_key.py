"""The crypto-shred replay of a restore destroys the shredded key, not a later one.

A subject whose key a retention sweep destroyed can be captured again: the capture makes
a new key. The replay knew only the subject, so a restore of a set taken after that
destroyed the new key too, and reported success. It now needs proof that the key it finds
is one the shred destroyed: the fingerprint in the shred's receipt, or a key made before
the shred. A key made after it is kept; when neither can be shown, nothing is destroyed
and the restore fails.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.pii.dek import DEKStore
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem, SweepOutcome
from novafabric.retention.sweep import HoldContext, plan_sweep

SUBJECT = "subj"
RUN = "run-001"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from novafabric.registry.store import get_connection, init_schema

    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    _capture(home)
    return home


def _capture(home: Path) -> str:
    """What a capture for the subject does to the key store; the key it uses."""
    store = DEKStore(home / "dek.db")
    try:
        return store.get_or_create_dek(SUBJECT).dek_hex
    finally:
        store.close()


def _key(home: Path) -> str | None:
    conn = sqlite3.connect(home / "dek.db")
    try:
        row = conn.execute(
            "SELECT dek_hex FROM data_subject_deks WHERE subject_id = ?", (SUBJECT,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _shred(home: Path, run: str = RUN, *, key_after: bool = False) -> Path:
    """One retention sweep that destroys the subject's key; the receipt it wrote."""
    created = datetime.now(timezone.utc) - timedelta(days=1)
    item = SweepItem(item_id=run, created_at=created, pii_subject_id=SUBJECT)
    store = DEKStore(home / "dek.db")
    try:
        [record] = SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
            dek_store=store, receipt_dir=home / "evidence" / "erasure", retention_months=0,
            hold_check=lambda _: None,
        ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()
    assert (record.outcome, record.reason) == (SweepOutcome.APPLIED, None)
    assert (_key(home) is not None) is key_after
    return home / "evidence" / "erasure" / f"{run}.receipt.json"


def _backup(home: Path, name: str = "set") -> Path:
    return create_backup(home.parent / f"{name}.tar.gz", home=home).archive_path


def _restore(archive: Path, home: Path) -> tuple[RestoreStepResult, str | None]:
    target = home.parent / "restored"
    log = home.parent / "audit.jsonl"
    # force: the set may hold a copy of the log, which is then moved aside and read too.
    result = restore_backup(archive, home=target, force=True, decision_log_path=log)
    return next(s for s in result.steps if s.name == "crypto-shred-replay"), _key(target)


def _edit(receipt: Path, **changes: object) -> None:
    data = {**json.loads(receipt.read_text()), **changes}
    receipt.write_text(json.dumps({k: v for k, v in data.items() if v is not None}))


@pytest.mark.parametrize("fingerprint", [True, False], ids=["fingerprint", "older-receipt"])
def test_a_key_made_after_the_shred_is_kept(home: Path, fingerprint: bool) -> None:
    receipt = _shred(home)
    if not fingerprint:  # as releases before v0.111.0 wrote it
        _edit(receipt, dek_fingerprint=None)
    new = _capture(home)

    step, key = _restore(_backup(home), home)

    assert step.ok is True, step.detail
    assert key == new, "the restore destroyed the key of a later capture"
    assert "0 resurrected DEK(s) re-destroyed" in step.detail
    assert "1 newer key(s) kept" in step.detail


@pytest.mark.parametrize("fingerprint", [True, False], ids=["fingerprint", "older-receipt"])
def test_the_shredded_key_is_destroyed_again(home: Path, fingerprint: bool) -> None:
    archive = _backup(home)
    receipt = _shred(home)
    if not fingerprint:
        _edit(receipt, dek_fingerprint=None)

    step, key = _restore(archive, home)

    assert step.ok is True, step.detail
    assert key is None
    assert "1 resurrected DEK(s) re-destroyed" in step.detail
    assert "kept" not in step.detail


def test_the_fingerprint_decides_when_the_clock_was_wrong(home: Path) -> None:
    """The key of the receipt is the shredded one, whatever the times say."""
    archive = _backup(home)
    _edit(_shred(home), erased_at="2001-01-01T00:00:00+00:00")

    step, key = _restore(archive, home)

    assert (step.ok, key) == (True, None), step.detail


def test_every_key_older_than_the_last_shred_is_destroyed(home: Path) -> None:
    """A second shred of the item replaces its receipt; the first key is still erased."""
    first = _backup(home)
    _shred(home)
    _capture(home)
    _shred(home)

    step, key = _restore(first, home)

    assert (step.ok, key) == (True, None), step.detail


@pytest.mark.parametrize("change", [{"erased_at": None}, {"erased_at": "yesterday"}])
def test_a_key_that_cannot_be_told_apart_is_kept_and_fails_the_restore(
    home: Path, change: dict[str, object]
) -> None:
    receipt = _shred(home)
    _edit(receipt, dek_fingerprint=None, **change)
    new = _capture(home)

    step, key = _restore(_backup(home), home)

    assert key == new, "a key was destroyed on doubt"
    assert step.ok is False
    assert RUN in step.detail and "cannot be told" in step.detail
    assert "nova pii erase" in step.detail and "keep it" in step.detail  # what to do
    assert SUBJECT not in step.detail.replace("subject", "")


def test_a_key_without_a_readable_time_is_kept_and_fails_the_restore(home: Path) -> None:
    _shred(home)
    new = _capture(home)
    conn = sqlite3.connect(home / "dek.db")
    conn.execute("UPDATE data_subject_deks SET created_at = 'unknown'")
    conn.commit()
    conn.close()

    step, key = _restore(_backup(home), home)

    assert (step.ok, key) == (False, new), step.detail


def test_a_later_shred_of_another_capsule_decides(home: Path) -> None:
    """Newer than the first shred, but destroyed by the second: not reported as kept."""
    _shred(home, "run-001")
    _capture(home)
    archive = _backup(home)
    _shred(home, "run-002")

    step, key = _restore(archive, home)

    assert (step.ok, key) == (True, None), step.detail
    assert "kept" not in step.detail


def test_a_key_older_than_the_logged_shred_is_not_called_newer(home: Path) -> None:
    """The set holds the receipt of the first shred only; the log also has the second.

    The key between them was destroyed, but only the times say so: it is kept, not
    reported as a newer key, and the restore fails.
    """
    _shred(home)
    between = _capture(home)
    archive = _backup(home)
    _shred(home)
    shutil.rmtree(home)

    step, key = _restore(archive, home)

    assert (step.ok, key) == (False, between), step.detail
    assert "newer key(s) kept" not in step.detail
    assert RUN in step.detail and "cannot be told" in step.detail
    assert "nova pii erase" in step.detail and "keep it" in step.detail  # what to do


@pytest.mark.parametrize("fingerprint", [True, False], ids=["fingerprint", "older-receipt"])
def test_a_key_made_while_the_sweep_finishes_is_not_destroyed(
    home: Path, monkeypatch: pytest.MonkeyPatch, fingerprint: bool
) -> None:
    """A capture may get in after the key is gone and before the record has its time.

    The sweep still has to empty the WAL and write the receipt then; a reader of the key
    store can make that last seconds.
    """
    write_receipt = SweepExecutor._write_receipt
    made: list[str] = []

    def write_while_a_capture_runs(self: SweepExecutor, *args: Any) -> str | None:
        capture = threading.Thread(target=lambda: made.append(_capture(home)))
        capture.start()
        capture.join(timeout=60)
        return write_receipt(self, *args)

    monkeypatch.setattr(SweepExecutor, "_write_receipt", write_while_a_capture_runs)
    receipt = _shred(home, key_after=True)
    if not fingerprint:
        _edit(receipt, dek_fingerprint=None)

    step, key = _restore(_backup(home), home)

    assert [key] == made, "the restore destroyed the key of a later capture"
    assert step.ok is False
    assert RUN in step.detail and "cannot be told" in step.detail
    assert "nova pii erase" in step.detail and "keep it" in step.detail  # what to do


def test_a_record_that_destroyed_nothing_does_not_date_a_shred(home: Path) -> None:
    """``already_shredded`` is logged on each later sweep, also after a new capture."""
    receipt = _shred(home)
    new = _capture(home)
    record = {"action": "crypto-shred", "outcome": "applied", "item_id": RUN,
              "swept_at": "2999-01-01T00:00:00+00:00", "reason": "already_shredded",
              "erasure_receipt_ref": str(receipt)}
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id=RUN, details=record
    )

    step, key = _restore(_backup(home), home)

    assert (step.ok, key) == (True, new), step.detail
