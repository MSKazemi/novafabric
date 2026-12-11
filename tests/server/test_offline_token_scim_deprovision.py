"""An offline token stops working once SCIM de-provisions its subject (ADR-0139).

The SCIM spec ("Deactivation semantics") says an offline token issued to a
subject MUST fail validation after de-provisioning. De-provisioning revoked the
subject's ``role_assignments`` rows, but a token minted with roles
(``nova server issue-token --roles writer``) carries its whole grant and never
reads those rows, so it kept authenticating with its full roles.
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


@pytest.fixture(autouse=True)
def _no_idp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


def _key(tmp_path: Path) -> Path:
    key = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(key)
    return key


def _client(tmp_path: Path, key: Path, *, oidc: bool) -> TestClient:
    cfg = ServerConfig(
        db_path=str(tmp_path / "t.db"),
        oidc=(
            OidcConfig(issuer_url="https://idp.example.com", audience="nova")
            if oidc
            else OidcConfig()
        ),
        offline_key_path=str(key),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _get(client: TestClient, token: str) -> int:
    return client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"}).status_code


def _scim_user(db: Path, user_name: str, *, active: bool) -> str:
    user = scim_store.create_user(user_name, db_path=db)
    if not active:
        scim_store.update_user(user.id, changes={"active": False}, db_path=db)
    return user.id


@pytest.mark.parametrize("oidc", [True, False], ids=["oidc-mode", "local-mode"])
def test_a_deprovisioned_subject_is_refused(tmp_path: Path, oidc: bool) -> None:
    key = _key(tmp_path)
    _scim_user(tmp_path / "t.db", "alice@example.com", active=False)
    token = issue_token("alice@example.com", ["writer"], 1, key)

    resp = _client(tmp_path, key, oidc=oidc).get(
        "/v0/assets", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 401, resp.text
    assert "de-provisioned" in resp.text


@pytest.mark.parametrize("oidc", [True, False], ids=["oidc-mode", "local-mode"])
def test_an_active_scim_subject_still_authenticates(tmp_path: Path, oidc: bool) -> None:
    key = _key(tmp_path)
    _scim_user(tmp_path / "t.db", "bob@example.com", active=True)
    token = issue_token("bob@example.com", ["reader"], 1, key)

    assert _get(_client(tmp_path, key, oidc=oidc), token) == 200


def test_reactivation_restores_the_token(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    key = _key(tmp_path)
    user_id = _scim_user(db, "carol@example.com", active=False)
    token = issue_token("carol@example.com", ["reader"], 1, key)
    client = _client(tmp_path, key, oidc=True)
    assert _get(client, token) == 401

    scim_store.update_user(user_id, changes={"active": True}, db_path=db)

    assert _get(client, token) == 200


def test_another_subjects_deprovisioning_does_not_refuse_this_one(tmp_path: Path) -> None:
    key = _key(tmp_path)
    _scim_user(tmp_path / "t.db", "mallory@example.com", active=False)
    token = issue_token("dave@example.com", ["reader"], 1, key)

    assert _get(_client(tmp_path, key, oidc=True), token) == 200


def test_a_registry_without_scim_is_unaffected_and_gains_no_tables(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    key = _key(tmp_path)
    token = issue_token("erin@example.com", ["reader"], 1, key)

    assert _get(_client(tmp_path, key, oidc=True), token) == 200

    conn = sqlite3.connect(db)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "scim_users" not in names  # the check is read-only


def test_an_unreadable_identity_store_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    token = issue_token("frank@example.com", ["admin"], 1, key)

    def _boom(*_a: object, **_k: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(scim_store, "is_deprovisioned", _boom)

    resp = _client(tmp_path, key, oidc=True).get(
        "/v0/assets", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401
    assert "could not be read" in resp.text


class TestIsDeprovisioned:
    def test_unknown_user_is_not_deprovisioned(self, tmp_path: Path) -> None:
        db = tmp_path / "r.db"
        _scim_user(db, "known@example.com", active=False)
        assert scim_store.is_deprovisioned("unknown@example.com", db_path=db) is False

    def test_inactive_user_is_deprovisioned(self, tmp_path: Path) -> None:
        db = tmp_path / "r.db"
        _scim_user(db, "gone@example.com", active=False)
        assert scim_store.is_deprovisioned("gone@example.com", db_path=db) is True

    def test_active_user_is_not_deprovisioned(self, tmp_path: Path) -> None:
        db = tmp_path / "r.db"
        _scim_user(db, "here@example.com", active=True)
        assert scim_store.is_deprovisioned("here@example.com", db_path=db) is False

    def test_no_scim_tables_answers_false(self, tmp_path: Path) -> None:
        assert scim_store.is_deprovisioned("x", db_path=tmp_path / "empty.db") is False
