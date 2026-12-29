"""``nova pii dek-rows``: list, repair and remove a row of the key store that cannot be read.

A row is the only copy of a subject's key, so nothing is changed without ``--confirm``, the row
is copied aside first, and a hold, a lock, a retention window or a missing proof of whose it is
keeps it.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from retention.test_hold_during_delete import _Placement
from typer.testing import CliRunner, Result

from novafabric.audit import AuditEventType, AuditLog
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore, dek_rows
from novafabric.pii.dek.store import (
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    dek_fingerprint,
)
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import WAITED_FOR_DELETE, place_hold
from novafabric.storage._local_worm import LocalWormAdapter

PEPPER = "dek-row-pepper"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)  # no legacy registry of a working directory
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVA_AI_ACT_RETENTION_MONTHS", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", PEPPER)
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ROLE_ASSIGN, actor="test", resource_id="someone"
    )
    store = DEKStore(home / "dek.db")
    for subject in ("subj-bad", "subj-good"):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _sql(db: Path, statement: str, *params: object) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(db)
    conn.text_factory = bytes
    try:
        with conn:
            return conn.execute(statement, params).fetchall()
    finally:
        conn.close()


def _damage(home: Path, column: str, subject: str = "subj-bad") -> str:
    """Append one byte that is not UTF-8 to *column*; returns the key of that row."""
    db = home / "dek.db"
    [(key,)] = _sql(db, "SELECT dek_hex FROM data_subject_deks WHERE subject_id = ?", subject)
    _sql(
        db,
        f"UPDATE data_subject_deks SET {column} = CAST(CAST({column} AS BLOB) || x'ff' AS TEXT) "
        "WHERE subject_id = ?",
        subject,
    )
    return str(key.decode())


def _table(home: Path) -> list[tuple[Any, ...]]:
    return _sql(
        home / "dek.db",
        "SELECT CAST(subject_id AS BLOB), CAST(tenant_id AS BLOB), CAST(dek_hex AS BLOB), "
        "CAST(created_at AS BLOB) FROM data_subject_deks ORDER BY rowid",
    )


def _run(*args: str) -> Result:
    return CliRunner().invoke(app, ["pii", "dek-rows", *args])


def _listed(*args: str) -> list[dict[str, Any]]:
    done = _run("list", "--json", *args)
    assert done.exit_code == 0, done.output
    rows = json.loads(done.stdout)["rows"]
    assert isinstance(rows, list)
    return rows


def _row_id() -> str:
    [row] = _listed()
    return str(row["row_id"])


def _remove(*args: str) -> Result:
    return _run("remove", _row_id(), "--retention-months", "0", *args)


def _backups(home: Path) -> list[Path]:
    return sorted((home / "dek-row-backups").glob("*.db"))


def _audit(home: Path) -> list[dict[str, Any]]:
    log = home.parent / "audit.jsonl"
    if not log.exists():
        return []
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in entries if e["event_type"].startswith("dek_row.")]


def _unchanged(home: Path, before: list[tuple[Any, ...]]) -> None:
    assert _table(home) == before
    assert not _backups(home)
    assert not _audit(home)


# -- list ------------------------------------------------------------------


@pytest.mark.parametrize("column", ["subject_id", "tenant_id", "dek_hex", "created_at"])
def test_list_names_the_damaged_column_and_no_key(home: Path, column: str) -> None:
    key = _damage(home, column)
    before = _table(home)

    [row] = _listed()

    assert row["damaged"] == [column]
    assert row["owner_shown"] is (column != "subject_id")
    for args in ([], ["--json"], ["--show-subjects"], ["--json", "--show-subjects"]):
        done = _run("list", *args)
        assert done.exit_code == 0
        assert key not in done.output
    _unchanged(home, before)


def test_list_prints_a_subject_only_when_asked(home: Path) -> None:
    _damage(home, "dek_hex")

    assert "subj-bad" not in _run("list").output
    assert "subj-bad" not in _run("list", "--json").output
    assert "subj-bad" in _run("list", "--show-subjects").output
    assert _listed("--show-subjects")[0]["subject"] == "subj-bad"


def test_list_withholds_a_name_that_holds_a_key(home: Path) -> None:
    key = _damage(home, "dek_hex")
    _sql(home / "dek.db",
         "UPDATE data_subject_deks SET subject_id = ? WHERE subject_id = 'subj-bad'", f"x{key}")

    done = _run("list", "--json", "--show-subjects")

    assert done.exit_code == 0 and key not in done.output
    assert "withheld" in json.loads(done.stdout)["rows"][0]["subject"]


def test_list_of_a_whole_store_is_empty(home: Path) -> None:
    assert _listed() == []


def test_list_makes_no_key_store(home: Path) -> None:
    (home / "dek.db").unlink()

    assert _listed() == []
    assert not (home / "dek.db").exists()


# -- remove ----------------------------------------------------------------


def test_without_confirm_nothing_is_removed(home: Path) -> None:
    _damage(home, "dek_hex")
    before = _table(home)

    done = _remove("--no-erasure-record")

    assert done.exit_code == 0, done.output
    assert "Nothing was changed" in done.output and "--confirm" in done.output
    _unchanged(home, before)


def test_a_live_subject_keeps_its_row_unless_the_operator_says_so(home: Path) -> None:
    key = _damage(home, "dek_hex")
    before = _table(home)

    refused = _remove("--confirm")

    assert refused.exit_code == 1
    assert "--no-erasure-record" in refused.output
    _unchanged(home, before)

    done = _remove("--confirm", "--no-erasure-record")

    assert done.exit_code == 0, done.output
    assert _table(home) == [r for r in before if r[0] != b"subj-bad"]
    [backup] = _backups(home)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
    [kept] = _sql(backup, "SELECT CAST(dek_hex AS BLOB) FROM data_subject_deks")
    assert kept == (key.encode() + b"\xff",)
    assert str(backup) in done.output and "holds the key" in done.output
    [entry] = _audit(home)
    assert entry["event_type"] == "dek_row.remove"
    assert entry["details"]["state"] == "COMPLETED"
    assert entry["details"]["erasure_on_record"] == "no"
    assert entry["details"]["no_erasure_record"] is True
    assert entry["details"]["backup"] == backup.name
    logged = json.dumps(entry)
    assert key not in logged and "subj-bad" not in logged
    assert key not in done.output


def test_no_text_of_a_removed_key_stays_in_the_key_store(home: Path) -> None:
    key = _damage(home, "subject_id")

    assert _remove("--confirm", "--owner-unknown", "--no-erasure-record").exit_code == 0

    assert not [p for p in home.glob("dek.db*") if key.encode() in p.read_bytes()]


def test_the_row_of_an_erased_subject_is_removed(home: Path) -> None:
    """A backup brought back the key of a subject that was erased, with a damaged column."""
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(? AS TEXT), CAST(? AS TEXT), "
         "CAST(? AS TEXT), CAST(? AS TEXT))", *saved)
    _damage(home, "tenant_id")
    assert _listed()[0]["erasure_on_record"] == "yes"

    done = _remove("--confirm")

    assert done.exit_code == 0, done.output
    assert [row[0] for row in _table(home)] == [b"subj-good"]
    assert _audit(home)[0]["details"]["erasure_on_record"] == "yes"


def test_a_key_made_after_the_erasure_is_not_taken_for_the_erased_one(home: Path) -> None:
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj-bad")  # captured again
    store.close()
    _damage(home, "dek_hex")

    assert _listed()[0]["erasure_on_record"] == "no"
    assert _remove("--confirm").exit_code == 1


@pytest.mark.parametrize(
    "given, missing",
    [("--owner-unknown", "--no-erasure-record"), ("--no-erasure-record", "--owner-unknown")],
)
def test_a_row_that_shows_no_owner_needs_both_statements(
    home: Path, given: str, missing: str
) -> None:
    _damage(home, "subject_id")
    before = _table(home)

    refused = _remove("--confirm", given)

    assert refused.exit_code == 1
    assert missing in refused.output
    _unchanged(home, before)

    done = _remove("--confirm", given, missing)

    assert done.exit_code == 0, done.output
    assert [row[0] for row in _table(home)] == [b"subj-good"]
    assert _audit(home)[0]["details"]["owner"] == "unknown"


def test_a_nameless_row_with_an_erased_key_needs_neither(home: Path) -> None:
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(x'ff' AS TEXT), CAST(? AS TEXT), "
         "CAST(? AS TEXT), CAST(? AS TEXT))", *saved[1:])

    done = _remove("--confirm")

    assert done.exit_code == 0, done.output
    assert [row[0] for row in _table(home)] == [b"subj-good"]


@pytest.mark.parametrize("column", ["subject_id", "dek_hex"])
def test_a_legal_hold_keeps_the_row(home: Path, column: str) -> None:
    _damage(home, column)
    before = _table(home)
    place_hold("reg", "litigation", actor="test")

    done = _remove("--confirm", "--owner-unknown", "--no-erasure-record")

    assert done.exit_code == 3, done.output
    assert "legal hold" in done.output
    _unchanged(home, before)


def _registry(home: Path) -> Path:
    registry = home / "registries" / "reg"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _capsule(home: Path, run: str, subject: str, store: Path | None = None) -> None:
    capsule = (store or home / "capsules") / run
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run}\ncreated_at: '2026-01-01T00:00:00+00:00'\n"
        f"metadata: {{pii_subject_id: {subject}}}\n"
    )


def _binding_hold(registry: Path) -> None:
    (registry / "retention-policy.yaml").write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ndeletion_mode: defensible\n"
        "include_capture_capsules: true\n"
        "bindings:\n  - {id: keep, match: {age: PT0S}, window: PT0S, action: purge, "
        "legal_hold: true}\n"
    )


@pytest.mark.parametrize("column", ["subject_id", "dek_hex"])
def test_the_legal_hold_of_a_binding_keeps_the_row(home: Path, column: str) -> None:
    _capsule(home, "run-1", "subj-bad")
    _binding_hold(_registry(home))
    _damage(home, column)
    before = _table(home)

    done = _remove("--confirm", "--owner-unknown", "--no-erasure-record")

    assert done.exit_code == 3, done.output
    assert "binding:reg/keep" in done.output  # the binding, not a policy that cannot be read
    _unchanged(home, before)


@pytest.mark.parametrize(
    "locked, column, code",
    [
        ("subj-bad", "dek_hex", 3),  # the capsule of the row's subject
        ("subj-good", "dek_hex", 0),  # another subject's capsule
        ("subj-good", "subject_id", 3),  # nobody can tell whose key the row holds
    ],
)
def test_a_worm_lock_keeps_the_key_its_capsule_needs(
    home: Path, locked: str, column: str, code: int
) -> None:
    _capsule(home, "run-1", locked)
    LocalWormAdapter(_registry(home) / "worm.db").put("run-1", b"x", retention_days=30)
    _damage(home, column)

    done = _remove("--confirm", "--owner-unknown", "--no-erasure-record")

    assert done.exit_code == code, done.output
    assert len(_table(home)) == (1 if code == 0 else 2)


def test_a_worm_lock_on_a_capsule_that_is_not_there_keeps_the_row(home: Path) -> None:
    LocalWormAdapter(_registry(home) / "worm.db").put("elsewhere", b"x", retention_days=30)
    _damage(home, "dek_hex")
    before = _table(home)

    done = _remove("--confirm", "--no-erasure-record")

    assert done.exit_code == 3, done.output
    _unchanged(home, before)


@pytest.mark.parametrize("column", ["dek_hex", "created_at"])
def test_the_retention_window_keeps_the_row(home: Path, column: str) -> None:
    _damage(home, column)
    before = _table(home)

    done = _run("remove", _row_id(), "--confirm", "--no-erasure-record")

    assert done.exit_code == 1, done.output
    assert "--retention-months 0" in done.output
    _unchanged(home, before)


def test_nothing_is_removed_when_the_audit_log_takes_no_entry(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damage(home, "subject_id")
    before = _table(home)
    row_id = _row_id()
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home))  # a directory

    done = _run("remove", row_id, "--confirm", "--owner-unknown", "--no-erasure-record",
                "--retention-months", "0")

    assert done.exit_code == 1, done.output
    assert "audit" in done.output
    assert _table(home) == before
    assert not _backups(home)  # nothing was removed, so no second copy of the key is left


def test_a_store_that_is_being_read_keeps_the_row(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damage(home, "subject_id")
    before = _table(home)
    row_id = _row_id()
    monkeypatch.setattr(dek_rows, "BUSY_TIMEOUT_S", 0.1)
    server = DEKStore(home / "dek.db")
    server._conn.execute("BEGIN")
    server._conn.execute("SELECT count(*) FROM data_subject_deks").fetchall()

    done = _run("remove", row_id, "--confirm", "--owner-unknown", "--no-erasure-record",
                "--retention-months", "0")

    server.close()
    assert done.exit_code == 1, done.output
    assert _table(home) == before
    assert not _backups(home)


def test_a_row_that_is_not_listed_is_not_touched(home: Path) -> None:
    _damage(home, "dek_hex")
    before = _table(home)

    done = _run("remove", "0" * 16, "--confirm", "--no-erasure-record")

    assert done.exit_code == 1
    assert "nova pii dek-rows list" in done.output
    _unchanged(home, before)


def test_two_rows_that_cannot_be_told_apart_are_left(home: Path) -> None:
    _damage(home, "subject_id")
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks SELECT CAST(x'ff' AS TEXT), tenant_id, dek_hex, "
         "created_at FROM data_subject_deks WHERE subject_id != 'subj-good'")
    before = _table(home)
    first, second = _listed()
    assert first["row_id"] == second["row_id"]

    done = _run("remove", first["row_id"], "--confirm", "--owner-unknown",
                "--no-erasure-record", "--retention-months", "0")

    assert done.exit_code == 1
    _unchanged(home, before)


# -- repair ----------------------------------------------------------------


def _key(home: Path, subject: str) -> str:
    store = DEKStore(home / "dek.db")
    try:
        dek = store.get_dek(subject)
        assert dek is not None
        return dek.dek_hex
    finally:
        store.close()


def test_repair_gives_a_damaged_row_its_name_back(home: Path) -> None:
    key = _damage(home, "subject_id")
    before = _table(home)
    row_id = _row_id()

    dry = _run("repair", row_id, "--subject", "subj-bad")

    assert dry.exit_code == 0, dry.output
    assert "Nothing was changed" in dry.output
    _unchanged(home, before)

    done = _run("repair", row_id, "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 0, done.output
    assert _key(home, "subj-bad") == key
    assert _listed() == []
    [backup] = _backups(home)
    assert _sql(backup, "SELECT CAST(subject_id AS BLOB) FROM data_subject_deks") == [
        (b"subj-bad\xff",)
    ]
    [entry] = _audit(home)
    assert entry["event_type"] == "dek_row.repair"
    assert entry["details"]["repaired"] == ["subject_id"]
    assert key not in json.dumps(entry) and "subj-bad" not in json.dumps(entry)
    assert key not in done.output


def test_repair_takes_a_damaged_key_from_another_copy_of_the_store(
    home: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other.db"
    source = sqlite3.connect(home / "dek.db")
    copy = sqlite3.connect(other)
    source.backup(copy)
    source.close()
    copy.close()
    key = _damage(home, "dek_hex")

    done = _run("repair", _row_id(), "--from-db", str(other), "--confirm")

    assert done.exit_code == 0, done.output
    assert _key(home, "subj-bad") == key
    assert key not in done.output


def test_repair_leaves_a_readable_column_alone(home: Path) -> None:
    _damage(home, "dek_hex")
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "someone-else", "--confirm")

    assert done.exit_code == 1
    _unchanged(home, before)


def test_repair_that_would_leave_the_row_unreadable_is_refused(home: Path) -> None:
    _damage(home, "subject_id")
    _sql(home / "dek.db",
         "UPDATE data_subject_deks SET dek_hex = 'short' WHERE subject_id != 'subj-good'")
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 1
    assert "dek_hex" in done.output
    _unchanged(home, before)


def test_repair_does_not_give_a_subject_a_second_key(home: Path) -> None:
    _damage(home, "subject_id")
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj-bad")  # captured again
    store.close()
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 1
    assert "another key" in done.output
    _unchanged(home, before)


def test_repair_does_not_bring_an_erased_key_back(home: Path) -> None:
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(x'ff' AS TEXT), CAST(? AS TEXT), "
         "CAST(? AS TEXT), CAST(? AS TEXT))", *saved[1:])
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--erasure-unchecked", "--confirm")

    assert done.exit_code == 1, done.output
    assert "erased" in done.output
    _unchanged(home, before)


@pytest.mark.parametrize("receipt_kept", [True, False])
def test_repair_does_not_bring_back_a_key_that_retention_shredded(
    home: Path, receipt_kept: bool
) -> None:
    """A crypto-shred is no ``erasure.request``: its receipt names the key."""
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    _capsule(home, "run-1", "subj-bad")
    (_registry(home) / "retention-policy.yaml").write_text(
        "version: 1\nregistry: reg\nretention_days: 0\ndeletion_mode: defensible\n"
        "include_capture_capsules: true\n"
        "bindings:\n  - {id: all, match: {age: PT0S}, window: PT0S, action: crypto-shred}\n"
    )
    shred = CliRunner().invoke(
        app, ["retention", "apply", "-r", "reg", "--yes", "--retention-months", "0"]
    )
    assert shred.exit_code == 0, shred.output
    if not receipt_kept:
        for receipt in (home / "evidence" / "erasure").glob("*.receipt.json"):
            receipt.unlink()
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(x'ff' AS TEXT), CAST(? AS TEXT), "
         "CAST(? AS TEXT), CAST(? AS TEXT))", *saved[1:])
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 1, done.output
    assert ("this key was erased" if receipt_kept else "--erasure-unchecked") in done.output
    _unchanged(home, before)


def test_repair_without_the_pepper_needs_the_operator_to_have_checked(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damage(home, "subject_id")
    row_id = _row_id()
    before = _table(home)
    monkeypatch.delenv("NOVA_PII_PEPPER")

    refused = _run("repair", row_id, "--subject", "subj-bad", "--confirm")

    assert refused.exit_code == 1
    assert "--erasure-unchecked" in refused.output
    _unchanged(home, before)
    done = _run("repair", row_id, "--subject", "subj-bad", "--erasure-unchecked", "--confirm")
    assert done.exit_code == 0, done.output


def test_repair_takes_no_word_of_a_damaged_audit_log(home: Path) -> None:
    """The damaged line may be the erasure of this subject."""
    _damage(home, "subject_id")
    (home.parent / "audit.jsonl").write_text("not an entry\n")
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 1, done.output
    assert "--erasure-unchecked" in done.output
    assert _table(home) == before


def test_repair_needs_something_to_repair_with(home: Path) -> None:
    _damage(home, "subject_id")
    before = _table(home)

    done = _run("repair", _row_id(), "--confirm")

    assert done.exit_code == 1
    _unchanged(home, before)


# -- every store is looked at ------------------------------------------------

_FLAGS = ("--confirm", "--owner-unknown", "--no-erasure-record")


@pytest.mark.parametrize("subject, code", [("subj-bad", 3), ("subj-good", 0)])
@pytest.mark.parametrize("tree", ["home-runs", "home-capsules", "project-runs"])
def test_a_binding_hold_covers_every_capsule_store(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tree: str,
    subject: str,
    code: int,
) -> None:
    configured = home / "capsules"
    if tree == "home-capsules":  # capture writes elsewhere now; the old store is still there
        configured = tmp_path / "elsewhere" / "capsules"
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(configured))
    configured.mkdir(parents=True)  # a store that is not there holds every key
    store = {
        "home-runs": home / "runs",
        "home-capsules": home / "capsules",
        "project-runs": tmp_path / ".novafabric" / "runs",
    }[tree]
    _capsule(home, "r1", subject, store=store)
    _binding_hold(_registry(home))
    _damage(home, "dek_hex")

    done = _remove(*_FLAGS)

    assert done.exit_code == code, done.output
    assert ("binding:reg/keep" in done.output) is (code == 3)
    assert len(_table(home)) == (1 if code == 0 else 2)


@pytest.mark.parametrize("protection", ["hold", "worm"])
def test_capsule_dir_does_not_hide_the_configured_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protection: str
) -> None:
    configured = tmp_path / "data" / "capsules"
    _capsule(home, "run-1", "subj-bad", store=configured)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(configured))
    beside = tmp_path / "data" / "registries"  # where that store's holds and locks are
    beside.mkdir()
    if protection == "hold":
        place_hold("reg", "litigation", actor="test")
        shutil.move(str(home / "registries" / "reg"), str(beside / "reg"))
    else:
        (beside / "reg").mkdir()
        LocalWormAdapter(beside / "reg" / "worm.db").put("run-1", b"x", retention_days=30)
    empty = tmp_path / "other" / "empty"
    empty.mkdir(parents=True)
    _damage(home, "dek_hex")
    before = _table(home)

    done = _remove(*_FLAGS, "--capsule-dir", str(empty))

    assert done.exit_code == 3, done.output
    _unchanged(home, before)


# -- what counts as a record ---------------------------------------------------


@pytest.mark.parametrize("log", ["missing", "empty"])
def test_repair_takes_no_word_of_an_audit_log_that_is_not_there(home: Path, log: str) -> None:
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    for receipt in (home / "evidence" / "erasure").glob("*.receipt.json"):
        receipt.unlink()
    if log == "missing":
        (home.parent / "audit.jsonl").unlink()
    else:
        (home.parent / "audit.jsonl").write_text("")
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(x'ff' AS TEXT), CAST(? AS TEXT), "
         "CAST(? AS TEXT), CAST(? AS TEXT))", *saved[1:])
    before = _table(home)

    done = _run("repair", _row_id(), "--subject", "subj-bad", "--confirm")

    assert done.exit_code == 1, done.output
    assert "--erasure-unchecked" in done.output
    _unchanged(home, before)


def _receipts(home: Path) -> Path:
    folder = home / "evidence" / "erasure"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.mark.parametrize(
    "broken", ["truncated", "dangling link", "directory", "folder is a file"]
)
def test_a_receipt_that_cannot_be_read_leaves_the_erasure_untold(home: Path, broken: str) -> None:
    _damage(home, "tenant_id")
    assert _listed()[0]["erasure_on_record"] == "no"
    if broken == "folder is a file":
        (home / "evidence").mkdir()
        (home / "evidence" / "erasure").write_text("")
    else:
        path = _receipts(home) / "item.receipt.json"
        if broken == "truncated":
            path.write_text('{"subject_id": "subj-bad", "erased_at": "2026-0')
        elif broken == "directory":
            path.mkdir()
        else:
            path.symlink_to(home / "nowhere")

    assert _listed()[0]["erasure_on_record"] == "unknown"


def test_receipts_that_destroyed_no_key_leave_the_record_complete(home: Path) -> None:
    folder = _receipts(home)
    now = datetime.now(timezone.utc)
    deferred = ErasureDeferredReceipt(
        subject_id="subj-bad", requested_at=now, earliest_erasure_at=now,
        reason="window", retention_months=6,
    )
    (folder / "a.deferred.receipt.json").write_text(deferred.model_dump_json())
    held = ErasureHeldReceipt(subject_id="subj-bad", requested_at=now, reason="hold")
    (folder / "b.held.receipt.json").write_text(held.model_dump_json())
    again = {"kind": "already_erased", "prior_request_id": "p", "prior_receipt_sha256": "0"}
    (folder / "c.receipt.json").write_text(json.dumps(again))
    key = _damage(home, "tenant_id")

    assert _listed()[0]["erasure_on_record"] == "no"

    # A repeated request names the key that was destroyed the first time.
    (folder / "c.receipt.json").write_text(
        json.dumps({**again, "dek_fingerprint": dek_fingerprint(key)})
    )
    assert _listed()[0]["erasure_on_record"] == "yes"


def test_an_entry_of_this_command_does_not_make_a_lost_log_whole(
    home: Path, tmp_path: Path
) -> None:
    """The log and the receipts are lost, and the first repair starts a new log."""
    old = tmp_path / "old.db"
    source = sqlite3.connect(home / "dek.db")
    copy = sqlite3.connect(old)
    source.backup(copy)
    source.close()
    copy.close()
    [saved] = _sql(home / "dek.db",
                   "SELECT subject_id, tenant_id, created_at FROM data_subject_deks "
                   "WHERE subject_id = 'subj-bad'")
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    for receipt in (home / "evidence" / "erasure").glob("*.receipt.json"):
        receipt.unlink()
    (home.parent / "audit.jsonl").unlink()
    _sql(home / "dek.db",
         "INSERT INTO data_subject_deks VALUES (CAST(? AS TEXT), CAST(? AS TEXT), 'short', "
         "CAST(? AS TEXT))", *saved)
    _damage(home, "tenant_id", "subj-good")
    ids = {row["subject"]: row["row_id"] for row in _listed("--show-subjects")}
    first = _run("repair", ids["subj-good"], "--tenant", "default", "--erasure-unchecked",
                 "--confirm")
    assert first.exit_code == 0, first.output
    before = _table(home)

    assert _listed()[0]["erasure_on_record"] == "unknown"
    done = _run("repair", ids["subj-bad"], "--from-db", str(old), "--confirm")

    assert done.exit_code == 1, done.output
    assert "--erasure-unchecked" in done.output
    assert _table(home) == before


@pytest.mark.parametrize("damaged", ["tenant_id", "created_at"])
def test_a_log_says_nothing_of_a_key_it_cannot_be_shown_to_cover(
    home: Path, damaged: str
) -> None:
    """One that begins after the key was made, or a key whose time cannot be read."""
    _damage(home, damaged)
    if damaged == "tenant_id":
        assert _listed()[0]["erasure_on_record"] == "no"
        (home.parent / "audit.jsonl").unlink()
        AuditLog(home.parent / "audit.jsonl").append(
            event_type=AuditEventType.ROLE_ASSIGN, actor="test", resource_id="someone"
        )

    assert _listed()[0]["erasure_on_record"] == "unknown"


# -- which key a record is of --------------------------------------------------


def _erase_in_another_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same subject erased in a home that shares the audit log and the pepper."""
    other = home.parent / "other-home"
    other.mkdir()
    store = DEKStore(other / "dek.db")
    store.get_or_create_dek("subj-bad")
    store.close()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(other))
    erased = CliRunner().invoke(app, ["pii", "erase", "subj-bad", "--retention-months", "0"])
    assert erased.exit_code == 0, erased.output
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))


