"""A damaged erasure receipt leaves its own shred unproven and stops no other.

The replay reads the receipt of each logged crypto-shred from a file. A file that is not
UTF-8, or JSON nested too deeply to parse, used to raise out of the whole replay, so the
keys of every other shred came back with the set.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.audit import AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

PEPPER = b"damaged-receipt-pepper"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)
RUNS = {"run-a": "alice", "run-b": "bob"}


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
    return home


def _shred(home: Path, run: str, subject: str) -> None:
    item = SweepItem(
        item_id=run,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_refs=[subject_ref(PEPPER, subject)],
    )
    store = DEKStore(home / "dek.db")
    try:
        SweepExecutor(
            registry="reg", principal="test",
            audit_log=AuditLog(home.parent / "audit.jsonl"), dek_store=store,
            receipt_dir=home / "evidence" / "erasure", retention_months=0, pepper=PEPPER,
        ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()


def _subjects(home: Path) -> set[str]:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return {row[0] for row in conn.execute("SELECT subject_id FROM data_subject_deks")}
    finally:
        conn.close()


@pytest.mark.parametrize(
    "content", [b"\xff\xfe damaged", b"[" * 100_000], ids=["not-utf-8", "too-deep"]
)
def test_a_damaged_receipt_does_not_stop_the_other_shreds(home: Path, content: bytes) -> None:
    store = DEKStore(home / "dek.db")
    for subject in RUNS.values():
        store.get_or_create_dek(subject)
    store.close()
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    for run, subject in RUNS.items():
        _shred(home, run, subject)
    (home / "evidence" / "erasure" / "run-a.receipt.json").write_bytes(content)

    result = restore_backup(
        archive, home=home, force=True, decision_log_path=home.parent / "audit.jsonl"
    )

    replay = next(s for s in result.steps if s.name == "crypto-shred-replay")
    assert not result.ok
    assert not replay.ok
    assert "unresolvable" in replay.detail
    assert _subjects(home) == {"alice"}  # unproven, so reported; bob's is destroyed again
