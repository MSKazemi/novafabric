"""API keys and SCIM hard DELETE follow SCIM de-provisioning (ADR-0139).

Two gaps beside the offline-token fix:

* An API key carries its own roles (``inherits_subject_roles=False``), so
  de-provisioning, which revokes only the owner's ``role_assignments`` rows,
  left the owner's keys authenticating with their full grant.
* A SCIM hard DELETE removed the ``scim_users`` row, leaving nothing for
  ``is_deprovisioned`` to match, so the deleted subject's offline tokens and
  API keys kept working. The delete now leaves a tombstone row.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric.server.auth as auth_mod  # noqa: E402
from novafabric.server import rbac_store, scim_store  # noqa: E402
from novafabric.server.api_keys import create_key  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import JwksCache  # noqa: E402
from novafabric.server.config import OidcConfig, ScimConfig, ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import generate_keypair, issue_token  # noqa: E402

SCIM_TOKEN = "test-provisioning-token-a16"
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
SCIM_TABLES = {
    "scim_users",
    "scim_audit_events",
    "scim_groups",
    "scim_group_members",
    "scim_group_role_grants",
    "scim_user_tombstones",
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def _db(tmp_path: Path) -> Path:
    return tmp_path / "t.db"


def _client(
    tmp_path: Path,
    *,
    oidc: bool = False,
    scim: bool = False,
    offline_key: Path | None = None,
) -> TestClient:
    cfg = ServerConfig(
        db_path=str(_db(tmp_path)),
        oidc=(
            OidcConfig(issuer_url="https://idp.example.com", audience="nova")
            if oidc
            else OidcConfig()
        ),
        scim=ScimConfig(enabled=scim),
        offline_key_path=str(offline_key) if offline_key else None,
    )
    if scim:
        cfg.scim_token = SCIM_TOKEN
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _key_for(tmp_path: Path, owner: str, roles: list[str] | None = None) -> str:
    full_key, _record = create_key(
        owner, roles or ["reader"], actor="test-admin", db_path=_db(tmp_path)
    )
    return full_key


def _get(client: TestClient, bearer: str) -> int:
    return client.get(
        "/v0/assets", headers={"Authorization": f"Bearer {bearer}"}
    ).status_code


def _scim_user(db: Path, user_name: str, *, active: bool) -> str:
    user = scim_store.create_user(user_name, db_path=db)
    if not active:
        scim_store.update_user(user.id, changes={"active": False}, db_path=db)
    return user.id


def _tables(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# A14 — API keys follow de-provisioning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("oidc", [False, True], ids=["local-mode", "oidc-mode"])
def test_a_deprovisioned_owners_key_is_refused(tmp_path: Path, oidc: bool) -> None:
    key = _key_for(tmp_path, "alice@example.com", ["writer"])
    _scim_user(_db(tmp_path), "alice@example.com", active=False)

    resp = _client(tmp_path, oidc=oidc).get(
        "/v0/assets", headers={"Authorization": f"Bearer {key}"}
    )

    assert resp.status_code == 401, resp.text
    assert "API key refused" in resp.text
    assert "de-provisioned" in resp.text


@pytest.mark.parametrize("oidc", [False, True], ids=["local-mode", "oidc-mode"])
def test_an_active_scim_owners_key_still_works(tmp_path: Path, oidc: bool) -> None:
    key = _key_for(tmp_path, "bob@example.com")
    _scim_user(_db(tmp_path), "bob@example.com", active=True)

    assert _get(_client(tmp_path, oidc=oidc), key) == 200


def test_reactivation_restores_the_key(tmp_path: Path) -> None:
    db = _db(tmp_path)
    key = _key_for(tmp_path, "carol@example.com")
    user_id = _scim_user(db, "carol@example.com", active=False)
    client = _client(tmp_path)
    assert _get(client, key) == 401

    scim_store.update_user(user_id, changes={"active": True}, db_path=db)

    assert _get(client, key) == 200


def test_another_owners_deprovisioning_does_not_refuse_this_key(tmp_path: Path) -> None:
    key = _key_for(tmp_path, "dave@example.com")
    other = _key_for(tmp_path, "mallory@example.com")
    _scim_user(_db(tmp_path), "mallory@example.com", active=False)
    client = _client(tmp_path)

    assert _get(client, key) == 200
    assert _get(client, other) == 401


def test_a_key_and_token_owned_by_the_external_id_are_refused(tmp_path: Path) -> None:
    # An identity provider may put externalId in ``sub``; roles, keys and offline
    # tokens are then given to that value.
    db = _db(tmp_path)
    pem = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(pem)
    key = _key_for(tmp_path, "00u1a2b3c4", ["writer"])
    token = issue_token("00u1a2b3c4", ["writer"], 1, pem)
    user = scim_store.create_user("ivy@example.com", external_id="00u1a2b3c4", db_path=db)
    client = _client(tmp_path, offline_key=pem)
    assert (_get(client, key), _get(client, token)) == (200, 200)

    scim_store.update_user(user.id, changes={"active": False}, db_path=db)

    assert (_get(client, key), _get(client, token)) == (401, 401)


def test_a_registry_without_scim_keeps_keys_working_and_gains_no_tables(
    tmp_path: Path,
) -> None:
    key = _key_for(tmp_path, "erin@example.com")

    assert _get(_client(tmp_path), key) == 200

    assert not (_tables(_db(tmp_path)) & SCIM_TABLES)  # the check is read-only


def test_an_unreadable_identity_store_refuses_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key_for(tmp_path, "frank@example.com", ["admin"])

    def _boom(*_a: object, **_k: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(scim_store, "is_deprovisioned", _boom)

    resp = _client(tmp_path).get("/v0/assets", headers={"Authorization": f"Bearer {key}"})
    assert resp.status_code == 503
    assert "could not be read" in resp.text


def test_an_invalid_key_is_still_refused_before_the_scim_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        scim_store, "is_deprovisioned", lambda subject, **_k: calls.append(subject) or False
    )

    resp = _client(tmp_path).get(
        "/v0/assets", headers={"Authorization": "Bearer nvfk_bogus_bogus"}
    )

    assert resp.status_code == 401
    assert "Invalid, revoked, or expired API key" in resp.text
    assert calls == []


# ---------------------------------------------------------------------------
# A16 — a SCIM hard DELETE leaves a tombstone that blocks the subject
# ---------------------------------------------------------------------------


def _scim_create(client: TestClient, user_name: str) -> str:
    resp = client.post(
        "/scim/v2/Users",
        json={"schemas": [USER_URN], "userName": user_name, "active": True},
        headers={"Authorization": f"Bearer {SCIM_TOKEN}"},
    )
    assert resp.status_code == 201, resp.text
    user_id: str = resp.json()["id"]
    return user_id


def test_hard_delete_refuses_the_subjects_keys_and_offline_tokens(tmp_path: Path) -> None:
    pem = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(pem)
    client = _client(tmp_path, scim=True, offline_key=pem)
    user_id = _scim_create(client, "gina@example.com")
    api_key = _key_for(tmp_path, "gina@example.com", ["writer"])
    token = issue_token("gina@example.com", ["writer"], 1, pem)
    bystander = _key_for(tmp_path, "hank@example.com")
    assert _get(client, api_key) == 200
    assert _get(client, token) == 200

    resp = client.delete(
        f"/scim/v2/Users/{user_id}", headers={"Authorization": f"Bearer {SCIM_TOKEN}"}
    )
    assert resp.status_code == 204, resp.text

    assert scim_store.get_user(user_id, db_path=_db(tmp_path)) is None
    assert _get(client, api_key) == 401
    assert _get(client, token) == 401
    assert _get(client, bystander) == 200


def test_recreating_a_deleted_user_name_restores_access(tmp_path: Path) -> None:
    client = _client(tmp_path, scim=True)
    user_id = _scim_create(client, "ivy@example.com")
    api_key = _key_for(tmp_path, "ivy@example.com")
    client.delete(
        f"/scim/v2/Users/{user_id}", headers={"Authorization": f"Bearer {SCIM_TOKEN}"}
    )
    assert _get(client, api_key) == 401

    _scim_create(client, "ivy@example.com")

    assert _get(client, api_key) == 200


class TestTombstoneStore:
    def test_delete_writes_a_tombstone(self, tmp_path: Path) -> None:
        db = tmp_path / "r.db"
        user_id = _scim_user(db, "gone@example.com", active=True)
        assert scim_store.is_deprovisioned("gone@example.com", db_path=db) is False

        assert scim_store.delete_user(user_id, db_path=db) is True

        assert scim_store.is_deprovisioned("gone@example.com", db_path=db) is True
        conn = sqlite3.connect(db)
        try:
            rows = conn.execute(
                "SELECT user_name, user_id FROM scim_user_tombstones"
            ).fetchall()
        finally:
            conn.close()
        assert rows == [("gone@example.com", user_id)]

    def test_deleting_an_unknown_id_writes_no_tombstone(self, tmp_path: Path) -> None:
        db = tmp_path / "r.db"
        _scim_user(db, "kept@example.com", active=True)

        assert scim_store.delete_user("no-such-id", db_path=db) is False

        conn = sqlite3.connect(db)
        try:
            count = conn.execute("SELECT COUNT(*) FROM scim_user_tombstones").fetchone()[0]
        finally:
            conn.close()
        assert count == 0
        assert scim_store.is_deprovisioned("kept@example.com", db_path=db) is False

    def test_recreate_clears_the_tombstone_and_the_new_row_governs(
        self, tmp_path: Path
    ) -> None:
        db = tmp_path / "r.db"
        first = _scim_user(db, "back@example.com", active=True)
        scim_store.delete_user(first, db_path=db)

        second = _scim_user(db, "back@example.com", active=True)
        assert scim_store.is_deprovisioned("back@example.com", db_path=db) is False

        scim_store.update_user(second, changes={"active": False}, db_path=db)
        assert scim_store.is_deprovisioned("back@example.com", db_path=db) is True

    def test_a_registry_from_before_the_tombstone_table_still_answers(
        self, tmp_path: Path
    ) -> None:
        db = tmp_path / "r.db"
        _scim_user(db, "old@example.com", active=False)
        conn = sqlite3.connect(db)
        try:
            conn.execute("DROP TABLE scim_user_tombstones")
            conn.commit()
        finally:
            conn.close()

        assert scim_store.is_deprovisioned("old@example.com", db_path=db) is True
        assert scim_store.is_deprovisioned("new@example.com", db_path=db) is False
        assert "scim_user_tombstones" not in _tables(db)  # still read-only


# ---------------------------------------------------------------------------
# The last admin, named by a user's externalId
# ---------------------------------------------------------------------------


def _scim_call(
    client: TestClient, method: str, path: str, body: dict[str, object] | None = None
) -> int:
    return client.request(
        method,
        f"/scim/v2{path}",
        json=body,
        headers={"Authorization": f"Bearer {SCIM_TOKEN}"},
    ).status_code


@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("DELETE", None),
        (
            "PATCH",
            {
                "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
                "Operations": [{"op": "replace", "value": {"active": False}}],
            },
        ),
    ],
)
def test_the_admin_named_by_an_external_id_is_not_locked_out(
    tmp_path: Path, method: str, body: dict[str, object] | None
) -> None:
    db = _db(tmp_path)
    client = _client(tmp_path, scim=True)
    user = scim_store.create_user("alice@example.com", external_id="ext-1", db_path=db)
    rbac_store.assign_role("ext-1", "admin", "test", db_path=db)
    key = _key_for(tmp_path, "ext-1", ["admin"])

    assert _scim_call(client, method, f"/Users/{user.id}", body) == 409
    assert _get(client, key) == 200
    assert scim_store.is_deprovisioned("ext-1", db_path=db) is False

    rbac_store.assign_role("other@example.com", "admin", "test", db_path=db)
    assert _scim_call(client, method, f"/Users/{user.id}", body) in (200, 204)
    assert _get(client, key) == 401


def test_an_inactive_create_does_not_lock_out_the_admin_named_by_its_external_id(
    tmp_path: Path,
) -> None:
    db = _db(tmp_path)
    client = _client(tmp_path, scim=True)
    rbac_store.assign_role("ext-1", "admin", "test", db_path=db)
    body: dict[str, object] = {
        "schemas": [USER_URN],
        "userName": "new@example.com",
        "externalId": "ext-1",
        "active": False,
    }

    assert _scim_call(client, "POST", "/Users", body) == 409
    assert scim_store.is_deprovisioned("ext-1", db_path=db) is False
