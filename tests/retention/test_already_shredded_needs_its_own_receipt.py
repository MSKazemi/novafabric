"""``already_shredded`` is said of the subject that the capsule names, or not at all.

A receipt lies under the name of its capsule. The name can be used again, for a capsule of
someone else: that receipt then says nothing about the key of the new capsule.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.audit import AuditLog
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionActionRecord, RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

PEPPER = b"own-receipt-pepper"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)
UNRESOLVED = ("skipped", "pii_subject_unresolved")
SHREDDED = ("applied", "already_shredded")

#: What v0.122.0 writes. An earlier release had no ``dek_fingerprint``.
RECEIPT_OF_V0_122_0 = """{
  "subject_id": "alice",
  "erased_at": "2026-11-02T09:15:00.123456Z",
  "capsule_ids_affected": [
    "run-1"
  ],
  "method": "aes-256-gcm-dek-destruction",
  "legal_basis": "GDPR Art.17",
  "dek_fingerprint": "sha256:%s"
}
""" % ("ab" * 32)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    store = DEKStore(tmp_path / "dek.db")
    for subject in ("alice", "bob"):
        store.get_or_create_dek(subject)
    store.close()
    (tmp_path / "receipts").mkdir()
    return tmp_path


def _sweep(
    home: Path,
    subject: str,
    *,
    made_with: bytes = PEPPER,
    pepper: bytes | None = PEPPER,
    by_id: bool = False,
) -> RetentionActionRecord:
    """A sweep of ``run-1``, a capsule of *subject*.

    The capsule names it by HMAC, or *by_id* as ``metadata.pii_subject_id``.
    """
    item = SweepItem(
        item_id="run-1",
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_id=subject if by_id else None,
        pii_subject_refs=[] if by_id else [subject_ref(made_with, subject)],
    )
    store = DEKStore(home / "dek.db")
    try:
        [record] = SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(home / "audit.jsonl"),
            dek_store=store, receipt_dir=home / "receipts", retention_months=0,
            hold_check=lambda _: None, pepper=pepper,
        ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()
    return record


def _said(record: RetentionActionRecord) -> tuple[str, str | None]:
    return record.outcome.value, record.reason


def _has_key(home: Path, subject: str) -> bool:
    store = DEKStore(home / "dek.db")
    try:
        return store.get_dek(subject) is not None
    finally:
        store.close()


def test_a_live_key_is_not_called_shredded_for_the_receipt_of_another_subject(
    home: Path,
) -> None:
    assert _said(_sweep(home, "alice")) == ("applied", None)
    # The name is used again for a capsule of bob, captured with another pepper.
    record = _sweep(home, "bob", made_with=b"another pepper")
    assert _said(record) == UNRESOLVED and record.erasure_receipt_ref is None
    assert _has_key(home, "bob")


def test_a_key_that_is_gone_for_another_reason_is_not_called_shredded(home: Path) -> None:
    _sweep(home, "alice")
    store = DEKStore(home / "dek.db")
    store.erase_subject("bob", ["run-1"], 0)
    store.close()
    assert _said(_sweep(home, "bob")) == UNRESOLVED
    assert _said(_sweep(home, "alice")) == SHREDDED


@pytest.mark.parametrize("by_id", [False, True])
def test_the_receipt_of_each_subject_of_a_reused_name_is_found(home: Path, by_id: bool) -> None:
    done = {subject: _sweep(home, subject, by_id=by_id) for subject in ("alice", "bob")}
    for subject, record in done.items():
        again = _sweep(home, subject, by_id=by_id)
        assert _said(again) == SHREDDED
        assert again.erasure_receipt_ref == record.erasure_receipt_ref


@pytest.mark.parametrize("pepper", [PEPPER, None])
def test_a_subject_named_by_id_is_read_from_its_own_receipt(
    home: Path, pepper: bytes | None
) -> None:
    first = _sweep(home, "alice", pepper=pepper, by_id=True)
    again = _sweep(home, "alice", pepper=pepper, by_id=True)
    assert _said(again) == SHREDDED
    assert again.erasure_receipt_ref == first.erasure_receipt_ref


def test_a_subject_named_by_id_that_no_receipt_names_has_no_key(home: Path) -> None:
    _sweep(home, "alice", by_id=True)
    record = _sweep(home, "carol", by_id=True)
    assert _said(record) == ("applied", "no_dek") and record.erasure_receipt_ref is None


@pytest.mark.parametrize("fingerprint", [True, False])
def test_a_shred_by_an_older_release_still_reads_as_shredded(
    home: Path, fingerprint: bool
) -> None:
    stored = json.loads(RECEIPT_OF_V0_122_0)
    text = RECEIPT_OF_V0_122_0
    if not fingerprint:
        del stored["dek_fingerprint"]
        text = json.dumps(stored, indent=2) + "\n"
    receipt = home / "receipts" / "run-1.receipt.json"
    receipt.write_text(text, encoding="utf-8")
    store = DEKStore(home / "dek.db")
    store.erase_subject("alice", ["run-1"], 0)
    store.close()
    record = _sweep(home, "alice")
    assert _said(record) == SHREDDED and record.erasure_receipt_ref == str(receipt)


@pytest.mark.parametrize("trouble", ["no pepper", "other pepper", "damaged", "unreadable"])
def test_what_cannot_be_decided_is_not_claimed(home: Path, trouble: str) -> None:
    if trouble == "unreadable" and os.geteuid() == 0:
        pytest.skip("needs file permissions")
    _sweep(home, "alice")
    receipt = home / "receipts" / "run-1.receipt.json"
    if trouble == "damaged":
        receipt.write_text("{", encoding="utf-8")
    if trouble == "unreadable":
        receipt.chmod(0)
    pepper = {"no pepper": None, "other pepper": b"rotated"}.get(trouble, PEPPER)
    expected = ("skipped", "pii_pepper_unavailable") if trouble == "no pepper" else UNRESOLVED
    assert _said(_sweep(home, "alice", pepper=pepper)) == expected
