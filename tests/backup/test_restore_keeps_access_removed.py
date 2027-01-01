"""A restore does not give back access that was removed since the set was taken.

The set's ``registry.db`` replaces the one a server keeps its API keys, token revocations and
SCIM users in, so without a replay a revoked key works again.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from novafabric.backup import create_backup, restore_backup
from novafabric.registry.store import get_connection, init_schema
from novafabric.server import (
    api_keys,
    offline_revocations,
    rbac_store,
    scim_store,
    webhooks,
    workspace_store,
)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.commit()
    conn.close()
    return home


@pytest.mark.parametrize("elsewhere", [False, True], ids=["in-place", "another-directory"])
def test_what_was_removed_since_the_set_stays_removed(home: Path, elsewhere: bool) -> None:
    db = home / "registry.db"
    revoked, record = api_keys.create_key("mallory", ["writer"], actor="t", db_path=db)
    rotated, old = api_keys.create_key("ci", ["writer"], actor="t", db_path=db)
    gone = scim_store.create_user("mallory", db_path=db)
    idle = scim_store.create_user("carol", db_path=db)
    account = workspace_store.create_service_account("robot", "", "t", db_path=db)
    rbac_store.assign_role("eve", "admin", "t", db_path=db)
    rbac_store.assign_role("root", "admin", "t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path

    api_keys.revoke_key(record["key_id"], actor="t", db_path=db)
    api_keys.rotate_key(old["key_id"], actor="t", db_path=db, overlap_seconds=0)
    offline_revocations.revoke("tok-1", revoked_by="t", db_path=db)
    scim_store.delete_user(gone.id, db_path=db)
    scim_store.update_user(idle.id, changes={"active": False}, db_path=db)
    workspace_store.disable_service_account(account["id"], db_path=db)
    rbac_store.revoke_role("eve", "admin", db_path=db)
    target = home.parent / "restored" if elsewhere else home

    result = restore_backup(archive, home=target, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    restored = target / "registry.db"
    assert api_keys.verify_key(revoked, db_path=restored) is None
    assert api_keys.verify_key(rotated, db_path=restored) is None
    assert offline_revocations.is_revoked("tok-1", db_path=restored)
    assert scim_store.is_deprovisioned("mallory", db_path=restored)
    assert scim_store.is_deprovisioned("carol", db_path=restored)
    conn = get_connection(restored)
    assert conn.execute("SELECT disabled FROM service_accounts").fetchone()[0] == 1
    conn.close()
    detail = next(s.detail for s in result.steps if s.name == "access-revocation-replay")
    # A removed role leaves no record: it is back, and named.
    assert "eve admin" in detail


def test_a_damaged_older_registry_is_named_and_stops_nothing(home: Path) -> None:
    db = home / "registry.db"
    key, record = api_keys.create_key("bob", ["writer"], actor="t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    api_keys.revoke_key(record["key_id"], actor="t", db_path=db)
    earlier = home / ".pre-restore-20000101T000000Z"
    earlier.mkdir()
    (earlier / "registry.db").write_bytes(b"not a database" * 200)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert api_keys.verify_key(key, db_path=db) is None
    detail = next(s.detail for s in result.steps if s.name == "access-revocation-replay")
    assert str(earlier / "registry.db") in detail


def test_a_deleted_user_is_blocked_in_a_set_of_an_earlier_release(home: Path) -> None:
    db = home / "registry.db"
    user = scim_store.create_user("mallory", db_path=db)
    conn = get_connection(db)
    conn.execute("ALTER TABLE scim_user_tombstones DROP COLUMN external_id")  # as up to v0.129.0
    conn.commit()
    conn.close()
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    scim_store.delete_user(user.id, db_path=db)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert scim_store.is_deprovisioned("mallory", db_path=db)


def _move_aside(home: Path) -> None:
    """Keep the registry as it is now where an earlier ``--force`` restore would have put it."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    aside = home / f".pre-restore-{stamp}"
    aside.mkdir()
    source = get_connection(home / "registry.db")
    copy = sqlite3.connect(aside / "registry.db")
    source.backup(copy)
    copy.close()
    source.close()


