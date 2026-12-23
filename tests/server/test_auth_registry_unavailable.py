"""A registry that cannot be read during authentication answers 503, never access.

Every store the credential check asks (API keys, SCIM de-provisioning, the key's
workspace binding, offline-token revocation, service accounts, role bindings) is
made to fail; each request is refused with ``503``, ``Retry-After`` and a message
that says nothing about the failure.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from httpx import Response  # noqa: E402

import novafabric.server.auth as auth_mod  # noqa: E402
from novafabric.server import (  # noqa: E402
    api_keys,
    offline_revocations,
    offline_tokens,
    scim_store,
    workspace_store,
)
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import JwksCache  # noqa: E402
from novafabric.server.config import ApiKeysConfig, OidcConfig, ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import generate_keypair, issue_token  # noqa: E402
from novafabric.server.routes import usage as usage_routes  # noqa: E402

LOCKED = "database is locked"
MESSAGE = (
    "The server registry could not be read, so access could not be checked. "
    "Retry shortly."
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)


def _offline_key(tmp_path: Path) -> Path:
    key = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(key)
    return key


def _client(
    tmp_path: Path,
    *,
    oidc: bool = False,
    insecure: bool = False,
    binding: bool = False,
) -> Iterator[TestClient]:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        local_token="local-admin-token-for-tests-0123456789",
        offline_key_path=str(tmp_path / "keys" / "offline-key.pem"),
        insecure_no_auth=insecure,
        oidc=(
            OidcConfig(issuer_url="https://idp.example.com", audience="nova")
            if oidc
            else OidcConfig()
        ),
        api_keys=ApiKeysConfig(enforce_workspace_binding=binding),
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def _api_key(tmp_path: Path, *, workspace: str | None = None) -> str:
    key, _ = api_keys.create_key(
        "alice@example.com",
        ["writer"],
        actor="test",
        workspace=workspace,
        db_path=tmp_path / "registry.db",
    )
    return key


def _token(tmp_path: Path, subject: str, roles: list[str]) -> str:
    return issue_token(subject, roles, 1, tmp_path / "keys" / "offline-key.pem")


def _break(
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    name: str,
    error: Exception | None = None,
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise error or sqlite3.OperationalError(LOCKED)

    monkeypatch.setattr(module, name, broken)


def _get(client: TestClient, credential: str) -> Response:
    return client.get("/v0/assets", headers={"Authorization": f"Bearer {credential}"})


def _assert_unavailable(response: Response) -> None:
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json() == {
        "error": {"code": "registry_unavailable", "message": MESSAGE, "details": {}}
    }


API_KEY_LOOKUPS = [
    (api_keys, "verify_key"),
    (scim_store, "is_deprovisioned"),
]


@pytest.mark.parametrize("oidc", [False, True], ids=["local-mode", "oidc-mode"])
@pytest.mark.parametrize(("module", "name"), API_KEY_LOOKUPS, ids=["key", "scim"])
def test_an_api_key_is_refused_with_503(
    module: ModuleType,
    name: str,
    oidc: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path)
    client = _client(tmp_path, oidc=oidc)
    assert _get(client, key).status_code == 200
    _break(monkeypatch, module, name)

    with caplog.at_level(logging.ERROR):
        _assert_unavailable(_get(client, key))

    assert LOCKED in caplog.text  # the detail is logged, not returned
    assert key not in caplog.text


@pytest.mark.parametrize("error", [OSError("disk I/O error"), RuntimeError("boom")])
def test_any_failure_of_the_key_lookup_is_refused(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path)
    client = _client(tmp_path)
    _break(monkeypatch, api_keys, "verify_key", error)

    _assert_unavailable(_get(client, key))


@pytest.mark.parametrize("name", ["_get_conn"])
def test_an_unreadable_workspace_binding_is_503_not_a_missing_workspace(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path, workspace="default")
    workspace_store.ensure_default(db_path=tmp_path / "registry.db")
    client = _client(tmp_path, binding=True)
    headers = {"Authorization": f"Bearer {key}"}  # /v0/version: open to a bound key
    assert client.get("/v0/version", headers=headers).status_code == 200
    _break(monkeypatch, workspace_store, name)

    _assert_unavailable(client.get("/v0/version", headers=headers))


OFFLINE_LOOKUPS = [
    (offline_tokens, "_get_conn"),
    (offline_revocations, "is_revoked"),
    (scim_store, "is_deprovisioned"),
]


@pytest.mark.parametrize("oidc", [False, True], ids=["local-mode", "oidc-mode"])
@pytest.mark.parametrize(
    ("module", "name"), OFFLINE_LOOKUPS, ids=["token-audit", "revocation", "scim"]
)
def test_an_offline_token_is_refused_with_503(
    module: ModuleType,
    name: str,
    oidc: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _offline_key(tmp_path)
    token = _token(tmp_path, "ci-bot", ["reader"])
    client = _client(tmp_path, oidc=oidc)
    assert _get(client, token).status_code == 200
    _break(monkeypatch, module, name)

    _assert_unavailable(_get(client, token))


def test_a_service_account_token_is_refused_with_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    token = _token(tmp_path, "svc:ci", ["reader"])
    client = _client(tmp_path)
    _break(monkeypatch, workspace_store, "get_service_account_by_name")

    _assert_unavailable(_get(client, token))


def test_unreadable_role_bindings_are_503_not_a_missing_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    token = _token(tmp_path, "carol@example.com", [])  # its roles come from bindings
    client = _client(tmp_path)
    _break(monkeypatch, workspace_store, "feature_in_use")

    _assert_unavailable(_get(client, token))


@pytest.mark.parametrize(("module", "name"), API_KEY_LOOKUPS, ids=["key", "scim"])
def test_insecure_no_auth_does_not_turn_the_failure_into_anonymous_access(
    module: ModuleType, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path)
    client = _client(tmp_path, insecure=True)
    _break(monkeypatch, module, name)

    _assert_unavailable(_get(client, key))


def test_a_write_is_refused_before_it_happens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path)
    client = _client(tmp_path)
    body = {"asset_type": "prompt", "name": "p", "version": "1.0.0", "spec": {}}
    headers = {"Authorization": f"Bearer {key}"}
    _break(monkeypatch, api_keys, "verify_key")

    response = client.post("/v0/assets", json=body, headers=headers)

    _assert_unavailable(response)
    monkeypatch.undo()
    assert client.get("/v0/assets", headers=headers).json()["items"] == []


@pytest.mark.parametrize(
    "url", ["/v0/usage", "/v0/usage/export?from=2026-08"], ids=["listing", "export"]
)
def test_an_unreadable_membership_list_is_503_not_an_empty_usage_report(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offline_key(tmp_path)
    key = _api_key(tmp_path)  # not an admin or auditor: the view is filtered
    client = _client(tmp_path)
    headers = {"Authorization": f"Bearer {key}"}
    assert client.get(url, headers=headers).status_code == 200
    _break(monkeypatch, usage_routes, "_membership_rows_read_only")

    _assert_unavailable(client.get(url, headers=headers))
