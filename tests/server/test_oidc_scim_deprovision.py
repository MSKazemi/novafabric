"""SCIM de-provisioning reaches OIDC tokens and workspace/org memberships (ADR-0139).

The IdP keeps a token it issued valid until ``exp``, so the server has to refuse
the subject itself. Memberships are grants like role rows: they go with them.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

jwt = pytest.importorskip("jwt")
pytest.importorskip("fastapi")

from cryptography.hazmat.primitives.asymmetric.rsa import (  # noqa: E402
    RSAPrivateKey,
    generate_private_key,
)
from fastapi.testclient import TestClient  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402

import novafabric.server.auth as auth_mod  # noqa: E402
from novafabric.server import scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import JwksCache  # noqa: E402
from novafabric.server.config import OidcConfig, ScimConfig, ServerConfig  # noqa: E402

ISSUER = "https://oidc.example.com"
AUDIENCE = "nova-server"
KID = "scim-kid"
SCIM_TOKEN = "test-provisioning-token"
USER = "alice@example.com"
PATCH_OP = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


@pytest.fixture(scope="module")
def rsa_key() -> RSAPrivateKey:
    return generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def _isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rsa_key: RSAPrivateKey
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    jwk = json.loads(RSAAlgorithm.to_jwk(rsa_key.public_key())) | {"kid": KID, "alg": "RS256"}
    monkeypatch.setattr(JwksCache, "get_key", lambda self, kid: jwk if kid == KID else None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


def _db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


def _client(tmp_path: Path) -> TestClient:
    cfg = ServerConfig(
        db_path=str(_db(tmp_path)),
        oidc=OidcConfig(issuer_url=ISSUER, audience=AUDIENCE),
        scim=ScimConfig(enabled=True),
        scim_token=SCIM_TOKEN,
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _oidc(key: RSAPrivateKey, subject: str = USER) -> dict[str, str]:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": subject,
        "aud": AUDIENCE,
        "iss": ISSUER,
        "iat": now,
        "exp": now + 3600,
        "nova_roles": ["reader"],
    }
    token = jwt.encode(payload, key, algorithm="RS256", headers={"kid": KID})
    return {"Authorization": f"Bearer {token}"}


_SCIM = {"Authorization": f"Bearer {SCIM_TOKEN}"}


def _deactivate(client: TestClient, user_id: str) -> None:
    response = client.patch(
        f"/scim/v2/Users/{user_id}",
        headers=_SCIM,
        json={
            "schemas": [PATCH_OP],
            "Operations": [{"op": "replace", "path": "active", "value": False}],
        },
    )
    assert response.status_code == 200, response.text


def _delete(client: TestClient, user_id: str) -> None:
    response = client.delete(f"/scim/v2/Users/{user_id}", headers=_SCIM)
    assert response.status_code == 204, response.text


@pytest.mark.parametrize("remove", [_deactivate, _delete], ids=["deactivate", "delete"])
def test_a_deprovisioned_subjects_oidc_token_is_refused(
    tmp_path: Path, rsa_key: RSAPrivateKey, remove: Any
) -> None:
    client = _client(tmp_path)
    user = scim_store.create_user(USER, db_path=_db(tmp_path))
    assert client.get("/v0/assets", headers=_oidc(rsa_key)).status_code == 200

    remove(client, user.id)

    response = client.get("/v0/assets", headers=_oidc(rsa_key))
    assert response.status_code == 401, response.text
    assert "de-provisioned" in response.text
    other = _oidc(rsa_key, "bob@example.com")
    assert client.get("/v0/assets", headers=other).status_code == 200


def test_an_unreadable_identity_store_refuses_an_oidc_token(
    tmp_path: Path, rsa_key: RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_a: object, **_k: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    client = _client(tmp_path)
    monkeypatch.setattr(scim_store, "is_deprovisioned", _boom)

    assert client.get("/v0/assets", headers=_oidc(rsa_key)).status_code == 503


@pytest.mark.parametrize("remove", [_deactivate, _delete], ids=["deactivate", "delete"])
def test_deprovisioning_removes_the_subjects_memberships(
    tmp_path: Path, remove: Any
) -> None:
    db = _db(tmp_path)
    client = _client(tmp_path)
    org = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    ws = workspace_store.create_workspace(org["id"], "ml", "ML", "t", db_path=db)
    for principal in (USER, "bob@example.com"):
        workspace_store.add_membership(
            principal, "workspace", ws["id"], "admin", "t", db_path=db
        )
        workspace_store.add_membership(principal, "org", org["id"], "auditor", "t", db_path=db)
    user = scim_store.create_user(USER, db_path=db)

    remove(client, user.id)

    assert workspace_store.list_memberships(principal=USER, db_path=db) == []
    assert len(workspace_store.list_memberships(principal="bob@example.com", db_path=db)) == 2
    audit = (tmp_path / "dash.jsonl").read_text()
    assert audit.count('"revoke_membership"') == 2


# -- a `sub` that is the SCIM externalId, not the userName --------------------

EXTERNAL = "00u1a2b3c4"


def _status(client: TestClient, key: RSAPrivateKey, subject: str = EXTERNAL) -> int:
    return client.get("/v0/assets", headers=_oidc(key, subject)).status_code


@pytest.mark.parametrize("remove", [_deactivate, _delete], ids=["deactivate", "delete"])
def test_a_sub_that_is_the_external_id_is_refused_after_deprovisioning(
    tmp_path: Path, rsa_key: RSAPrivateKey, remove: Any
) -> None:
    client = _client(tmp_path)
    user = scim_store.create_user(USER, external_id=EXTERNAL, db_path=_db(tmp_path))
    assert _status(client, rsa_key) == 200

    remove(client, user.id)

    assert _status(client, rsa_key) == 401
    assert _status(client, rsa_key, "00u-somebody-else") == 200


def test_an_active_user_with_the_same_external_id_lets_the_sub_through(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    client = _client(tmp_path)
    old = scim_store.create_user(USER, external_id=EXTERNAL, db_path=_db(tmp_path))
    _delete(client, old.id)
    assert _status(client, rsa_key) == 401

    scim_store.create_user("alice.new@example.com", external_id=EXTERNAL, db_path=_db(tmp_path))

    assert _status(client, rsa_key) == 200


def test_an_external_id_never_blocks_a_stored_active_user_name(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    client = _client(tmp_path)
    scim_store.create_user("bob@example.com", db_path=_db(tmp_path))
    other = scim_store.create_user(USER, external_id="bob@example.com", db_path=_db(tmp_path))

    _deactivate(client, other.id)

    assert _status(client, rsa_key, "bob@example.com") == 200


def test_the_external_id_of_a_refused_inactive_create_is_blocked(
    tmp_path: Path, rsa_key: RSAPrivateKey
) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/scim/v2/Users",
        headers=_SCIM,
        json={
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
            "userName": "alice ",
            "externalId": EXTERNAL,
            "active": False,
        },
    )
    assert response.status_code == 400, response.text

    assert _status(client, rsa_key) == 401


def test_only_an_oidc_token_is_matched_by_external_id(tmp_path: Path) -> None:
    db = _db(tmp_path)
    user = scim_store.create_user(USER, external_id=EXTERNAL, db_path=db)
    scim_store.update_user(user.id, changes={"active": False}, db_path=db)

    assert not scim_store.is_deprovisioned(EXTERNAL, db_path=db)
    assert scim_store.is_deprovisioned(EXTERNAL, db_path=db, match_external_id=True)
    assert not scim_store.is_deprovisioned("", db_path=db, match_external_id=True)


def test_a_tombstone_table_without_external_id_is_read_and_then_extended(
    tmp_path: Path,
) -> None:
    db = _db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE scim_user_tombstones ("
        " user_name TEXT PRIMARY KEY, user_id TEXT NOT NULL, deleted_at TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO scim_user_tombstones VALUES ('gone@example.com', 'x', 'y')")
    conn.commit()
    conn.close()

    assert not scim_store.is_deprovisioned(EXTERNAL, db_path=db, match_external_id=True)
    assert scim_store.is_deprovisioned("gone@example.com", db_path=db)

    user = scim_store.create_user(USER, external_id=EXTERNAL, db_path=db)
    assert scim_store.delete_user(user.id, db_path=db)

    assert scim_store.is_deprovisioned(EXTERNAL, db_path=db, match_external_id=True)
    assert scim_store.is_deprovisioned("gone@example.com", db_path=db)
