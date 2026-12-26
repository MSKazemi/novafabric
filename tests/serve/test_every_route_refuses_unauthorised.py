"""Every HTTP route ``nova serve`` mounts refuses a caller who may not use it.

The app-level scope check stands aside for a request with no recognised credential
and leaves the 401 to the route's own dependency (ADR-0228). A new route that
declares none would answer anyone, and classifying it does not catch that. So each
route is asked, one by one, as ``nova serve --topology --console-read`` builds it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import ROUTE_SCOPES, Scope, satisfies  # noqa: E402
from novafabric.serve.browser_session import cookie_name  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402

TOKEN = "route-sweep-token-0123456789abcdef"
ORIGIN = "http://127.0.0.1:4321"

#: What answers without a credential. A route joins this list by a decision, not by
#: leaving out a dependency.
PUBLIC = {
    ("GET", "/"),
    ("GET", "/api/docs"),
    ("GET", "/api/health"),
    ("GET", "/api/openapi.json"),  # a shared server asks for a credential (OpenAPIGuard)
    ("POST", "/api/session"),  # checks the ticket or token it is given
    ("DELETE", "/api/session"),  # checks the page key
    ("GET", "/livez"),
    ("GET", "/readyz"),
}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from novafabric.cli.serve import _build_tv5_router

    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "runs").mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    tv5_router, _pipe = _build_tv5_router(TOKEN)
    return create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "r.db",
        static_dir=None,
        topology_enabled=True,
        console_read_enabled=True,
        extra_routers=[tv5_router],
    )


def _client(app: FastAPI) -> TestClient:
    return TestClient(
        app, base_url=ORIGIN, raise_server_exceptions=False, follow_redirects=False
    )


def _protected(app: FastAPI) -> list[tuple[str, str]]:
    routes = sorted(
        (method, route.path)
        for route in iter_routes(app)
        for method in route.methods - {"HEAD", "OPTIONS"}
        if (method, route.path) not in PUBLIC
    )
    # A walk that stops finding routes would let every check below pass.
    assert len(routes) > 250
    assert ("GET", "/api/tv5/live") in routes
    return routes


def _url(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def _answers(
    client: TestClient, routes: list[tuple[str, str]], headers: dict[str, str]
) -> list[tuple[str, str, int]]:
    out = []
    for method, path in routes:
        body = None if method in ("GET", "DELETE") else {}
        status = client.request(method, _url(path), headers=headers, json=body).status_code
        out.append((method, path, status))
    return out


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_the_public_routes_are_these() -> None:
    assert {pair for pair, scope in ROUTE_SCOPES.items() if scope is Scope.public} == PUBLIC


@pytest.mark.parametrize("credential", ["none", "unknown", "revoked"])
def test_every_route_answers_401_without_a_live_credential(
    app: FastAPI, tmp_path: Path, credential: str
) -> None:
    headers: dict[str, str] = {}
    if credential == "unknown":
        headers["Authorization"] = "Bearer not-a-token-0123456789abcdef"
    elif credential == "revoked":
        secret = "revoked-" + "a" * 32
        record = token_store.issue("t", secret, scope="admin")
        assert token_store.revoke(record["fingerprint"])
        headers["Authorization"] = f"Bearer {secret}"
    client = _client(app)
    routes = _protected(app)
    client.get("/api/health")
    before = _files(tmp_path)

    wrong = [a for a in _answers(client, routes, headers) if a[2] != 401]

    assert wrong == []
    assert _files(tmp_path) == before


@pytest.mark.parametrize("held", [Scope.read, Scope.operate, Scope.audit])
def test_every_route_above_a_tokens_scope_answers_403(app: FastAPI, held: Scope) -> None:
    secret = f"{held.value}-" + "b" * 32
    token_store.issue("t", secret, scope=held.value)
    above = [r for r in _protected(app) if not satisfies(held, ROUTE_SCOPES[r])]
    assert above

    answers = _answers(_client(app), above, {"Authorization": f"Bearer {secret}"})

    assert [a for a in answers if a[2] != 403] == []


@pytest.mark.parametrize(
    "sent",
    [
        pytest.param({"Sec-Fetch-Site": "cross-site"}, id="another-site"),
        # Another port of this host: same site, so the browser sends the cookie.
        pytest.param({"Sec-Fetch-Site": "same-site"}, id="another-port"),
        pytest.param({"Origin": "http://127.0.0.1:8000"}, id="no-fetch-metadata"),
        # What a plain form can send: the cookie, and no header of its own choosing.
        pytest.param({"X-Nova-Session": ""}, id="no-page-key"),
    ],
)
def test_the_session_cookie_opens_no_route_to_another_origin(
    app: FastAPI, tmp_path: Path, sent: dict[str, str]
) -> None:
    client = _client(app)
    session_id, page_key = app.state.browser_sessions.open(TOKEN)
    name = cookie_name({"host": "127.0.0.1:4321"})
    own = {"Cookie": f"{name}={session_id}", "X-Nova-Session": page_key}
    # The control: from the dashboard's own page the same cookie and key read.
    assert client.get("/api/runs", headers={**own, "Sec-Fetch-Site": "same-origin"}).is_success
    headers = {**own, **sent}
    if headers["X-Nova-Session"] == "":
        del headers["X-Nova-Session"]
    before = _files(tmp_path)

    wrong = [a for a in _answers(client, _protected(app), headers) if a[2] != 401]

    assert wrong == []
    assert _files(tmp_path) == before
