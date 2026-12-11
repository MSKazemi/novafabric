"""A server revokes an offline token in its own registry (owner decision A13).

``nova server revoke-token`` marks ``<key-stem>-tokens.db`` beside the signing
key on the issuing host. A server given only the ``.pub`` never reads that file,
so a revoked token kept authenticating there. ``POST
/v0/admin/offline-tokens/{token_id}/revoke`` records the revocation in the
server registry, and every offline-token request checks it.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

import novafabric.server.auth as auth_mod
from novafabric.serve import audit as audit_mod
from novafabric.server import offline_revocations
from novafabric.server.app import create_app
from novafabric.server.auth import JwksCache
from novafabric.server.config import OidcConfig, ServerConfig
from novafabric.server.offline_tokens import (
    generate_keypair,
    issue_token,
    revoke_token,
    verify_offline_token,
)


@pytest.fixture(autouse=True)
def _no_idp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


@pytest.fixture
def audit_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _record(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return kwargs

    monkeypatch.setattr(audit_mod, "append", _record)
    return calls


def _issuer_key(tmp_path: Path) -> Path:
    key = tmp_path / "issuer" / "offline-key.pem"
    generate_keypair(key)
    return key


def _server_pub(tmp_path: Path, issuer_key: Path) -> Path:
    """The documented setup: the server host holds only a copy of the ``.pub``."""
    pub = tmp_path / "server-keys" / "offline-key.pub"
    pub.parent.mkdir(parents=True)
    pub.write_bytes(issuer_key.with_suffix(".pub").read_bytes())
    return pub


def _client(tmp_path: Path, offline_key: Path, *, oidc: bool = False) -> TestClient:
    cfg = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        oidc=(
            OidcConfig(issuer_url="https://idp.example.com", audience="nova")
            if oidc
            else OidcConfig()
        ),
        offline_key_path=str(offline_key),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _jti(token: str) -> str:
    return str(jwt.decode(token, options={"verify_signature": False})["jti"])


def _revocation_audits(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in calls if c.get("action") == "revoke_offline_token"]


def _revoke(client: TestClient, admin: str, jti: str, **body: Any) -> Any:
    return client.post(
        f"/v0/admin/offline-tokens/{jti}/revoke",
        headers=_bearer(admin),
        json=body or None,
    )


@pytest.mark.parametrize("oidc", [True, False], ids=["oidc-mode", "local-mode"])
def test_a_registry_revocation_reaches_a_pub_only_server(
    tmp_path: Path, oidc: bool, audit_calls: list[dict[str, Any]]
) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key), oidc=oidc)
    admin = issue_token("ops@example.com", ["admin"], 1, key)
    target = issue_token("ci-bot", ["reader"], 1, key)
    assert client.get("/v0/assets", headers=_bearer(target)).status_code == 200

    resp = _revoke(client, admin, _jti(target), reason="leaked in a CI log")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token_id"] == _jti(target)
    assert body["revoked"] is True
    assert body["already_revoked"] is False
    after = client.get("/v0/assets", headers=_bearer(target))
    assert after.status_code == 401, after.text
    assert "revoked" in after.text
    # The admin's own token is untouched.
    assert client.get("/v0/assets", headers=_bearer(admin)).status_code == 200
    revocations = _revocation_audits(audit_calls)
    assert len(revocations) == 1
    assert revocations[0]["args"] == {"token_id": _jti(target), "already_revoked": False}
    assert revocations[0]["actor_token_fp"] == "ops@exam"


def test_revoking_twice_is_idempotent(
    tmp_path: Path, audit_calls: list[dict[str, Any]]
) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    admin = issue_token("ops@example.com", ["admin"], 1, key)
    jti = _jti(issue_token("ci-bot", ["reader"], 1, key))

    first = _revoke(client, admin, jti).json()
    second = _revoke(client, admin, jti, reason="again")

    assert second.status_code == 200, second.text
    assert second.json()["already_revoked"] is True
    assert second.json()["revoked_at"] == first["revoked_at"]
    assert [c["args"]["already_revoked"] for c in _revocation_audits(audit_calls)] == [
        False,
        True,
    ]


def test_an_unknown_jti_can_be_revoked_in_advance(tmp_path: Path) -> None:
    """The server never saw the issue, so no issue record is required."""
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    admin = issue_token("ops@example.com", ["admin"], 1, key)

    resp = _revoke(client, admin, "00000000-0000-4000-8000-000000000000")

    assert resp.status_code == 200, resp.text
    assert offline_revocations.is_revoked(
        "00000000-0000-4000-8000-000000000000", db_path=tmp_path / "registry.db"
    )


def test_a_non_admin_cannot_revoke(tmp_path: Path) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    writer = issue_token("dev@example.com", ["writer"], 1, key)
    target = issue_token("ci-bot", ["reader"], 1, key)

    resp = _revoke(client, writer, _jti(target))

    assert resp.status_code == 403, resp.text
    assert client.get("/v0/assets", headers=_bearer(target)).status_code == 200


def test_an_unauthenticated_caller_cannot_revoke(tmp_path: Path) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    target = issue_token("ci-bot", ["reader"], 1, key)

    resp = client.post(f"/v0/admin/offline-tokens/{_jti(target)}/revoke")

    assert resp.status_code == 401, resp.text
    assert client.get("/v0/assets", headers=_bearer(target)).status_code == 200


@pytest.mark.parametrize("bad", ["a b", "x" * 129, "a%2Fb"], ids=["space", "too-long", "slash"])
def test_a_malformed_token_id_is_refused(tmp_path: Path, bad: str) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    admin = issue_token("ops@example.com", ["admin"], 1, key)

    resp = _revoke(client, admin, bad)

    assert resp.status_code in (404, 422), resp.text
    db = tmp_path / "registry.db"
    assert not (db.exists() and offline_revocations.TABLE in _tables(db))


def test_an_oversized_reason_is_refused(tmp_path: Path) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    admin = issue_token("ops@example.com", ["admin"], 1, key)
    jti = _jti(issue_token("ci-bot", ["reader"], 1, key))

    resp = _revoke(client, admin, jti, reason="r" * 1025)

    assert resp.status_code == 422, resp.text
    assert not offline_revocations.is_revoked(jti, db_path=tmp_path / "registry.db")


def test_the_file_based_revocation_still_applies(tmp_path: Path) -> None:
    """A token revoked the old way (the file beside the server's key) stays revoked."""
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, key)  # server reads the issuer's own key dir
    target = issue_token("ci-bot", ["reader"], 1, key)
    revoke_token(_jti(target), key)

    resp = client.get("/v0/assets", headers=_bearer(target))

    assert resp.status_code == 401, resp.text
    assert "revoked" in resp.text


