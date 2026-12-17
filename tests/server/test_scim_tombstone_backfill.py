"""A user removed with SCIM ``DELETE`` before tombstones existed is blocked once the server starts.

Before 0.111.0 a ``DELETE /scim/v2/Users/{id}`` removed the ``scim_users`` row and appended a
``user.delete`` audit event, and nothing else. De-provisioning reads ``scim_users`` (and, since 0.111.0, a
tombstone written by the new delete path), so a subject deleted by an older server had neither and kept
authenticating with its offline token or API key. The server now writes the missing tombstones from the
audit events when it starts.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import novafabric.server.auth as auth_mod
from novafabric.server import scim_store
from novafabric.server.app import create_app
from novafabric.server.auth import JwksCache
from novafabric.server.config import OidcConfig, ServerConfig
from novafabric.server.offline_tokens import generate_keypair, issue_token

# The two SCIM tables exactly as 0.110.0 created them: no tombstone table.
_OLD_DDL = """
CREATE TABLE scim_users (
    id TEXT PRIMARY KEY, user_name TEXT NOT NULL UNIQUE, external_id TEXT, display_name TEXT,
    active INTEGER NOT NULL, emails TEXT, created TEXT NOT NULL, last_modified TEXT NOT NULL
);
CREATE TABLE scim_audit_events (
    event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL, actor TEXT NOT NULL, operation TEXT NOT NULL,
    resource_type TEXT NOT NULL, subject TEXT NOT NULL, roles_before TEXT NOT NULL,
    roles_after TEXT NOT NULL, scim_request_id TEXT
);
"""
_T0 = "2026-01-01T00:00:{:02d}+00:00"


@pytest.fixture(autouse=True)
def _no_idp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


def _legacy_registry(
    db: Path,
    events: list[tuple[str, str, str]],
    users: tuple[str, ...] = (),
) -> None:
    """A registry as 0.110.0 left it: *events* are ``(operation, subject, resource_type)`` in order."""
    conn = sqlite3.connect(db)
    try:
        conn.executescript(_OLD_DDL)
        for n, (operation, subject, resource_type) in enumerate(events):
            conn.execute(
                "INSERT INTO scim_audit_events VALUES (?, ?, 'idp', ?, ?, ?, '[]', '[]', NULL)",
                (f"01EVENT{n:020d}", _T0.format(n), operation, resource_type, subject),
            )
        for n, name in enumerate(users):
            conn.execute(
                "INSERT INTO scim_users VALUES (?, ?, NULL, NULL, 1, NULL, ?, ?)",
                (f"id-{n}", name, _T0.format(0), _T0.format(0)),
            )
        conn.commit()
    finally:
        conn.close()


def _tombstones(db: Path) -> dict[str, tuple[str, str]]:
    conn = sqlite3.connect(db)
    try:
        return {
            r[0]: (r[1], r[2])
            for r in conn.execute("SELECT user_name, user_id, deleted_at FROM scim_user_tombstones")
        }
    finally:
        conn.close()


# --- the store function -----------------------------------------------------------------


def test_a_delete_with_no_later_create_gets_a_tombstone(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _legacy_registry(
        db,
        [
            ("user.create", "alice@example.com", "User"),
            ("user.delete", "alice@example.com", "User"),
        ],
    )
    assert scim_store.is_deprovisioned("alice@example.com", db_path=db) is False

    assert scim_store.backfill_tombstones(db_path=db) == 1

    assert scim_store.is_deprovisioned("alice@example.com", db_path=db) is True
    ((user_id, deleted_at),) = _tombstones(db).values()
    assert user_id.startswith("backfilled:")
    assert deleted_at == _T0.format(1), "the tombstone carries when the user was deleted"


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _legacy_registry(db, [("user.delete", "alice@example.com", "User")])
    assert scim_store.backfill_tombstones(db_path=db) == 1
    before = _tombstones(db)
    assert scim_store.backfill_tombstones(db_path=db) == 0
    assert _tombstones(db) == before


def test_a_user_created_again_after_the_delete_is_not_blocked(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _legacy_registry(
        db,
        [
            ("user.create", "bob@example.com", "User"),
            ("user.delete", "bob@example.com", "User"),
            ("user.create", "bob@example.com", "User"),
        ],
        users=("bob@example.com",),
    )
    assert scim_store.backfill_tombstones(db_path=db) == 0
    assert scim_store.is_deprovisioned("bob@example.com", db_path=db) is False


def test_a_later_delete_wins_over_an_earlier_create(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _legacy_registry(
        db,
        [
            ("user.create", "carol@example.com", "User"),
            ("user.delete", "carol@example.com", "User"),
            ("user.create", "carol@example.com", "User"),
            ("user.delete", "carol@example.com", "User"),
        ],
    )
    assert scim_store.backfill_tombstones(db_path=db) == 1
    assert scim_store.is_deprovisioned("carol@example.com", db_path=db) is True


def test_a_user_row_that_exists_is_never_tombstoned(tmp_path: Path) -> None:
    """A delete event with the row still present means the row is newer than the event."""
    db = tmp_path / "t.db"
    _legacy_registry(db, [("user.delete", "dave@example.com", "User")], users=("dave@example.com",))
    assert scim_store.backfill_tombstones(db_path=db) == 0


def test_group_events_and_other_operations_are_ignored(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _legacy_registry(
        db,
        [
            ("user.delete", "eng", "Group"),
            ("group.delete", "eng", "Group"),
            ("user.deactivate", "erin@example.com", "User"),
            ("user.update", "erin@example.com", "User"),
        ],
    )
    assert scim_store.backfill_tombstones(db_path=db) == 0
    assert scim_store.is_deprovisioned("eng", db_path=db) is False


def test_an_existing_tombstone_is_left_as_it_is(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    user = scim_store.create_user("frank@example.com", db_path=db)
    assert scim_store.delete_user(user.id, db_path=db)
    before = _tombstones(db)
    scim_store.append_audit_event(
        actor="idp",
        operation="user.delete",
        resource_type="User",
        subject="frank@example.com",
        roles_before=[],
        roles_after=[],
        db_path=db,
    )
    assert scim_store.backfill_tombstones(db_path=db) == 0
    assert _tombstones(db) == before


def test_a_registry_that_never_saw_scim_is_not_changed(tmp_path: Path) -> None:
    missing = tmp_path / "none.db"
    assert scim_store.backfill_tombstones(db_path=missing) == 0
    assert not missing.exists(), "no registry file is created"

    other = tmp_path / "other.db"
    conn = sqlite3.connect(other)
    conn.execute("CREATE TABLE unrelated (x)")
    conn.commit()
    conn.close()
    assert scim_store.backfill_tombstones(db_path=other) == 0
    conn = sqlite3.connect(other)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    assert names == {"unrelated"}, "no SCIM table is created by the backfill"


# --- through the server, as the issue asks: delete with the old behaviour, upgrade, refused ---


def _key(tmp_path: Path) -> Path:
    key = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(key)
    return key


def _config(tmp_path: Path, key: Path, *, oidc: bool) -> ServerConfig:
    return ServerConfig(
        db_path=str(tmp_path / "t.db"),
        oidc=(
            OidcConfig(issuer_url="https://idp.example.com", audience="nova")
            if oidc
            else OidcConfig()
        ),
        offline_key_path=str(key),
    )


def _status(client: TestClient, subject: str, key: Path) -> int:
    token = issue_token(subject, ["writer"], 1, key)
    return client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"}).status_code


@pytest.mark.parametrize("oidc", [True, False], ids=["oidc-mode", "local-mode"])
def test_a_subject_deleted_by_the_old_server_is_refused_after_the_upgrade(
    tmp_path: Path, oidc: bool
) -> None:
    key = _key(tmp_path)
    _legacy_registry(
        tmp_path / "t.db",
        [
            ("user.create", "alice@example.com", "User"),
            ("user.delete", "alice@example.com", "User"),
            ("user.create", "bob@example.com", "User"),
        ],
        users=("bob@example.com",),
    )
    app = create_app(_config(tmp_path, key, oidc=oidc))

    with TestClient(app, raise_server_exceptions=False) as client:  # runs the startup
        alice = client.get(
            "/v0/assets",
            headers={
                "Authorization": f"Bearer {issue_token('alice@example.com', ['writer'], 1, key)}"
            },
        )
        assert alice.status_code == 401, alice.text
        assert "de-provisioned" in alice.text
        assert _status(client, "bob@example.com", key) != 401, (
            "a user that still exists is not refused"
        )
        assert _status(client, "never-in-scim@example.com", key) != 401


def test_an_api_key_of_a_subject_deleted_by_the_old_server_is_refused(tmp_path: Path) -> None:
    from novafabric.server.api_keys import create_key

    db = tmp_path / "t.db"
    _legacy_registry(
        db,
        [("user.create", "gina@example.com", "User"), ("user.delete", "gina@example.com", "User")],
    )
    full_key, _record = create_key("gina@example.com", ["writer"], actor="test-admin", db_path=db)
    app = create_app(_config(tmp_path, _key(tmp_path), oidc=False))

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/v0/assets", headers={"Authorization": f"Bearer {full_key}"})
    assert resp.status_code == 401, resp.text
    assert "de-provisioned" in resp.text
