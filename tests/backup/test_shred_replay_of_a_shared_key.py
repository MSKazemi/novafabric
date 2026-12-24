"""A restore accepts what a sweep logs when it shreds a subject with several capsules.

The first capsule's record is ``applied`` with its own receipt. The key is gone by the
second, whose record is ``applied`` / ``already_shredded`` and names the receipt of the
first. The replay took only a receipt named after the record's own item, so every restore
that read such a log failed.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

SUBJECT = "subj"
PEPPER = b"test-pepper"
RUNS = ("run-1", "run-2", "run-3")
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
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()
    return home


def _sweep(home: Path) -> list[tuple[str, str | None]]:
    """One sweep over three capsules of the subject: ``(outcome, reason)`` of each."""
    created = datetime.now(timezone.utc) - timedelta(days=1)
    items = [
        SweepItem(item_id=run, created_at=created, pii_subject_refs=[subject_ref(PEPPER, SUBJECT)])
        for run in RUNS
    ]
    store = DEKStore(home / "dek.db")
    try:
        records = SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
            dek_store=store, receipt_dir=_receipts(home), retention_months=0,
            hold_check=lambda _: None, pepper=PEPPER,
        ).execute(plan_sweep(items, [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()
    return [(r.outcome.value, r.reason) for r in records]


def _receipts(home: Path) -> Path:
    return home / "evidence" / "erasure"


def _backup(home: Path) -> Path:
    return create_backup(home.parent / "set.tar.gz", home=home).archive_path


def _restore(archive: Path, home: Path) -> tuple[RestoreStepResult, set[str]]:
    target = home.parent / "restored"
    log = home.parent / "audit.jsonl"
    result = restore_backup(archive, home=target, force=True, decision_log_path=log)
    conn = sqlite3.connect(target / "dek.db")
    subjects = {r[0] for r in conn.execute("SELECT subject_id FROM data_subject_deks")}
    conn.close()
    return next(s for s in result.steps if s.name == "crypto-shred-replay"), subjects


@pytest.mark.parametrize("taken", ["before", "after"])
def test_a_shared_shred_restores_and_the_key_stays_destroyed(home: Path, taken: str) -> None:
    before = _backup(home) if taken == "before" else None
    assert _sweep(home) == [
        ("applied", None), ("applied", "already_shredded"), ("applied", "already_shredded")
    ]

    step, subjects = _restore(before or _backup(home), home)

    assert step.ok is True, step.detail
    assert subjects == set()
    assert "record(s) of the same shred" in step.detail


def test_the_receipt_of_the_shred_is_still_needed(home: Path) -> None:
    """The repeats lean on the first record, so its receipt must be there."""
    archive = _backup(home)
    _sweep(home)
    (_receipts(home) / "run-1.receipt.json").unlink()

    step, subjects = _restore(archive, home)

    assert (step.ok, subjects) == (False, {SUBJECT})
    assert "1 record(s) unresolvable" in step.detail


@pytest.mark.parametrize("reason", ["already_shredded", None])
def test_a_record_still_cannot_borrow_a_receipt_no_shred_record_owns(
    home: Path, reason: str | None
) -> None:
    archive = _backup(home)
    receipt = _receipts(home) / "victim.receipt.json"
    receipt.parent.mkdir(parents=True)
    erased = "2999-01-01T00:00:00+00:00"
    receipt.write_text(json.dumps({"subject_id": SUBJECT, "erased_at": erased}))
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-9",
        details={"action": "crypto-shred", "outcome": "applied", "item_id": "run-9",
                 "reason": reason, "erasure_receipt_ref": str(receipt)},
    )

    step, subjects = _restore(archive, home)

    assert (step.ok, subjects) == (False, {SUBJECT})
    assert "unresolvable" in step.detail
