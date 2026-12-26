"""An erasure reaches the copies that ``nova pii dek-rows`` made of the subject's key row.

The copies under ``<home>/dek-row-backups/`` hold the key. A receipt that says the key was
destroyed must not leave one, and must say so when it cannot tell.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.row_copies import RowCopies
from novafabric.pii.dek.store import (
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    dek_fingerprint,
)
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import place_hold
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVA_AI_ACT_RETENTION_MONTHS", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", "row-copy-pepper")
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ROLE_ASSIGN, actor="test", resource_id="someone"
    )
    store = DEKStore(home / "dek.db")
    for subject in ("alice", "bob"):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _key(home: Path, subject: str) -> str:
    store = DEKStore(home / "dek.db")
    try:
        found = store.get_dek(subject)
        assert found is not None
        return found.dek_hex
    finally:
        store.close()


def _damage(home: Path, column: str, subject: str = "alice") -> None:
    conn = sqlite3.connect(home / "dek.db")
    with conn:
        conn.execute(
            f"UPDATE data_subject_deks SET {column} = X'ff' WHERE subject_id = ?", (subject,)
        )
    conn.close()


def _dek_rows(*args: str) -> Result:
    return CliRunner().invoke(app, ["pii", "dek-rows", *args])


def _row_id() -> str:
    done = _dek_rows("list", "--json")
    [row] = json.loads(done.stdout)["rows"]
    return str(row["row_id"])


def _repair(*args: str) -> None:
    done = _dek_rows("repair", _row_id(), *args, "--confirm")
    assert done.exit_code == 0, done.output


def _remove(*args: str) -> None:
    done = _dek_rows(
        "remove", _row_id(), "--retention-months", "0", "--no-erasure-record", *args, "--confirm"
    )
    assert done.exit_code == 0, done.output


def _copies(home: Path) -> list[Path]:
    return sorted((home / "dek-row-backups").glob("*"))


def _holding(home: Path, key: str) -> list[Path]:
    return [p for p in _copies(home) if key.encode() in p.read_bytes()]


def _erase(home: Path, subject: str = "alice", months: int = 0, **kwargs: object) -> object:
    store = DEKStore(home / "dek.db")
    try:
        return store.erase_subject(subject, [], months, **kwargs)  # type: ignore[arg-type]
    finally:
        store.close()


def test_the_copy_of_a_repaired_row_goes_with_the_key(home: Path) -> None:
    key = _key(home, "alice")
    _damage(home, "tenant_id")
    _repair("--tenant", "default")
    assert _holding(home, key)

    done = CliRunner().invoke(app, ["pii", "erase", "alice", "--retention-months", "0"])

    assert done.exit_code == 0, done.output
    assert not _copies(home)
    assert "may still hold" not in done.output


def test_a_removed_row_is_erased_from_its_copy(home: Path) -> None:
    key = _key(home, "alice")
    _damage(home, "tenant_id")
    _remove()

    result = _erase(home)

    assert isinstance(result, ErasureReceipt)
    assert result.dek_fingerprint == dek_fingerprint(key)
    assert result.key_copies_may_remain is None
    assert not _copies(home)
    with pytest.raises(KeyError):
        _erase(home)


def test_a_copy_with_an_unreadable_name_is_found_by_its_key(home: Path) -> None:
    key = _key(home, "alice")
    _damage(home, "subject_id")
    _repair("--subject", "alice")

    result = _erase(home)

    assert isinstance(result, ErasureReceipt)
    assert result.key_copies_may_remain is None
    assert not _holding(home, key)


def test_copies_of_another_subject_stay_and_are_not_reported(home: Path) -> None:
    key = _key(home, "bob")
    _damage(home, "subject_id", "bob")
    _repair("--subject", "bob")

    result = _erase(home)

    assert isinstance(result, ErasureReceipt)
    assert result.key_copies_may_remain is None
    assert "key_copies_may_remain" not in result.model_dump_json()
    assert _holding(home, key)


def test_a_copy_that_cannot_be_read_is_reported(home: Path) -> None:
    folder = home / "dek-row-backups"
    folder.mkdir()
    (folder / "damaged.db").write_bytes(b"not a database" * 100)

    done = CliRunner().invoke(app, ["pii", "erase", "alice", "--retention-months", "0"])

    assert done.exit_code == 0, done.output
    assert "may still hold" in done.output
    assert (folder / "damaged.db").exists()
    [entry] = [
        json.loads(line)
        for line in (home.parent / "audit.jsonl").read_text().splitlines()
        if '"erasure.request"' in line
    ]
    assert entry["details"]["key_copies_may_remain"] == 1


def test_a_copy_of_unknown_owner_is_reported(home: Path) -> None:
    _damage(home, "subject_id", "bob")
    _remove("--owner-unknown")

    result = _erase(home)

    assert isinstance(result, ErasureReceipt)
    assert result.key_copies_may_remain == 1
    assert _copies(home)


def test_no_key_does_not_pass_over_a_copy_of_unknown_owner(home: Path) -> None:
    _damage(home, "subject_id")
    _remove("--owner-unknown")

    done = CliRunner().invoke(app, ["pii", "erase", "alice", "--retention-months", "0"])

    assert done.exit_code == 1
    assert "may still hold" in done.output


def test_a_copy_that_cannot_be_deleted_is_reported(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damage(home, "tenant_id")
    _repair("--tenant", "default")
    real = Path.unlink

    def refuse(path: Path, missing_ok: bool = False) -> None:
        if path.parent.name == "dek-row-backups":
            raise PermissionError("no")
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)

    result = _erase(home)

    assert isinstance(result, ErasureReceipt)
    assert result.key_copies_may_remain == 1


@pytest.mark.parametrize("removed", [False, True])
def test_a_held_erasure_deletes_no_copy(home: Path, removed: bool) -> None:
    _damage(home, "tenant_id")
    if removed:
        _remove()
    else:
        _repair("--tenant", "default")
    before = _copies(home)
    place_hold("reg", "litigation", actor="test")

    result = _erase(home)

    assert isinstance(result, ErasureHeldReceipt)
    assert _copies(home) == before


@pytest.mark.parametrize("removed", [False, True])
def test_a_deferred_erasure_deletes_no_copy(home: Path, removed: bool) -> None:
    _damage(home, "tenant_id")
    if removed:
        _remove()
    else:
        _repair("--tenant", "default")
    before = _copies(home)

    result = _erase(home, months=6)

    assert isinstance(result, ErasureDeferredReceipt)
    assert _copies(home) == before


def test_a_refused_erasure_deletes_no_copy(home: Path) -> None:
    _damage(home, "tenant_id")
    _repair("--tenant", "default")
    before = _copies(home)

    def refuse(_: ErasureReceipt) -> None:
        raise RuntimeError("still needed")

    with pytest.raises(RuntimeError):
        _erase(home, before_destroy=refuse)

    assert _copies(home) == before


def test_the_queue_says_that_a_copy_was_not_judged(home: Path) -> None:
    from novafabric.pii import erasure_queue as eq

    _damage(home, "subject_id")
    _remove("--owner-unknown")
    queue = eq.open_erasure_queue(home)
    try:
        record = queue.create_request(subject_id="alice")
        done = eq.execute_request(queue, record, home=home, retention_months=0)
    finally:
        queue.close()

    assert done.state == eq.STATE_FAILED
    assert done.error_class == "row_copies_unchecked"


def _noted(_: ErasureReceipt) -> tuple[str, str]:
    return "record-1", "{}"


def _notes(home: Path) -> list[dict[str, object]]:
    store = DEKStore(home / "dek.db")
    try:
        return [json.loads(receipt) for _, receipt, _ in store.unrecorded_erasures()]
    finally:
        store.close()


def _sql(home: Path, statement: str) -> None:
    conn = sqlite3.connect(home / "dek.db")
    with conn:
        conn.execute(statement)
    conn.close()


def _refuse_notes(home: Path) -> None:
    """The write that puts an erasure on record fails, as on a full disk."""
    _sql(
        home,
        "CREATE TRIGGER no_note BEFORE INSERT ON unrecorded_erasures "
        "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END",
    )


def _cut_off_at_the_last_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    real = RowCopies.delete

    def cut_off(copies: RowCopies) -> int:
        if copies.matched:
            raise SystemExit("cut off")
        return real(copies)

    monkeypatch.setattr(RowCopies, "delete", cut_off)


def test_a_removed_row_keeps_its_copy_when_the_erasure_cannot_be_noted(home: Path) -> None:
    key = _key(home, "alice")
    _damage(home, "tenant_id")
    _remove()
    _refuse_notes(home)

    with pytest.raises(sqlite3.DatabaseError):
        _erase(home, before_destroy=_noted)

    assert _holding(home, key)
    _sql(home, "DROP TRIGGER no_note")
    assert isinstance(_erase(home, before_destroy=_noted), ErasureReceipt)
    assert not _copies(home)
    [note] = _notes(home)
    assert "key_copies_may_remain" not in note


def test_the_only_copy_of_a_key_goes_after_the_erasure_is_noted(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(home, "alice")
    _damage(home, "tenant_id")
    _remove()
    _cut_off_at_the_last_copy(monkeypatch)

    with pytest.raises(SystemExit):
        _erase(home, before_destroy=_noted)

    assert _holding(home, key)
    [note] = _notes(home)
    assert note["key_copies_may_remain"] == 1


def test_the_only_copy_of_an_older_key_stays_when_the_erasure_cannot_be_noted(
    home: Path,
) -> None:
    old = _key(home, "alice")
    _damage(home, "tenant_id")
    _remove()
    store = DEKStore(home / "dek.db")
    new = store.get_or_create_dek("alice").dek_hex
    store.close()
    _refuse_notes(home)

    with pytest.raises(sqlite3.DatabaseError):
        _erase(home, before_destroy=_noted)

    assert _key(home, "alice") == new
    assert _holding(home, old)
    _sql(home, "DROP TRIGGER no_note")
    result = _erase(home, before_destroy=_noted)
    assert isinstance(result, ErasureReceipt) and result.key_copies_may_remain is None
    assert not _copies(home)


class _BusyAfterTheCommit:
    """A connection that another program locks before the second ``BEGIN IMMEDIATE``."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn, self._begins = conn, 0

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        if sql == "BEGIN IMMEDIATE":
            self._begins += 1
            if self._begins == 2:
                raise sqlite3.OperationalError("database is locked")
        return self._conn.execute(sql, *args)  # type: ignore[arg-type]

    def __enter__(self) -> object:
        return self._conn.__enter__()

    def __exit__(self, *exc: object) -> object:
        return self._conn.__exit__(*exc)  # type: ignore[arg-type]

    def __getattr__(self, name: str) -> object:
        return getattr(self._conn, name)


