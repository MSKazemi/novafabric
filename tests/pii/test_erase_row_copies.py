"""An erasure reaches the copies that ``nova pii dek-rows`` made of the subject's key row.

The copies under ``<home>/dek-row-backups/`` hold the key. A receipt that says the key was
destroyed must not leave one, and must say so when it cannot tell.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.audit import AuditEventType, AuditLog
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import (
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    dek_fingerprint,
)
from novafabric.retention.holds import place_hold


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