def test_a_removal_that_was_undone_later_is_not_repeated(home: Path) -> None:
    db = home / "registry.db"
    deleted = scim_store.create_user("mallory", db_path=db)
    idle = scim_store.create_user("carol", db_path=db)
    _, hook = webhooks.create_webhook(
        "https://hooks.example.test/x", actor="t", allow_internal_targets=True, db_path=db
    )
    key, record = api_keys.create_key("ci", ["writer"], actor="t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path

    scim_store.delete_user(deleted.id, db_path=db)
    scim_store.update_user(idle.id, changes={"active": False}, db_path=db)
    webhooks.update_webhook(hook["hook_id"], actor="t", disabled=True, db_path=db)
    _, successor = api_keys.rotate_key(record["key_id"], actor="t", db_path=db, overlap_seconds=0)
    _move_aside(home)
    scim_store.create_user("mallory", db_path=db)
    scim_store.update_user(idle.id, changes={"active": True}, db_path=db)
    webhooks.update_webhook(
        hook["hook_id"], actor="t", disabled=False, allow_internal_targets=True, db_path=db
    )
    api_keys.undo_rotation(record["key_id"], successor["key_id"], actor="t", db_path=db)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not scim_store.is_deprovisioned("mallory", db_path=db)
    assert not scim_store.is_deprovisioned("carol", db_path=db)
    assert webhooks.get_webhook(hook["hook_id"], db_path=db)["disabled"] is False
    assert api_keys.verify_key(key, db_path=db) is not None


@pytest.mark.parametrize("known_to_the_set", [False, True], ids=["new-user", "re-created-user"])
def test_a_user_the_set_does_not_hold_under_that_id_is_deactivated(
    home: Path, known_to_the_set: bool
) -> None:
    db = home / "registry.db"
    api_keys.create_key("mallory", ["writer"], actor="t", db_path=db)
    first = scim_store.create_user("mallory", db_path=db) if known_to_the_set else None
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path

    if first is not None:
        scim_store.delete_user(first.id, db_path=db)
    later = scim_store.create_user("mallory", db_path=db)
    scim_store.update_user(later.id, changes={"active": False}, db_path=db)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert scim_store.is_deprovisioned("mallory", db_path=db)


def test_a_stopped_restore_still_keeps_removed_keys_removed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = home / "registry.db"
    key, record = api_keys.create_key("bob", ["writer"], actor="t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    api_keys.revoke_key(record["key_id"], actor="t", db_path=db)

    def no_room(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("novafabric.backup.restore._run_migrations", no_room)

    result = restore_backup(archive, home=home, force=True)

    assert not result.ok
    assert "access-revocation-replay" in [step.name for step in result.steps]
    assert api_keys.verify_key(key, db_path=db) is None


def test_a_second_restore_elsewhere_compares_with_the_live_registry(home: Path) -> None:
    db = home / "registry.db"
    rbac_store.assign_role("root", "admin", "t", db_path=db)
    rbac_store.assign_role("eve", "writer", "t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    staging = home.parent / "staging"
    assert restore_backup(archive, home=staging, force=True).ok  # the audit log exists here
    rbac_store.revoke_role("eve", "writer", db_path=db)

    result = restore_backup(archive, home=staging, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    detail = next(s.detail for s in result.steps if s.name == "access-revocation-replay")
    assert "eve writer" in detail


def test_a_revocation_still_in_the_wal_is_repeated_and_the_old_copy_stays(home: Path) -> None:
    """A killed server leaves its last writes in ``-wal``; reading them must not fold it in."""
    db = home / "registry.db"
    key, record = api_keys.create_key("mallory", ["writer"], actor="t", db_path=db)
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    script = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1])\n"
        "c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('PRAGMA wal_autocheckpoint=0')\n"
        "c.execute('UPDATE api_keys SET revoked_at = ? WHERE key_id = ?', sys.argv[2:4])\n"
        "c.commit()\n"
        "os._exit(0)\n"
    )
    removed_at = datetime.now(timezone.utc).isoformat()
    subprocess.run(
        [sys.executable, "-c", script, str(db), removed_at, record["key_id"]], check=True
    )
    left = Path(f"{db}-wal").read_bytes()

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert api_keys.verify_key(key, db_path=db) is None
    assert (Path(result.moved_aside or "") / "registry.db-wal").read_bytes() == left
