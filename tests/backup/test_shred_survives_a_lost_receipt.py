"""A key that a sweep destroyed is on record, and only a key that it destroyed.

A restore of an older set destroys again what the audit log and its receipts say was
destroyed. Both are written after the key is gone, so a sweep that is cut off, or that cannot
write them, left a key that a restore brought back without a word. The proof is therefore
kept in ``dek.db`` itself, in the transaction that deletes the key: it is there when the key
is gone, and never when it is not.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import (
    RetentionActionRecord,
    RetentionBinding,
    SweepItem,
    SweepOutcome,
)
from novafabric.retention.sweep import HoldContext, plan_sweep

SUBJECT = "subj"
PEPPER = b"lost-receipt-pepper"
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


def _capture(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(SUBJECT)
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


def _receipts(home: Path) -> Path:
    return home / "evidence" / "erasure"


def _sweep(
    home: Path,
    *runs: str,
    by_id: bool = False,
    locked: tuple[str, ...] = (),
    last_check: Callable[[list[Any]], dict[str, str]] | None = None,
) -> dict[str, RetentionActionRecord]:
    """One ``nova retention apply`` over the capsules *runs*, which all carry the subject."""
    created = datetime.now(timezone.utc) - timedelta(days=1)
    items = [
        SweepItem(item_id=run, created_at=created, pii_subject_id=SUBJECT)
        if by_id
        else SweepItem(
            item_id=run, created_at=created, pii_subject_refs=[subject_ref(PEPPER, SUBJECT)]
        )
        for run in runs
    ]
    store = DEKStore(home / "dek.db")
    try:
        records = SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
            dek_store=store, receipt_dir=_receipts(home), retention_months=0,
            hold_check=lambda d: "worm_hold" if d.item.item_id in locked else None,
            hold_check_all=last_check, pepper=PEPPER,
        ).execute(plan_sweep(items, [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()
    return {r.item_id: r for r in records}


def _applied(home: Path) -> list[str]:
    """The items whose key the audit log says was destroyed."""
    entries = AuditLog(home.parent / "audit.jsonl").select([AuditEventType.RETENTION_ACTION])
    return [
        e["details"]["item_id"]
        for e in entries
        if e["details"]["outcome"] == "applied"
        and e["details"].get("reason") not in ("no_dek", "already_shredded")
    ]


def _backup(home: Path, name: str = "set") -> Path:
    return create_backup(home.parent / f"{name}.tar.gz", home=home).archive_path


def _restore(archive: Path, home: Path) -> tuple[RestoreStepResult, str | None]:
    target = home.parent / "restored"
    log = home.parent / "audit.jsonl"
    result = restore_backup(archive, home=target, force=True, decision_log_path=log)
    return next(s for s in result.steps if s.name == "crypto-shred-replay"), _key(target)


class _Killed(BaseException):
    pass


def _killed_before_the_key_is_gone(home: Path, *runs: str) -> None:
    """In the last check, after everything a sweep writes ahead; nothing is tidied up."""

    def last_check(_: list[Any]) -> dict[str, str]:
        raise _Killed

    before = _key(home)
    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(Path, "unlink", lambda *_a, **_k: None)
        dying.setattr(AuditLog, "append", lambda *_a, **_k: None)
        with pytest.raises(_Killed):
            _sweep(home, *runs, last_check=last_check)
    assert _key(home) == before is not None


def _killed_after_the_key_is_gone(home: Path, *runs: str, by_id: bool = False) -> None:
    real = DEKStore.erase_subject

    def erase_subject(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise _Killed

    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(DEKStore, "erase_subject", erase_subject)
        dying.setattr(AuditLog, "append", lambda *_a, **_k: None)
        with pytest.raises(_Killed):
            _sweep(home, *runs, by_id=by_id)
    assert _key(home) is None and _applied(home) == []


def _no_receipt_can_be_written(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.replace

    def replace(src: Any, dst: Any, **kwargs: Any) -> None:
        if str(dst).endswith(".receipt.json"):
            raise OSError(5, "Input/output error", str(dst))
        real(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", replace)


def test_a_key_that_no_sweep_destroyed_survives_a_restore(home: Path) -> None:
    """An earlier shred of the capsule says nothing about the key of a later capture."""
    with pytest.MonkeyPatch.context() as broken:
        _no_receipt_can_be_written(broken)
        assert _sweep(home, "run-1")["run-1"].outcome is SweepOutcome.APPLIED
    _sweep(home, "run-1")  # puts the receipt right
    _capture(home)
    live = _key(home)
    _killed_before_the_key_is_gone(home, "run-1")
    assert _sweep(home, "run-1", locked=("run-1",))["run-1"].reason == "worm_hold"
    assert _key(home) == live

    step, key = _restore(_backup(home), home)
    assert key == live, "the restore destroyed a key that no sweep destroyed"
    assert step.ok is True, step.detail


def test_a_lost_key_store_does_not_pass_for_a_destroyed_key(home: Path) -> None:
    """A locked capsule needs the key, and the older set still has it."""
    archive, live = _backup(home), _key(home)
    _killed_before_the_key_is_gone(home, "run-1")
    for path in home.glob("dek.db*"):
        path.unlink()

    _sweep(home, "run-0", "run-1", locked=("run-0",))
    step, key = _restore(archive, home)
    assert key == live, "the restore destroyed a key that no sweep destroyed"
    assert step.ok is True, step.detail
    assert _applied(home) == []


@pytest.mark.parametrize("by_id", [False, True])
@pytest.mark.parametrize(
    ("runs", "locked"),
    [
        (("run-1",), ()),
        (("run-0", "run-1"), ()),
        (("run-1",), ("run-1",)),  # locked since
        (("run-2",), ("run-2",)),  # the capsule is gone, another one stays
        ((), ()),
    ],
)
def test_the_next_sweep_records_a_shred_that_was_cut_off(
    home: Path, runs: tuple[str, ...], locked: tuple[str, ...], by_id: bool
) -> None:
    """Whatever became of the capsule since: the key is gone, and that goes on record."""
    archive = _backup(home)
    _killed_after_the_key_is_gone(home, "run-1", by_id=by_id)
    note = _note(home)

    _sweep(home, *runs, by_id=by_id, locked=locked)
    assert _applied(home) == ["run-1"]
    assert (_receipts(home) / f"shred.{note[0]}.receipt.json").is_file()
    step, key = _restore(archive, home)
    assert key is None, "the restore brought the destroyed key back"
    assert step.ok is True and "1 resurrected DEK(s) re-destroyed" in step.detail

    _sweep(home, *runs, by_id=by_id, locked=locked)
    assert _applied(home) == ["run-1"], "recorded twice"


def test_a_sweep_cut_off_after_the_audit_entry_records_nothing_twice(home: Path) -> None:
    real = AuditLog.append

    def append(self: AuditLog, *args: Any, **kwargs: Any) -> None:
        real(self, *args, **kwargs)
        raise _Killed

    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(AuditLog, "append", append)
        with pytest.raises(_Killed):
            _sweep(home, "run-1")
    assert _applied(home) == ["run-1"]
    _sweep(home, "run-1")
    assert _applied(home) == ["run-1"]


def test_an_audit_entry_that_failed_is_written_by_the_next_sweep(home: Path) -> None:
    def full(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(AuditLog, "append", full)
        with pytest.raises(OSError, match="No space"):
            _sweep(home, "run-1")
    assert _key(home) is None and _applied(home) == []
    _sweep(home, "run-1")
    assert _applied(home) == ["run-1"]


@pytest.mark.parametrize("by_id", [False, True])
def test_a_receipt_that_failed_is_written_by_the_next_sweep(home: Path, by_id: bool) -> None:
    archive = _backup(home)
    with pytest.MonkeyPatch.context() as broken:
        _no_receipt_can_be_written(broken)
        record = _sweep(home, "run-1", by_id=by_id)["run-1"]
    assert _key(home) is None
    assert record.outcome is SweepOutcome.APPLIED  # the key is gone: that is the truth
    assert (record.reason or "").startswith("receipt_not_written: ")
    step, key = _restore(archive, home)  # the key store's note stands in for the receipt
    assert key is None and step.ok is True, step.detail

    _sweep(home, "run-1", by_id=by_id, locked=("run-1",))
    assert _applied(home) == ["run-1"]
    step, key = _restore(archive, home)
    assert key is None and step.ok is True, step.detail


def _note(home: Path) -> tuple[Any, ...]:
    conn = sqlite3.connect(home / "dek.db")
    row = conn.execute("SELECT * FROM unrecorded_erasures").fetchone()
    conn.close()
    return tuple(row)


@pytest.mark.parametrize("there", ["later", "earlier", "not a receipt"])
def test_a_late_receipt_replaces_nothing(home: Path, there: str) -> None:
    """The capsule was shredded twice; the note of one of them is written last."""
    receipt = _receipts(home) / "run-1.receipt.json"
    if there == "earlier":
        _sweep(home, "run-1")
        _capture(home)
        archive = _backup(home)
        with pytest.MonkeyPatch.context() as broken:
            _no_receipt_can_be_written(broken)
            _sweep(home, "run-1")
    else:
        archive = _backup(home)
        _killed_after_the_key_is_gone(home, "run-1")
    note = _note(home)
    if there == "later":
        _capture(home)
        archive = _backup(home)
        _sweep(home, "run-1")
        conn = sqlite3.connect(home / "dek.db")  # the note of the first shred is still there
        conn.execute("INSERT INTO unrecorded_erasures VALUES (?, ?, ?)", note)
        conn.commit()
        conn.close()
    elif there == "not a receipt":
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{", encoding="utf-8")
    before = receipt.read_text(encoding="utf-8")

    _sweep(home)
    assert receipt.read_text(encoding="utf-8") == before
    late = _receipts(home) / f"shred.{note[0]}.receipt.json"
    assert json.loads(late.read_text(encoding="utf-8")) == json.loads(note[1])
    step, key = _restore(archive, home)
    assert key is None and step.ok is True, step.detail


def _sweep_of(home: Path, subject: str, run: str = "run-1") -> RetentionActionRecord:
    """A sweep of *run*, which names *subject* now."""
    item = SweepItem(
        item_id=run,
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_id=subject,
    )
    store = DEKStore(home / "dek.db")
    [record] = SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
        dek_store=store, receipt_dir=_receipts(home), retention_months=0,
        hold_check=lambda _: None, pepper=PEPPER,
    ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    store.close()
    return record


@pytest.mark.parametrize("late", [True, False])
def test_the_receipts_of_two_subjects_of_one_capsule_name_are_both_kept(
    home: Path, late: bool
) -> None:
    """The directory was used again. A restore must repeat both shreds."""
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("other")
    archive = _backup(home)
    if late:
        _killed_after_the_key_is_gone(home, "run-1")
        note = _note(home)
        store.forget_erasure(note[0])
        _sweep_of(home, "other")
        store._conn.execute("INSERT INTO unrecorded_erasures VALUES (?, ?, ?)", note)
        store._conn.commit()
        _sweep(home)
    else:
        _sweep(home, "run-1")
        _sweep_of(home, "other")
    store.close()
    named = {json.loads(p.read_text())["subject_id"] for p in _receipts(home).iterdir()}
    assert named == {SUBJECT, "other"}

    step, key = _restore(archive, home)
    assert key is None and step.ok is True, step.detail
    restored = DEKStore(home.parent / "restored" / "dek.db")
    assert restored.list_subjects() == []
    restored.close()


@pytest.mark.parametrize("trouble", ["long name", "unreadable", "disk", "disk, unreadable"])
def test_a_record_never_names_the_receipt_of_another_subject(home: Path, trouble: str) -> None:
    """The directory was used again, and the new receipt meets a difficulty."""
    if "unreadable" in trouble and os.geteuid() == 0:
        pytest.skip("needs file permissions")
    run = "r" * 225 if trouble == "long name" else "run-1"
    first = _receipts(home) / f"{run}.receipt.json"
    _sweep(home, run)
    DEKStore(home / "dek.db").get_or_create_dek("other")
    archive = _backup(home)
    before = first.read_bytes()
    if "unreadable" in trouble:
        first.chmod(0)
    with pytest.MonkeyPatch.context() as broken:
        if "disk" in trouble:
            _no_receipt_can_be_written(broken)
        record = _sweep_of(home, "other", run)
    first.chmod(0o600)
    assert first.read_bytes() == before
    assert record.outcome is SweepOutcome.APPLIED
    assert record.erasure_receipt_ref != str(first)

    def restored() -> tuple[bool, bool]:
        step, _ = _restore(archive, home)
        store = DEKStore(home.parent / "restored" / "dek.db")
        try:
            return step.ok, store.get_dek("other") is not None
        finally:
            store.close()

    if "disk" in trouble:
        assert (record.reason or "").startswith("receipt_not_written: ")
        assert restored() == (True, False)  # from the note in the key store
        _sweep(home)
    assert restored() == (True, False)


@pytest.mark.parametrize("length", [225, 242])  # a longer one is refused, and keeps the key
def test_a_long_capsule_name_does_not_keep_the_receipt_from_its_place(
    home: Path, length: int
) -> None:
    run = "r" * length
    archive = _backup(home)
    first = _sweep(home, run)[run]
    assert first.reason is None, first
    again = _sweep(home, run)[run]
    assert (again.outcome, again.reason) == (SweepOutcome.APPLIED, "already_shredded")
    step, key = _restore(archive, home)
    assert key is None and step.ok is True, step.detail


@pytest.mark.parametrize("killed", [True, False])
def test_a_capsule_whose_receipt_came_late_still_reads_as_shredded(
    home: Path, killed: bool
) -> None:
    if killed:
        _killed_after_the_key_is_gone(home, "run-1")
    else:
        with pytest.MonkeyPatch.context() as broken:
            _no_receipt_can_be_written(broken)
            _sweep(home, "run-1")
    archive = _backup(home)
    _sweep(home)
    for _ in range(2):
        again = _sweep(home, "run-1")["run-1"]
        assert (again.outcome, again.reason) == (SweepOutcome.APPLIED, "already_shredded")
        assert Path(again.erasure_receipt_ref or "").is_file()
    # A capsule that never had a shred does not borrow it, though it names the same subject.
    assert _sweep(home, "run-2")["run-2"].reason == "pii_subject_unresolved"
    step, _ = _restore(archive, home)
    assert step.ok is True, step.detail


def test_the_key_stays_when_its_destruction_cannot_be_noted(home: Path) -> None:
    conn = sqlite3.connect(home / "dek.db")
    conn.execute(
        "CREATE TRIGGER no_note BEFORE INSERT ON unrecorded_erasures "
        "BEGIN SELECT RAISE(ABORT, 'no note'); END"
    )
    conn.commit()
    conn.close()
    before = _key(home)
    assert _sweep(home, "run-1")["run-1"].outcome is SweepOutcome.ERROR
    assert _key(home) == before
    assert _applied(home) == [] and not list(_receipts(home).glob("*"))


def test_a_refused_shred_leaves_nothing_behind(home: Path) -> None:
    record = _sweep(home, "run-1", last_check=lambda _: {"run-1": "worm_hold"})["run-1"]
    assert record.reason == "worm_hold" and _key(home) is not None
    assert not list(_receipts(home).glob("*"))
    _sweep(home)
    assert _applied(home) == []


def test_a_receipt_names_the_subject_and_is_for_its_owner_only(home: Path) -> None:
    _sweep(home, "run-1")
    receipt = _receipts(home) / "run-1.receipt.json"
    assert SUBJECT in receipt.read_text(encoding="utf-8")
    assert stat.S_IMODE(receipt.stat().st_mode) == 0o600


def _moved(home: Path) -> Path:
    """The home goes to another folder. The audit log stays, with the old paths in it."""
    new = home.parent / "moved"
    home.rename(new)
    return new


@pytest.mark.parametrize("late", [True, False])
def test_a_moved_home_restores_after_the_next_sweep(home: Path, late: bool) -> None:
    """That sweep names the receipt at its new path; the record that owns it, at the old one."""
    if late:
        _killed_after_the_key_is_gone(home, "run-1")
        _sweep(home)
    else:
        _sweep(home, "run-1")
    new = _moved(home)
    assert _sweep(new, "run-1")["run-1"].reason == "already_shredded"
    step, _ = _restore(_backup(new), new)
    assert step.ok is True, step.detail


@pytest.mark.parametrize("what", ["other subject", "other capsule", "gone", "not in the log"])
def test_a_receipt_of_the_same_name_is_not_taken_for_the_one_in_the_log(
    home: Path, what: str
) -> None:
    """The record at the new path counts as a repeat only when its receipt says the same."""
    _killed_after_the_key_is_gone(home, "run-1")
    _sweep(home)
    [old] = _receipts(home).glob("shred.*.receipt.json")
    new = _receipts(home.parent / "moved") / old.name
    new.parent.mkdir(parents=True)
    receipt = json.loads(old.read_text())
    if what == "other subject":
        receipt["subject_id"] = "other"
    if what == "other capsule":
        receipt["capsule_ids_affected"] = ["run-9"]
    if what == "not in the log":
        new = new.with_name("shred.01JABCDEFGHJKMNPQRSTVWXYZ0.receipt.json")
    if what != "gone":
        new.write_text(json.dumps(receipt))
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("other")
    store.close()
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-1",
        details={
            "record_id": "01JABCDEFGHJKMNPQRSTVWXYZ1", "item_id": "run-1",
            "action": "crypto-shred", "outcome": "applied", "reason": "already_shredded",
            "erasure_receipt_ref": str(new),
        },
    )
    step, _ = _restore(_backup(home), home)
    restored = DEKStore(home.parent / "restored" / "dek.db")
    assert [r.subject_id for r in restored.list_subjects()] == ["other"]
    restored.close()
    # "gone": the only receipt of that name is the one the log speaks of.
    assert step.ok is (what == "gone"), step.detail