def test_an_unreadable_revocation_store_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _issuer_key(tmp_path)
    client = _client(tmp_path, _server_pub(tmp_path, key))
    target = issue_token("ci-bot", ["reader"], 1, key)

    def _broken(token_id: str, *, db_path: Path | None = None) -> bool:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(offline_revocations, "is_revoked", _broken)

    resp = client.get("/v0/assets", headers=_bearer(target))

    assert resp.status_code == 401, resp.text
    assert "revocation store could not be read" in resp.text


# -- store ---------------------------------------------------------------------


def _tables(db: Path) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_is_revoked_never_creates_the_table(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"

    assert offline_revocations.is_revoked("some-jti", db_path=db) is False
    assert offline_revocations.TABLE not in _tables(db)


def test_revoke_creates_the_table_and_keeps_the_first_record(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"

    first = offline_revocations.revoke("jti-1", revoked_by="ops", reason="leak", db_path=db)
    second = offline_revocations.revoke("jti-1", revoked_by="other", reason=None, db_path=db)

    assert offline_revocations.TABLE in _tables(db)
    assert first.already_revoked is False
    assert second.already_revoked is True
    assert (second.revoked_by, second.reason, second.revoked_at) == (
        "ops",
        "leak",
        first.revoked_at,
    )
    assert offline_revocations.is_revoked("jti-1", db_path=db) is True
    assert offline_revocations.is_revoked("jti-2", db_path=db) is False


# -- verifier keyword ------------------------------------------------------------


def test_verify_offline_token_returns_the_jti_on_request(tmp_path: Path) -> None:
    key = _issuer_key(tmp_path)
    token = issue_token("ci-bot", ["reader"], 1, key)

    ctx, token_id = verify_offline_token(token, key, return_token_id=True)
    plain = verify_offline_token(token, key)

    assert token_id == _jti(token)
    assert ctx.subject == plain.subject == "ci-bot"