def _record_that_names_no_key(home: Path) -> None:
    """A receipt of a release that recorded no fingerprint."""
    receipt = ErasureReceipt(subject_id="subj-bad", erased_at=datetime.now(timezone.utc))
    assert receipt.dek_fingerprint is None
    (_receipts(home) / "old.receipt.json").write_text(receipt.model_dump_json())


@pytest.mark.parametrize("record", ["another home", "names no key"])
def test_a_record_of_another_key_does_not_let_a_live_key_be_removed(
    home: Path, monkeypatch: pytest.MonkeyPatch, record: str
) -> None:
    if record == "another home":
        _erase_in_another_home(home, monkeypatch)
    else:
        _record_that_names_no_key(home)
    _damage(home, "tenant_id")  # the key can be read, so it can be compared
    before = _table(home)

    refused = _remove("--confirm")

    assert refused.exit_code == 1, refused.output
    assert "--no-erasure-record" in refused.output
    assert "none that names this key" in refused.output
    assert _listed()[0]["erasure_on_record"] == "unknown"
    _unchanged(home, before)

    # The subject asked to be erased after this key was made: it is not made readable again.
    repair = _run("repair", _row_id(), "--tenant", "default", "--erasure-unchecked", "--confirm")

    assert repair.exit_code == 1, repair.output
    assert "not made readable again" in repair.output
    _unchanged(home, before)

    assert _remove("--confirm", "--no-erasure-record").exit_code == 0


