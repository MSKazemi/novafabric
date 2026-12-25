"""A workspace-bound API key cannot leave its workspace (ADR-0294 D2, enforcement on).

The binding was compared with the header and the ``workspace`` query parameter
only, so a bound key still reached ``/v0/workspaces/{other}/...`` by id, and an
admin one could obtain a credential with no binding at all.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ApiKeysConfig, ServerConfig  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture
def spaces(db: Path) -> dict[str, str]:
    """Two workspaces of one org: slug -> id."""
    org = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    return {
        slug: workspace_store.create_workspace(org["id"], slug, slug, "t", db_path=db)["id"]
        for slug in ("ml", "other")
    }


def _client(db: Path, *, enforce: bool = True, offline_key: Path | None = None) -> TestClient:
    cfg = ServerConfig(
        db_path=str(db),
        api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
        offline_key_path=str(offline_key) if offline_key else None,
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _key(db: Path, workspace: str | None) -> tuple[str, str]:
    key, record = api_keys.create_key(
        "svc", ["admin"], actor="t", workspace=workspace, db_path=db
    )
    return key, record["key_id"]


def _key_with_stored_workspace(db: Path, workspace: str) -> tuple[str, str]:
    """A key whose row holds *workspace*, which creating one may refuse."""
    key, key_id = _key(db, None)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE api_keys SET workspace = ? WHERE key_id = ?", (workspace, key_id))
    conn.commit()
    conn.close()
    return key, key_id


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _refused(response: object) -> None:
    assert response.status_code == 403, response.text  # type: ignore[attr-defined]
    error = response.json()["error"]  # type: ignore[attr-defined]
    assert error["code"] == "workspace_binding_mismatch"


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("GET", "", None),
        ("POST", "/memberships", {"principal": "eve", "role": "admin"}),
        ("DELETE", "/memberships/eve/admin", None),
        ("DELETE", "", None),
    ],
)
def test_another_workspaces_routes_are_refused(
    db: Path, spaces: dict[str, str], method: str, suffix: str, body: object
) -> None:
    key, _ = _key(db, "ml")

    response = _client(db).request(
        method, f"/v0/workspaces/{spaces['other']}{suffix}", headers=_auth(key), json=body
    )

    _refused(response)
    assert workspace_store.get_workspace(spaces["other"], db_path=db) is not None
    assert workspace_store.list_memberships(principal="eve", db_path=db) == []


def test_an_unknown_workspace_id_is_refused_like_another_one(
    db: Path, spaces: dict[str, str]
) -> None:
    key, _ = _key(db, "ml")

    _refused(_client(db).get("/v0/workspaces/nope", headers=_auth(key)))


def test_its_own_workspace_is_reachable(db: Path, spaces: dict[str, str]) -> None:
    key, _ = _key(db, "ml")

    response = _client(db).get(f"/v0/workspaces/{spaces['ml']}", headers=_auth(key))

    assert response.status_code == 200, response.text


def test_a_slug_that_names_two_workspaces_reaches_neither_by_id(
    db: Path, spaces: dict[str, str]
) -> None:
    """A binding is a slug, unique only within an org: it cannot say which is meant."""
    org = workspace_store.create_org("beta", "Beta", "t", db_path=db)
    twin = workspace_store.create_workspace(org["id"], "ml", "ML", "t", db_path=db)
    key, _ = _key(db, "ml")
    client = _client(db)

    for ws_id in (spaces["ml"], twin["id"]):
        _refused(client.get(f"/v0/workspaces/{ws_id}", headers=_auth(key)))


@pytest.mark.parametrize("workspace", [None, "other"])
def test_it_cannot_create_a_key_outside_its_workspace(
    db: Path, spaces: dict[str, str], workspace: str | None
) -> None:
    key, _ = _key(db, "ml")
    body: dict[str, object] = {"owner": "new", "roles": ["admin"]}
    if workspace is not None:
        body["workspace"] = workspace

    _refused(_client(db).post("/v0/api-keys", headers=_auth(key), json=body))

    assert [r["owner"] for r in api_keys.list_keys(db_path=db)] == ["svc"]


def test_it_can_create_a_key_bound_to_its_workspace(
    db: Path, spaces: dict[str, str]
) -> None:
    key, _ = _key(db, "ml")

    response = _client(db).post(
        "/v0/api-keys", headers=_auth(key), json={"owner": "new", "workspace": "ml"}
    )

    assert response.status_code == 201, response.text


@pytest.mark.parametrize("workspace", [None, "other"])
def test_it_cannot_rotate_a_key_outside_its_workspace(
    db: Path, spaces: dict[str, str], workspace: str | None
) -> None:
    key, _ = _key(db, "ml")
    _, target = _key(db, workspace)

    _refused(_client(db).post(f"/v0/api-keys/{target}/rotate", headers=_auth(key)))

    assert len(api_keys.list_keys(db_path=db)) == 2  # no successor


def test_it_can_rotate_a_key_of_its_workspace(db: Path, spaces: dict[str, str]) -> None:
    key, key_id = _key(db, "ml")

    response = _client(db).post(f"/v0/api-keys/{key_id}/rotate", headers=_auth(key))

    assert response.status_code == 201, response.text


def test_it_cannot_mint_a_service_account_token(
    db: Path, spaces: dict[str, str], tmp_path: Path
) -> None:
    """A service-account token carries no binding."""
    key, _ = _key(db, "ml")
    client = _client(db, offline_key=tmp_path / "keys" / "offline.pem")

    _refused(client.post("/v0/service-accounts", headers=_auth(key), json={"name": "bot"}))

    assert workspace_store.list_service_accounts(db_path=db) == []


def test_an_unbound_key_is_unaffected(db: Path, spaces: dict[str, str]) -> None:
    key, _ = _key(db, None)
    client = _client(db)

    assert client.get(f"/v0/workspaces/{spaces['other']}", headers=_auth(key)).status_code == 200
    created = client.post("/v0/api-keys", headers=_auth(key), json={"owner": "new"})
    assert created.status_code == 201, created.text


@pytest.mark.parametrize("workspace", ["", " "])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v0/version", None),
        ("GET", "/v0/usage", None),
        ("GET", "/v0/workspaces", None),
        ("GET", "/v0/capsules", None),
        ("POST", "/v0/api-keys", {"owner": "new"}),
    ],
)
def test_a_key_with_a_blank_workspace_is_not_an_unbound_key(
    db: Path, spaces: dict[str, str], workspace: str, method: str, path: str, body: object
) -> None:
    """An older release stored one for an unset variable. It names no workspace."""
    key, key_id = _key_with_stored_workspace(db, workspace)

    response = _client(db).request(method, path, headers=_auth(key), json=body)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "workspace_binding_invalid"
    assert [row["key_id"] for row in api_keys.list_keys(db_path=db)] == [key_id]


@pytest.mark.parametrize("workspace", ["", " ", "gone"])
def test_the_refusal_of_an_unknown_workspace_names_what_helps(
    db: Path, spaces: dict[str, str], workspace: str
) -> None:
    """A rotated key keeps the binding, so rotating is not the way out: a new key is."""
    key, key_id = _key_with_stored_workspace(db, workspace)
    client = _client(db)

    message = client.get("/v0/version", headers=_auth(key)).json()["error"]["message"]

    assert "create a new key" in message
    assert "or rotate" not in message and "rebind" not in message
    rotated, _ = api_keys.rotate_key(key_id, actor="t", db_path=db)
    assert client.get("/v0/version", headers=_auth(rotated)).status_code == 403
    new, _ = _key(db, "ml")
    assert client.get("/v0/version", headers=_auth(new)).status_code == 200


def test_the_refusal_of_a_slug_of_two_organizations_names_what_helps(
    db: Path, spaces: dict[str, str]
) -> None:
    """That workspace exists, and a new key for the same slug is refused again."""
    org = workspace_store.create_org("beta", "Beta", "t", db_path=db)
    workspace_store.create_workspace(org["id"], "ml", "ML", "t", db_path=db)
    key, _ = _key(db, "ml")
    client = _client(db)

    response = client.get("/v0/api-keys", headers=_auth(key))

    assert response.status_code == 403, response.text
    message = response.json()["error"]["message"]
    assert "more than one workspace" in message
    assert "a workspace that exists" not in message
    assert "a slug that no other organization uses" in message
    alone, _ = _key(db, "other")
    assert client.get("/v0/api-keys", headers=_auth(alone)).status_code == 200


def test_with_enforcement_off_a_key_with_a_blank_workspace_works_as_before(
    db: Path, spaces: dict[str, str]
) -> None:
    key, _ = _key_with_stored_workspace(db, "")

    response = _client(db, enforce=False).get("/v0/workspaces", headers=_auth(key))

    assert response.status_code == 200, response.text


def test_with_enforcement_off_the_binding_stays_attribution_only(
    db: Path, spaces: dict[str, str]
) -> None:
    key, _ = _key(db, "ml")
    client = _client(db, enforce=False)

    assert client.get(f"/v0/workspaces/{spaces['other']}", headers=_auth(key)).status_code == 200
    created = client.post("/v0/api-keys", headers=_auth(key), json={"owner": "new"})
    assert created.status_code == 201, created.text
