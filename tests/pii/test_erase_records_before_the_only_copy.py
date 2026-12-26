"""Every erase path puts the erasure on record before the only copy of a key goes.

The record is a note in ``dek.db``, committed with the deletion of the key. It stays until the
audit log has the entry. Each test breaks one step of an erasure and looks at what is left:
either the key is still there, or a record says that it was destroyed. The record names every
destroyed key.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek import store as store_module
from novafabric.pii.dek.row_copies import RowCopies
from novafabric.pii.dek.store import ErasureReceipt, dek_fingerprint
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.actions import SweepExecutor

SURFACES = ("cli", "rest", "queue")
TOKEN = "test-token-1234567890abcdef"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", "record-first-pepper")
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ROLE_ASSIGN, actor="test", resource_id="someone"
    )
    store = DEKStore(home / "dek.db")
    for subject in ("alice", "bob"):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _key(home: Path, subject: str = "alice") -> str | None:
    store = DEKStore(home / "dek.db")
    try:
        found = store.get_dek(subject)
        return None if found is None else found.dek_hex
    finally:
        store.close()


def _new_key(home: Path, subject: str = "alice") -> str:
    store = DEKStore(home / "dek.db")
    try:
        return store.get_or_create_dek(subject).dek_hex
    finally:
        store.close()


def _sql(home: Path, statement: str, *args: object) -> None:
    conn = sqlite3.connect(home / "dek.db")
    with conn:
        conn.execute(statement, args)
    conn.close()


def _remove_row(home: Path) -> str:
    """Damage alice's row and remove it: its key stays in a copy only."""
    key = _key(home)
    assert key is not None
    _sql(home, "UPDATE data_subject_deks SET tenant_id = X'ff' WHERE subject_id = 'alice'")
    listed = CliRunner().invoke(app, ["pii", "dek-rows", "list", "--json"])
    [row] = json.loads(listed.stdout)["rows"]
    done = CliRunner().invoke(
        app,
        ["pii", "dek-rows", "remove", str(row["row_id"]), "--retention-months", "0",
         "--no-erasure-record", "--confirm"],
    )
    assert done.exit_code == 0, done.output
    return key


def _holding(home: Path, key: str) -> list[Path]:
    copies = sorted((home / "dek-row-backups").glob("*"))
    return [p for p in copies if key.encode() in p.read_bytes()]


def _notes(home: Path) -> list[dict[str, object]]:
    store = DEKStore(home / "dek.db")
    try:
        return [json.loads(receipt) for _, receipt, _ in store.unrecorded_erasures()]
    finally:
        store.close()


def _named(receipt: dict[str, object]) -> set[object]:
    others = receipt.get("other_dek_fingerprints") or []
    assert isinstance(others, list)
    return {receipt.get("dek_fingerprint"), *others} - {None}


def _logged(home: Path) -> list[dict[str, object]]:
    lines = (home.parent / "audit.jsonl").read_text().splitlines()
    entries = [json.loads(line) for line in lines]
    return [e["details"] for e in entries if e["event_type"] == "erasure.request"]


def _erase(surface: str, home: Path, subject: str = "alice") -> bool:
    """Erase *subject* through *surface*; whether it says that the erasure happened."""
    if surface == "cli":
        done = CliRunner().invoke(app, ["pii", "erase", subject, "--retention-months", "0"])
        return "DEK destroyed" in done.output
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    served = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=home.parent / "serve.db",
        static_dir=None,
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
    with TestClient(served) as client:
        if surface == "rest":
            answer = client.post(
                "/api/compliance/pii/erase",
                json={"subject_id": subject, "retention_months": 0}, headers=headers,
            )
            return answer.status_code == 200 and answer.json().get("erased") is True
        answer = client.post(
            "/api/compliance/erasure/request",
            json={"subject_id": subject, "confirmed": True}, headers=headers,
        )
        return answer.status_code == 200 and answer.json()["request"]["state"] == "COMPLETED"


def _refuse_the_record(patch: pytest.MonkeyPatch) -> None:
    """The audit log takes no erasure entry, as on a full disk or a lost mount."""
    real = AuditLog.append

    def append(self: AuditLog, *args: object, **kwargs: object) -> object:
        if kwargs.get("event_type") == AuditEventType.ERASURE_REQUEST:
            raise OSError("No space left on device")
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    patch.setattr(AuditLog, "append", append)


def _cut_off_at_the_last_copy(patch: pytest.MonkeyPatch) -> None:
    real = RowCopies.delete

    def cut_off(copies: RowCopies) -> int:
        if copies.matched:
            raise RuntimeError("cut off")
        return real(copies)

    patch.setattr(RowCopies, "delete", cut_off)


@pytest.mark.parametrize("surface", SURFACES)
def test_no_copy_goes_when_the_erasure_cannot_be_noted(home: Path, surface: str) -> None:
    key = _remove_row(home)
    _sql(
        home,
        "CREATE TRIGGER no_note BEFORE INSERT ON unrecorded_erasures "
        "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END",
    )

    assert not _erase(surface, home)

    assert _holding(home, key)