@pytest.mark.parametrize("noted", [True, False])
def test_a_store_locked_after_the_commit_claims_no_more_than_was_done(
    home: Path, noted: bool
) -> None:
    key = _key(home, "alice")
    _damage(home, "tenant_id")
    _remove()
    store = DEKStore(home / "dek.db")
    store._conn = _BusyAfterTheCommit(store._conn)  # type: ignore[assignment]
    try:
        if noted:  # on record already, so the receipt says that the copy stayed
            result = store.erase_subject("alice", [], 0, before_destroy=_noted)
            assert isinstance(result, ErasureReceipt) and result.key_copies_may_remain == 1
        else:  # nothing was destroyed and nothing noted: the erasure did not happen
            with pytest.raises(sqlite3.OperationalError):
                store.erase_subject("alice", [], 0)
    finally:
        store.close()

    assert _holding(home, key)


SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)


def _sweeper(home: Path, store: DEKStore) -> SweepExecutor:
    return SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
        dek_store=store, receipt_dir=home / "receipts", retention_months=0,
        hold_check=lambda _: None,
    )


def _plan(subject: str) -> object:
    item = SweepItem(
        item_id="run-1",
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
        pii_subject_id=subject,
    )
    return plan_sweep([item], [SHRED], HoldContext())


def test_a_sweep_does_not_record_no_key_over_a_copy_of_unknown_owner(home: Path) -> None:
    _damage(home, "subject_id")
    _remove("--owner-unknown")
    store = DEKStore(home / "dek.db")
    try:
        [record] = _sweeper(home, store).execute(_plan("alice"), dry_run=False)
    finally:
        store.close()

    assert (record.outcome.value, record.reason) == ("skipped", "row_copies_unchecked")


