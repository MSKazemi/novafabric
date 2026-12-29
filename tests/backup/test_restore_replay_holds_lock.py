"""A legal hold placed while a restore destroys a key again is never ignored.

The replay of ``nova restore`` read the holds and then destroyed the key, and hold
placement shared no lock with it: ``hold create`` reported success and the key went
right after. Pinned for the three replays (the retention sweep's record, the logged
erasure's fingerprint, the erasure queue):

* a placement made while the key is being destroyed returns only after it, and says so;
* a hold placed after the replay started and before the lock is taken keeps the key;
* when the holds cannot be locked, the key is kept and the step fails.
"""

from __future__ import annotations

import errno
import json
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from retention.test_hold_during_delete import _Placement
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore, restore_backup
from novafabric.backup.models import RestoreResult, RestoreStepResult
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention import holds
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import WAITED_FOR_DELETE, HoldLockError, place_hold
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

pytest.importorskip("fcntl")

runner = CliRunner()
SUBJECT = "subj-erased"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVA_PII_PEPPER", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    home = tmp_path / "home"
    (home / "capsules" / "run1").mkdir(parents=True)
    (home / "capsules" / "run1" / "capsule.yaml").write_text("run_id: run1\n")
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    store = DEKStore(home / "dek.db")
    try:
        store.get_or_create_dek(SUBJECT)
    finally:
        store.close()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return home


def _key_is_there(home: Path) -> bool:
    conn = sqlite3.connect(home / "dek.db")
    try:
        row = conn.execute(
            "SELECT 1 FROM data_subject_deks WHERE subject_id = ?", (SUBJECT,)
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def _by_sweep(home: Path, log: Path) -> None:
    item = SweepItem(
        item_id="run1",
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_id=SUBJECT,
    )
    store = DEKStore(home / "dek.db")
    try:
        SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(log), dek_store=store,
            receipt_dir=home / "evidence" / "erasure", retention_months=0,
            hold_check=lambda _: None,
        ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()


def _by_logged_erasure(home: Path, log: Path) -> None:
    res = runner.invoke(app, ["pii", "erase", SUBJECT, "--retention-months", "0"])
    assert res.exit_code == 0, res.output


def _by_queue(home: Path, log: Path) -> None:
    """A queued erasure with a log entry that carries no key fingerprint."""
    queue = eq.ErasureQueue(home / "erasure.db")
    try:
        request = queue.create_request(subject_id=SUBJECT, capsule_ids=["run1"])
        final = eq.execute_request(queue, request, home=home, retention_months=0)
    finally:
        queue.close()
    AuditLog(log).append(
        event_type=AuditEventType.ERASURE_REQUEST,
        actor="dashboard:test",
        resource_id="request-1",
        details={"state": "COMPLETED", "receipt_sha256": final.receipt_sha256},
    )


ERASE = [
    pytest.param(_by_sweep, "crypto-shred-replay", id="sweep-record"),
    pytest.param(_by_logged_erasure, "crypto-shred-replay", id="logged-erasure"),
    pytest.param(_by_queue, "erasure-record-check", id="erasure-queue"),
]

Erase = Callable[[Path, Path], None]


def _restore_over_the_erasure(home: Path, erase: Erase) -> RestoreResult:
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    erase(home, home.parent / "audit.jsonl")
    assert not _key_is_there(home)
    return restore_backup(archive, home=home, force=True)


def _step(result: RestoreResult, name: str) -> RestoreStepResult:
    return next(s for s in result.steps if s.name == name)


@pytest.mark.parametrize(("erase", "step"), ERASE)
def test_a_placement_made_while_the_key_is_destroyed_again_waits(
    home: Path, monkeypatch: pytest.MonkeyPatch, erase: Erase, step: str
) -> None:
    placement = _Placement()
    real = restore._try_force_shred

    def place_then_shred(*args: Any) -> Any:
        placement.start()
        return real(*args)

    monkeypatch.setattr(restore, "_try_force_shred", place_then_shred)

    result = _restore_over_the_erasure(home, erase)

    placement.finish()
    assert placement.returned_early is False, "the hold was reported placed before the key went"
    assert placement.warnings == [WAITED_FOR_DELETE]
    assert _step(result, step).ok, _step(result, step).detail
    assert not _key_is_there(home)


@pytest.mark.parametrize(("erase", "step"), ERASE)
def test_a_hold_placed_before_the_lock_is_taken_keeps_the_key(
    home: Path, monkeypatch: pytest.MonkeyPatch, erase: Erase, step: str
) -> None:
    real = restore.deletion_guard
    placed: list[str] = []

    def place_then_lock(*args: Any, **kwargs: Any) -> Any:
        if not placed:
            placed.append(place_hold("prod", "litigation", actor="legal").hold_id)
        return real(*args, **kwargs)

    monkeypatch.setattr(restore, "deletion_guard", place_then_lock)

    result = _restore_over_the_erasure(home, erase)

    assert placed
    assert not _step(result, step).ok
    assert placed[0] in _step(result, step).detail
    assert _key_is_there(home)
    assert result.ok is False


@pytest.mark.parametrize(("erase", "step"), ERASE)
def test_the_key_is_kept_when_the_holds_cannot_be_locked(
    home: Path, monkeypatch: pytest.MonkeyPatch, erase: Erase, step: str
) -> None:
    def refuse(extra_roots: Any, store: Path | None, opened: ExitStack) -> Any:
        raise HoldLockError(errno.EACCES, "the legal holds cannot be locked", "the-lock-file")

    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    erase(home, home.parent / "audit.jsonl")
    monkeypatch.setattr(holds, "_delete_locks", refuse)

    result = restore_backup(archive, home=home, force=True)

    failed = _step(result, step)
    assert not failed.ok
    assert "the-lock-file" in failed.detail
    assert SUBJECT not in failed.detail
    assert _key_is_there(home)
    assert result.ok is False
    entries = [
        json.loads(line)
        for line in (home.parent / "audit.jsonl").read_text().splitlines()
        if "restore.key_replay" in line
    ]
    assert [(e["details"]["outcome"], e["details"]["reason"]) for e in entries] == [
        ("kept", "holds_not_locked")
    ]
