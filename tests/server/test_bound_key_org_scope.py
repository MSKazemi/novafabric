"""A workspace-bound API key is refused on organization-wide routes (ADR-0294 D2).

Routes that list or change organizations, workspaces, roles, service accounts or
signing keys have no workspace in their path, so the path check never saw them. A
bound key is refused there with ``workspace_binding_org_scope`` and nothing changes.
Usage reports are narrowed to the bound workspace instead. With enforcement off,
nothing here changes.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys, key_binding, rbac_store, usage, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ApiKeysConfig, RateLimitsConfig, ServerConfig  # noqa: E402
from novafabric.server.usage import Attribution  # noqa: E402

REFUSED = "workspace_binding_org_scope"
MISMATCH = "workspace_binding_mismatch"
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    key_binding._audit_window.clear()  # noqa: SLF001 — isolate the window per test


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture
def world(db: Path) -> dict[str, str]:
    """One org with two workspaces, a service account, a role and an offline token id."""
    org = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    ml = workspace_store.create_workspace(org["id"], "ml", "ml", "t", db_path=db)
    other = workspace_store.create_workspace(org["id"], "other", "other", "t", db_path=db)
    account = workspace_store.create_service_account("bot", "a bot", "t", db_path=db)
    rbac_store.assign_role("alice", "admin", "t", db_path=db)
    return {
        "org": org["id"], "ml": ml["id"], "other": other["id"],
        "account": account["id"], "token": "tok-1",
    }


def _client(db: Path, *, enforce: bool = True) -> TestClient:
    cfg = ServerConfig(
        db_path=str(db),
        api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
        rate_limits=RateLimitsConfig(enabled=False),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _key(db: Path, workspace: str | None) -> str:
    key, _ = api_keys.create_key("svc", ["admin"], actor="t", workspace=workspace, db_path=db)
    return key


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _state(db: Path, client: TestClient) -> dict[str, object]:
    """What the organization looks like, read with an unbound admin key."""
    headers = _auth(_key(db, None))
    return {
        "orgs": client.get("/v0/orgs", headers=headers).json(),
        "workspaces": client.get("/v0/workspaces", headers=headers).json(),
        "service_accounts": client.get("/v0/service-accounts", headers=headers).json(),
        "roles": client.get("/v0/admin/roles", headers=headers).json(),
    }


# (method, path, body, expected refusal code) for every organization-wide route.
ORG_ROUTES = [
    ("GET", "/v0/workspaces", None, REFUSED),
    ("POST", "/v0/workspaces", {"org_id": "{org}", "slug": "new", "name": "New"}, REFUSED),
    ("GET", "/v0/service-accounts", None, REFUSED),
    ("POST", "/v0/service-accounts/{account}/disable", None, REFUSED),
    # Creating a service account already refuses a bound key (its token carries no binding).
    ("POST", "/v0/service-accounts", {"name": "robot", "description": "x"}, MISMATCH),
    ("GET", "/v0/admin/roles", None, REFUSED),
    ("POST", "/v0/admin/roles", {"subject": "eve", "role": "admin"}, REFUSED),
    ("DELETE", "/v0/admin/roles/alice/admin", None, REFUSED),
    ("GET", "/v0/orgs", None, REFUSED),
    ("GET", "/v0/orgs/{org}", None, REFUSED),
    ("POST", "/v0/orgs", {"slug": "beta", "name": "Beta"}, REFUSED),
    ("DELETE", "/v0/orgs/{org}", None, REFUSED),
    ("POST", "/v0/admin/flush-jwks", None, REFUSED),
    ("POST", "/v0/admin/offline-tokens/{token}/revoke", {}, REFUSED),
]


@pytest.mark.parametrize(("method", "path", "body", "code"), ORG_ROUTES)
def test_a_bound_key_is_refused_on_every_organization_route(
    db: Path, world: dict[str, str], method: str, path: str, body: object, code: str
) -> None:
    client = _client(db)
    before = _state(db, client)
    bound = _key(db, "ml")

    response = client.request(
        method, path.format(**world), headers=_auth(bound), json=body
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == code
    assert _state(db, client) == before, "a refused request changed the organization"


def test_an_unbound_admin_key_still_answers_every_organization_route(
    db: Path, world: dict[str, str]
) -> None:
    client = _client(db)
    headers = _auth(_key(db, None))

    assert client.get("/v0/workspaces", headers=headers).status_code == 200
    assert client.get("/v0/orgs", headers=headers).status_code == 200
    assert client.get("/v0/service-accounts", headers=headers).status_code == 200
    assert client.get("/v0/admin/roles", headers=headers).status_code == 200


def test_with_enforcement_off_a_bound_key_is_not_refused_on_organization_routes(
    db: Path, world: dict[str, str]
) -> None:
    client = _client(db, enforce=False)
    headers = _auth(_key(db, "ml"))

    assert client.get("/v0/workspaces", headers=headers).status_code == 200
    assert client.get("/v0/orgs", headers=headers).status_code == 200
    assert client.get("/v0/service-accounts", headers=headers).status_code == 200


def _meter(db: Path, run_id: str, workspace: str) -> None:
    usage.record_capsule_upload(
        run_id=run_id, size_bytes=100,
        attribution=Attribution(workspace=workspace, org="acme", source="key"),
        actor="t", db_path=db, now=NOW,
    )


@pytest.fixture
def metered(db: Path, world: dict[str, str]) -> None:
    _meter(db, "r-ml", "ml")
    _meter(db, "r-other", "other")


def test_a_bound_key_sees_only_its_own_workspace_in_usage(
    db: Path, metered: None
) -> None:
    body = _client(db).get("/v0/usage", headers=_auth(_key(db, "ml"))).json()

    assert [w["workspace"] for w in body["workspaces"]] == ["ml"]
    assert "global" not in body, "a bound key must not see the organization-wide figures"


def test_a_bound_key_exports_only_its_own_workspace_usage(db: Path, metered: None) -> None:
    response = _client(db).get("/v0/usage/export", headers=_auth(_key(db, "ml")))

    assert response.status_code == 200, response.text
    assert "other" not in response.text
    assert "ml" in response.text


def test_an_unbound_admin_still_sees_every_workspace_in_usage(
    db: Path, metered: None
) -> None:
    body = _client(db).get("/v0/usage", headers=_auth(_key(db, None))).json()

    assert sorted(w["workspace"] for w in body["workspaces"]) == ["ml", "other"]


def _capsule(tmp_path: Path, run_id: str) -> Path:
    path = tmp_path / "capsules" / run_id
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {run_id}\n", encoding="utf-8")
    return path


DELETES = [
    ("DELETE", "/v0/capsules/r-ml", None),
    ("POST", "/v0/capsules/bulk-delete", {"run_ids": ["r-ml"]}),
    ("POST", "/v0/capsules/bulk-delete", {"run_ids": ["r-ml"], "dry_run": True}),
]


@pytest.mark.parametrize(("method", "path", "body"), DELETES)
def test_a_bound_key_cannot_delete_capsules(
    tmp_path: Path, db: Path, world: dict[str, str], method: str, path: str, body: object
) -> None:
    capsule = _capsule(tmp_path, "r-ml")
    client = _client(db)

    response = client.request(method, path, headers=_auth(_key(db, "ml")), json=body)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == REFUSED
    assert capsule.is_dir()


@pytest.mark.parametrize(("enforce", "workspace"), [(True, None), (False, "ml")])
def test_unbound_keys_and_enforcement_off_still_delete_capsules(
    tmp_path: Path, db: Path, world: dict[str, str], enforce: bool, workspace: str | None
) -> None:
    one, two = _capsule(tmp_path, "r-one"), _capsule(tmp_path, "r-two")
    client = _client(db, enforce=enforce)
    headers = _auth(_key(db, workspace))

    single = client.delete("/v0/capsules/r-one", headers=headers)
    bulk = client.post(
        "/v0/capsules/bulk-delete", headers=headers, json={"run_ids": ["r-two"]}
    )

    assert single.status_code == 200, single.text
    assert bulk.status_code == 200, bulk.text
    assert not one.exists() and not two.exists()


def test_refusals_of_different_operations_are_audited_separately(
    tmp_path: Path, db: Path, world: dict[str, str]
) -> None:
    client = _client(db)
    headers = _auth(_key(db, "ml"))

    client.get("/v0/orgs", headers=headers)
    client.get("/v0/workspaces", headers=headers)

    lines = (tmp_path / "dash.jsonl").read_text(encoding="utf-8").splitlines()
    refused = [r for r in map(json.loads, lines) if r["action"] == key_binding.AUDIT_ACTION]
    assert [r["args"]["source"] for r in refused] == ["list organizations", "list workspaces"]