@pytest.mark.parametrize("surface", SURFACES)
def test_cut_off_before_the_last_copy_leaves_a_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    key = _remove_row(home)
    with monkeypatch.context() as patch:
        _cut_off_at_the_last_copy(patch)
        assert not _erase(surface, home)

    assert _holding(home, key)
    [note] = _notes(home)
    assert _named(note) == {dek_fingerprint(key)}


@pytest.mark.parametrize("surface", SURFACES)
def test_an_erasure_the_log_does_not_take_stays_on_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    key = _remove_row(home)
    with monkeypatch.context() as patch:
        _refuse_the_record(patch)
        assert _erase(surface, home)

    assert not _holding(home, key)
    [note] = _notes(home)
    assert _named(note) == {dek_fingerprint(key)}

    # The next erasure puts it on record, whoever it is of.
    assert _erase(surface, home, "bob")

    assert _notes(home) == []
    of_alice = [d for d in _logged(home) if d.get("dek_fingerprint") == dek_fingerprint(key)]
    assert len(of_alice) == 1
    assert of_alice[0]["state"] == "COMPLETED"


@pytest.mark.parametrize("surface", SURFACES)
def test_a_recorded_erasure_leaves_no_note(home: Path, surface: str) -> None:
    assert _erase(surface, home)

    assert _notes(home) == []
    assert len(_logged(home)) == 1