def test_a_damaged_key_cannot_be_compared_so_the_record_of_its_subject_counts(
    home: Path,
) -> None:
    _record_that_names_no_key(home)
    _damage(home, "dek_hex")

    assert _listed()[0]["erasure_on_record"] == "yes"


# -- on disk -------------------------------------------------------------------


def test_the_new_backup_folder_is_flushed_with_its_parent(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: set[int] = set()
    real = os.fsync

    def spy(fd: int) -> None:
        synced.add(os.fstat(fd).st_ino)
        real(fd)

    _damage(home, "subject_id")
    monkeypatch.setattr(os, "fsync", spy)

    assert _remove(*_FLAGS).exit_code == 0
    assert home.stat().st_ino in synced


@pytest.mark.parametrize("retraction", [True, False], ids=["log-takes-it", "log-takes-none"])
@pytest.mark.parametrize("command", ["remove", "repair"])
def test_a_change_that_is_rolled_back_is_not_left_on_record_as_done(
    home: Path, monkeypatch: pytest.MonkeyPatch, command: str, retraction: bool
) -> None:
    """The line of the entry is written, and the flush of it to disk fails."""
    _damage(home, "subject_id")
    before = _table(home)
    row_id = _row_id()
    real = AuditLog.append

    def append(self: AuditLog, **kwargs: Any) -> Any:
        state = (kwargs.get("details") or {}).get("state")
        if state == "ABORTED" and not retraction:
            raise OSError("no space")
        entry = real(self, **kwargs)
        if state == "COMPLETED":
            raise OSError("the flush failed")
        return entry

    monkeypatch.setattr(AuditLog, "append", append)
    args = (
        ["remove", row_id, *_FLAGS, "--retention-months", "0"]
        if command == "remove"
        else ["repair", row_id, "--subject", "subj-bad", "--confirm"]
    )

    done = _run(*args)

    assert done.exit_code == 1, done.output
    assert _table(home) == before
    assert not _backups(home)
    states = [entry["details"]["state"] for entry in _audit(home)]
    assert states == (["COMPLETED", "ABORTED"] if retraction else ["COMPLETED"])
    assert ("may still say COMPLETED" in done.output) is not retraction


# -- where the copies are ----------------------------------------------------


def test_a_server_reads_no_row_backup(home: Path) -> None:
    from novafabric.serve.paths import secret_paths

    assert (home / "dek-row-backups").resolve() in secret_paths()


def test_a_backup_set_says_that_it_leaves_the_row_backups_out(
    home: Path, tmp_path: Path
) -> None:
    _damage(home, "subject_id")
    assert _remove("--confirm", "--owner-unknown", "--no-erasure-record").exit_code == 0
    registry = get_connection(home / "registry.db")  # a set needs one
    init_schema(registry)
    registry.close()
    archive = tmp_path / "set.tar.gz"

    done = CliRunner().invoke(app, ["backup", "create", "--home", str(home), "-o", str(archive)])

    assert done.exit_code == 0, done.output
    import tarfile

    with tarfile.open(archive) as packed:
        assert not [name for name in packed.getnames() if "dek-row-backups" in name]
        member = packed.extractfile("manifest.json")
        assert member is not None
        coverage = json.loads(member.read())["coverage"]
    assert [c["status"] for c in coverage if c["component"] == "dek-row-backups"] == ["excluded"]


# -- a hold placed while the row is removed ---------------------------------


def test_a_placement_waits_while_a_row_is_removed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fcntl")
    _damage(home, "dek_hex")
    row_id = _row_id()
    placement = _Placement()
    real = dek_rows._commit_with_record

    def commit(*args: Any, **kwargs: Any) -> Any:
        placement.start()  # after the last read of the holds, before the row is gone
        return real(*args, **kwargs)

    monkeypatch.setattr(dek_rows, "_commit_with_record", commit)

    done = _run(
        "remove", row_id, "--retention-months", "0", "--confirm", "--no-erasure-record"
    )

    placement.finish()
    assert done.exit_code == 0, done.output
    assert not placement.returned_early, "the hold was accepted and the key still destroyed"
    assert WAITED_FOR_DELETE in placement.warnings


def test_a_row_stays_when_the_holds_cannot_be_locked(home: Path) -> None:
    pytest.importorskip("fcntl")
    _damage(home, "dek_hex")
    before = _table(home)
    (home / "registries" / ".delete.lock").mkdir(parents=True)

    done = _remove("--confirm", "--no-erasure-record")

    assert done.exit_code == 1, done.output
    assert "cannot be locked" in " ".join(done.output.split())
    _unchanged(home, before)
