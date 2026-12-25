"""Every server route has a workspace-binding decision, and no decision means refused.

ADR-0294 D2, enforcement on. ``EXPECTED_*`` below is this test's own statement of
what a bound API key may call: a new route, or a changed decision, has to be made
here and in ``server.key_binding`` on purpose.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.routing import iter_route_contexts  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._route_params import plain_template  # noqa: E402
from novafabric.serve.admission import dependency_calls  # noqa: E402
from novafabric.server import api_keys, key_binding, webhooks, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import verify_token  # noqa: E402
from novafabric.server.config import ApiKeysConfig, ServerConfig  # noqa: E402
from novafabric.server.rbac import Role, require_role  # noqa: E402

ORG_SCOPE = "workspace_binding_org_scope"
MISMATCH = "workspace_binding_mismatch"
INVALID = "workspace_binding_invalid"

#: What a bound key may still call. Everything else that takes a key is refused.
EXPECTED_REACHABLE = {
    ("GET", "/v0/version"),
    ("POST", "/v0/capsules"),
    ("GET", "/v0/usage"),
    ("GET", "/v0/usage/export"),
    ("GET", "/v0/api-keys"),
    ("POST", "/v0/api-keys"),
    ("DELETE", "/v0/api-keys/{key_id}"),
    ("POST", "/v0/api-keys/{key_id}/rotate"),
    ("GET", "/v0/webhooks"),
    ("POST", "/v0/webhooks"),
    ("GET", "/v0/webhooks/{hook_id}"),
    ("PATCH", "/v0/webhooks/{hook_id}"),
    ("DELETE", "/v0/webhooks/{hook_id}"),
    ("POST", "/v0/webhooks/{hook_id}/ping"),
    ("GET", "/v0/webhooks/{hook_id}/deliveries"),
    ("POST", "/v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver"),
    ("GET", "/v0/workspaces/{ws_id}"),
    ("DELETE", "/v0/workspaces/{ws_id}/memberships/{principal}/{role}"),
}
#: Reaches the route, which refuses: a service-account token carries no binding.
EXPECTED_REFUSED_BY_ROUTE = {("POST", "/v0/service-accounts"): MISMATCH}

#: Routes that never take an API key: public, demo-only, SAML, or the SCIM token.
NO_API_KEY_ROUTES = {
    ("GET", "/openapi.json"),
    ("HEAD", "/openapi.json"),
    ("GET", "/docs"),
    ("GET", "/health"),
    ("GET", "/livez"),
    ("GET", "/readyz"),
    ("GET", "/.well-known/mcp.json"),
    ("POST", "/v0/auth/device/code"),
    ("POST", "/v0/auth/token"),
    ("POST", "/v0/auth/approve"),
    ("GET", "/v0/auth/saml/metadata"),
    ("GET", "/v0/auth/saml/login"),
    ("POST", "/v0/auth/saml/acs"),
}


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
def spaces(db: Path) -> dict[str, str]:
    """Two workspaces of one org: slug -> id."""
    org = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    return {
        slug: workspace_store.create_workspace(org["id"], slug, slug, "t", db_path=db)["id"]
        for slug in ("ml", "other")
    }


def _app(db: Path, *, enforce: bool = True) -> FastAPI:
    return create_app(
        ServerConfig(
            db_path=str(db),
            demo_device_grant=True,  # mounts every optional router
            api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
        )
    )


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


def _auth(db: Path, workspace: str | None) -> dict[str, str]:
    key, _ = api_keys.create_key(
        "svc", ["admin", "auditor"], actor="t", workspace=workspace, db_path=db
    )
    return {"Authorization": f"Bearer {key}"}


def _routes(app: FastAPI) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """``(routes that take an API key, the others)`` as ``(method, template)``."""
    with_key: set[tuple[str, str]] = set()
    without: set[tuple[str, str]] = set()
    for route in iter_route_contexts(app.router.routes):
        original = getattr(route, "original_route", route)
        path = plain_template(getattr(route, "path", None) or original.path)
        dependant = getattr(route, "dependant", None)
        takes_key = dependant is not None and verify_token in dependency_calls(dependant)
        for method in getattr(route, "methods", None) or original.methods:
            if path.startswith("/scim/v2/"):
                assert not takes_key, f"{path} takes a key: give it a binding decision"
                continue
            (with_key if takes_key else without).add((method, path))
    return with_key, without


def _fill(path: str, ws_id: str) -> str:
    return re.sub(r"{(\w+)}", lambda m: ws_id if m[1] == "ws_id" else "x", path)


def _code(response: Any) -> str | None:
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return None


def test_every_route_that_takes_an_api_key_has_a_binding_decision(db: Path) -> None:
    with_key, _ = _routes(_app(db))
    decided = set(key_binding.ROUTE_BINDING)

    assert with_key - decided == set(), "new route: add it to key_binding.ROUTE_BINDING"
    assert decided - with_key == set(), "stale entry: the route no longer exists"


def test_the_routes_that_take_no_api_key_are_the_known_ones(db: Path) -> None:
    _, without = _routes(_app(db))

    assert without == NO_API_KEY_ROUTES


def test_a_bound_key_reaches_only_the_routes_decided_for_it(
    db: Path, spaces: dict[str, str]
) -> None:
    app = _app(db)
    client, headers = _client(app), _auth(db, "ml")
    wrong: list[str] = []

    for method, path in sorted(_routes(app)[0]):
        response = client.request(
            method,
            _fill(path, spaces["ml"]),
            headers=headers,
            json=None if method == "GET" else {},
        )
        code = _code(response)
        if (method, path) in EXPECTED_REACHABLE:
            ok = code not in (ORG_SCOPE, MISMATCH, INVALID)
        else:
            expected = EXPECTED_REFUSED_BY_ROUTE.get((method, path), ORG_SCOPE)
            # A route that validates its body first never gets as far as its own check.
            ok = code == expected or (
                (method, path) in EXPECTED_REFUSED_BY_ROUTE and response.status_code == 422
            )
        if not ok:
            wrong.append(f"{method} {path} -> {response.status_code} {code}")

    assert wrong == []


@pytest.mark.parametrize(("enforce", "workspace"), [(True, None), (False, "ml")])
def test_unbound_keys_and_enforcement_off_are_never_refused_for_binding(
    db: Path, spaces: dict[str, str], enforce: bool, workspace: str | None
) -> None:
    app = _app(db, enforce=enforce)
    client, headers = _client(app), _auth(db, workspace)

    for method, path in sorted(_routes(app)[0]):
        response = client.request(
            method,
            _fill(path, spaces["other"]),
            headers=headers,
            json=None if method == "GET" else {},
        )
        assert _code(response) not in (ORG_SCOPE, MISMATCH, INVALID), f"{method} {path}"


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_route_nobody_decided_about_is_refused(
    db: Path, spaces: dict[str, str], method: str
) -> None:
    app = _app(db)

    async def handler() -> dict[str, bool]:
        return {"ok": True}

    app.add_api_route(
        "/v0/something-new",
        handler,
        methods=[method],
        dependencies=[Depends(require_role(Role.reader))],
    )
    client = _client(app)

    bound = client.request(method, "/v0/something-new", headers=_auth(db, "ml"))
    unbound = client.request(method, "/v0/something-new", headers=_auth(db, None))

    assert (bound.status_code, _code(bound)) == (403, ORG_SCOPE)
    assert unbound.status_code == 200


def test_a_bound_key_cannot_delete_its_workspace(db: Path, spaces: dict[str, str]) -> None:
    response = _client(_app(db)).delete(
        f"/v0/workspaces/{spaces['ml']}", headers=_auth(db, "ml")
    )

    assert (response.status_code, _code(response)) == (403, ORG_SCOPE)
    assert workspace_store.get_workspace(spaces["ml"], db_path=db) is not None


def test_a_bound_key_cannot_grant_a_membership(db: Path, spaces: dict[str, str]) -> None:
    """A membership gives its principal read and write on routes that name no workspace."""
    response = _client(_app(db)).post(
        f"/v0/workspaces/{spaces['ml']}/memberships",
        headers=_auth(db, "ml"),
        json={"principal": "eve", "role": "writer"},
    )

    assert (response.status_code, _code(response)) == (403, ORG_SCOPE)
    assert workspace_store.list_memberships(principal="eve", db_path=db) == []


@pytest.mark.parametrize("principal", ["eve", "team/eve"])
def test_a_bound_key_can_revoke_a_membership_of_its_workspace(
    db: Path, spaces: dict[str, str], principal: str
) -> None:
    workspace_store.add_membership(principal, "workspace", spaces["ml"], "writer", "t", db_path=db)

    response = _client(_app(db)).delete(
        f"/v0/workspaces/{spaces['ml']}/memberships/{quote(principal, safe='')}/writer",
        headers=_auth(db, "ml"),
    )

    assert response.status_code == 200, response.text
    assert workspace_store.list_memberships(principal=principal, db_path=db) == []


@pytest.mark.parametrize(
    "path", ["/v0/api-keys", "/v0/webhooks", "/v0/usage", "/v0/usage/export"]
)
def test_a_slug_that_names_two_workspaces_selects_neither(
    db: Path, spaces: dict[str, str], path: str
) -> None:
    """Keys, hooks and usage record a slug only: two organizations' rows look alike."""
    org = workspace_store.create_org("beta", "Beta", "t", db_path=db)
    workspace_store.create_workspace(org["id"], "ml", "ML", "t", db_path=db)
    webhooks.create_webhook(
        "https://hooks.example.com/beta", actor="t", workspace="ml", db_path=db
    )

    response = _client(_app(db)).get(path, headers=_auth(db, "ml"))

    assert (response.status_code, _code(response)) == (403, INVALID)
    assert "hooks.example.com" not in response.text