def test_a_note_that_stays_after_the_entry_adds_no_second_entry(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(self: DEKStore, record_id: str) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(DEKStore, "forget_erasure", busy)
        assert _erase("cli", home)
    assert len(_notes(home)) == 1

    assert not _erase("cli", home)  # no key is left

    assert _notes(home) == []
    assert len(_logged(home)) == 1


def _entries_of(home: Path, key: str) -> list[dict[str, object]]:
    return [d for d in _logged(home) if d.get("dek_fingerprint") == dek_fingerprint(key)]


def _keep_the_copies(patch: pytest.MonkeyPatch) -> None:
    """The copies of key rows cannot be unlinked, as with a directory that is not writable."""
    real = Path.unlink

    def refuse(path: Path, missing_ok: bool = False) -> None:
        if path.parent.name == "dek-row-backups":
            raise PermissionError("not permitted")
        real(path, missing_ok=missing_ok)

    patch.setattr(Path, "unlink", refuse)


@pytest.mark.parametrize("surface", SURFACES)
def test_an_earlier_entry_does_not_stand_for_a_later_destruction(
    home: Path, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    key = _remove_row(home)
    with monkeypatch.context() as patch:
        _keep_the_copies(patch)
        assert _erase(surface, home)  # on record, but the copy stayed
    assert _holding(home, key)
    with monkeypatch.context() as patch:
        _refuse_the_record(patch)
        assert _erase(surface, home)  # now it goes, and the log takes nothing
    assert not _holding(home, key)
    assert len(_notes(home)) == 1

    assert _erase("cli", home, "bob")

    assert _notes(home) == []
    assert len(_entries_of(home, key)) == 2


def test_a_queue_entry_that_was_written_is_not_written_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(home)
    assert key is not None

    def busy(self: DEKStore, record_id: str) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(DEKStore, "forget_erasure", busy)
        assert _erase("queue", home)
    assert len(_notes(home)) == 1

    assert _erase("cli", home, "bob")

    assert _notes(home) == []
    assert len(_entries_of(home, key)) == 1


def test_an_entry_written_later_says_that_the_key_text_may_remain(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program begins to read the store after it was cleared, and goes on."""
    key = _key(home)
    assert key is not None
    readers: list[sqlite3.Connection] = []
    clear = store_module.drop_old_key_copies

    def clear_then_read(conn: sqlite3.Connection) -> None:
        clear(conn)
        conn.execute("PRAGMA busy_timeout=50")  # 30 s otherwise
        reader = sqlite3.connect(home / "dek.db", check_same_thread=False)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM data_subject_deks").fetchone()
        readers.append(reader)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(store_module, "drop_old_key_copies", clear_then_read)
            _refuse_the_record(patch)
            assert _erase("cli", home)
        [note] = _notes(home)
        assert note.get("key_text_may_remain") is True
    finally:
        for reader in readers:
            reader.close()

    assert _erase("cli", home, "bob")

    [entry] = _entries_of(home, key)
    assert entry.get("key_text_may_remain") is True


def test_a_sweep_puts_the_erasure_on_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(home)
    assert key is not None
    with monkeypatch.context() as patch:
        _refuse_the_record(patch)
        assert _erase("cli", home)
    store = DEKStore(home / "dek.db")
    sweeper = SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
        dek_store=store, receipt_dir=home / "receipts", retention_months=0,
    )
    try:
        sweeper.execute([], dry_run=False)
    finally:
        store.close()

    assert sweeper.recorded_erasures == 1
    assert sweeper.unusable_notes == []
    assert _notes(home) == []
    [entry] = _logged(home)
    assert entry["dek_fingerprint"] == dek_fingerprint(key)
    assert entry["via"] == "nova pii erase"


def _run_request(home: Path) -> str:
    queue = eq.open_erasure_queue(home)
    try:
        request = queue.create_request(subject_id="alice")
        return eq.execute_request(queue, request, home=home, retention_months=0).state
    finally:
        queue.close()


def test_a_request_keeps_the_note_until_its_row_holds_the_receipt(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(home)
    assert key is not None

    def full(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(eq.ErasureQueue, "finalize", full)
        with pytest.raises(sqlite3.OperationalError):
            _run_request(home)

    assert _key(home) is None
    [note] = _notes(home)
    assert _named(note) == {dek_fingerprint(key)}


def test_a_request_with_no_log_entry_to_follow_is_on_record_in_its_row(home: Path) -> None:
    assert _run_request(home) == eq.STATE_COMPLETED

    assert _notes(home) == []


def _backup(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    (home / "capsules").mkdir(exist_ok=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return create_backup(tmp_path / "set.tar.gz", home=home).archive_path


@pytest.mark.parametrize("logged", [True, False])
def test_a_restore_destroys_every_key_the_erasure_destroyed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logged: bool
) -> None:
    archive = _backup(home, tmp_path, monkeypatch)  # holds the first key
    first = _remove_row(home)
    second = _new_key(home)
    _remove_row(home)
    with monkeypatch.context() as patch:
        if not logged:  # the note in dek.db is then the only record
            _refuse_the_record(patch)
        assert _erase("cli", home)
    assert not _holding(home, first) and not _holding(home, second)

    result = restore_backup(archive, home=home, force=True)

    [step] = [s for s in result.steps if s.name == "crypto-shred-replay"]
    assert step.ok, step.detail
    assert _key(home) is None, "a destroyed key is back"
    assert _key(home, "bob") is not None


@pytest.mark.parametrize("surface", SURFACES)
def test_the_evidence_names_every_destroyed_key(home: Path, surface: str) -> None:
    first = _remove_row(home)
    second = _new_key(home)
    _remove_row(home)

    assert _erase(surface, home)

    both = {dek_fingerprint(first), dek_fingerprint(second)}
    [entry] = _logged(home)
    assert _named(entry) == both


def test_the_note_and_the_receipt_name_an_older_key_beside_the_row(home: Path) -> None:
    old = _remove_row(home)
    new = _new_key(home)
    store = DEKStore(home / "dek.db")
    try:
        receipt = store.erase_subject("alice", [], 0, before_destroy=lambda _: ("r1", "{}"))
    finally:
        store.close()

    assert isinstance(receipt, ErasureReceipt)
    assert receipt.dek_fingerprint == dek_fingerprint(new)
    assert receipt.other_dek_fingerprints == [dek_fingerprint(old)]
    [note] = _notes(home)
    assert _named(note) == {dek_fingerprint(old), dek_fingerprint(new)}


def test_one_key_adds_no_field_to_the_receipt(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    try:
        receipt = store.erase_subject("alice", [], 0)
    finally:
        store.close()

    assert isinstance(receipt, ErasureReceipt)
    assert "other_dek_fingerprints" not in receipt.model_dump_json()


@pytest.mark.parametrize("removed", [False, True])
def test_a_key_that_another_subject_still_has_is_not_named(home: Path, removed: bool) -> None:
    bobs = _key(home, "bob")
    assert bobs is not None
    if removed:  # then the copy is all that is under alice's name
        _sql(home, "DELETE FROM data_subject_deks WHERE subject_id = 'alice'")
    folder = home / "dek-row-backups"
    folder.mkdir(mode=0o700)
    conn = sqlite3.connect(folder / "by-hand.db")
    with conn:
        conn.execute(
            "CREATE TABLE data_subject_deks "
            "(subject_id TEXT, tenant_id TEXT, dek_hex TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO data_subject_deks VALUES "
            "('alice', 'default', ?, '2026-01-01T00:00:00+00:00')",
            (bobs,),
        )
    conn.close()
    os.chmod(folder / "by-hand.db", 0o600)

    assert _erase("cli", home)

    [entry] = _logged(home)
    assert dek_fingerprint(bobs) not in _named(entry)


def test_dek_rows_knows_that_an_older_key_was_erased(home: Path) -> None:
    old = _remove_row(home)
    _new_key(home)
    assert _erase("cli", home)
    _sql(
        home,
        "INSERT INTO data_subject_deks VALUES "
        "('alice', X'ff', ?, '2999-01-01T00:00:00+00:00')",  # as if it came back
        old,
    )

    listed = CliRunner().invoke(app, ["pii", "dek-rows", "list", "--json"])

    [row] = json.loads(listed.stdout)["rows"]
    assert row["erasure_on_record"] == "yes"