def test_a_sweep_that_records_a_cut_off_erasure_names_the_copy_that_stayed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damage(home, "tenant_id")
    _remove()
    (home / "receipts").mkdir()
    store = DEKStore(home / "dek.db")
    try:
        with monkeypatch.context() as patch:
            _cut_off_at_the_last_copy(patch)
            with pytest.raises(SystemExit):
                _sweeper(home, store).execute(_plan("alice"), dry_run=False)
        later = _sweeper(home, store)
        later.execute([], dry_run=False)
    finally:
        store.close()

    assert [r.item_id for r in later.recorded_late] == ["run-1"]
    assert later.key_copies_left == ["run-1"]


def test_a_restore_replay_deletes_only_copies_of_the_key_it_destroys(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    (home / "capsules").mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    first = _key(home, "alice")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    done = CliRunner().invoke(app, ["pii", "erase", "alice", "--retention-months", "0"])
    assert done.exit_code == 0, done.output
    store = DEKStore(home / "dek.db")
    second = store.get_or_create_dek("alice").dek_hex  # captured again
    store.close()
    _damage(home, "tenant_id")
    _remove()
    assert _holding(home, second)

    result = restore_backup(archive, home=home, force=True)

    [step] = [s for s in result.steps if s.name == "key-replay-record"]
    assert step.ok, step.detail
    store = DEKStore(home / "dek.db")
    assert store.get_dek("alice") is None  # the erased key is destroyed again
    store.close()
    assert first != second and _holding(home, second), "a key that was never erased is gone"
    assert "hold another key" in step.detail
    [entry] = [
        json.loads(line)
        for line in (tmp_path / "audit.jsonl").read_text().splitlines()
        if '"restore.key_replay"' in line
    ]
    assert entry["details"]["other_key_copies_kept"] == 1
