"""SCIM de-provisioning reaches OIDC tokens and workspace/org memberships (ADR-0139).

The IdP keeps a token it issued valid until ``exp``, so the server has to refuse
the subject itself. Memberships are grants like role rows: they go with them.
"""
from __future__ import annotations

import json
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
    import sqlite3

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
