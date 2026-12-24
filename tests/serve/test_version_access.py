"""``GET /api/version`` ``access``: which writes this request's credential does not hold.

The dashboard disables a control from this block, so it must say what the
authorization dependency would do: same table, same rule, and nothing claimed
when no credential was admitted. It never replaces the server's own check.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import ROUTE_SCOPES, Scope  # noqa: E402
from novafabric.serve.routers.version_contract import (  # noqa: E402
    build_version_contract_router,
)

REPO = Path(__file__).resolve().parents[2]
FEATURE_GATE_TS = REPO / "ui" / "dashboard" / "src" / "lib" / "featureGate.ts"

SERVER_TOKEN = "version-access-" + "server-token-0123456789"
HOST = {"host": "127.0.0.1:4321"}

TRANSITION = "POST /api/incidents/{incident_id}/transition"
JWKS_FLUSH = "POST /api/admin/flush-jwks-cache"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home"
    (home / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".novafabric"))
    monkeypatch.setenv(
        "NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / ".novafabric" / "audit.jsonl")
    )
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(
        token=SERVER_TOKEN,
        capsule_dir=capsules,
        db_path=tmp_path / "registry.db",
        static_mounted_by_caller=True,
    )
    with TestClient(app) as c:
        yield c


def _headers(scope: str) -> dict[str, str]:
    secret = f"issued-{scope}-" + "version-access-token-abcdefgh"
    token_store.issue(f"test-{scope}", secret, scope)
    return {**HOST, "Authorization": f"Bearer {secret}"}


def _access(client: TestClient, headers: dict[str, str]) -> dict[str, object]:
    r = client.get("/api/version", headers=headers)
    assert r.status_code == 200, r.text
    access = r.json()["access"]
    assert isinstance(access, dict)
    return access


def test_the_server_token_is_refused_nothing(client: TestClient) -> None:
    access = _access(client, {**HOST, "Authorization": f"Bearer {SERVER_TOKEN}"})
    assert access == {"held_scope": "admin", "refused": {}}


def test_a_read_credential_is_told_the_scope_each_write_needs(client: TestClient) -> None:
    access = _access(client, _headers("read"))
    refused = access["refused"]
    assert isinstance(refused, dict)
    assert access["held_scope"] == "read"
    assert refused[TRANSITION] == "operate"
    assert refused[JWKS_FLUSH] == "admin"
    assert not [route for route in refused if route.startswith(("GET ", "HEAD ", "OPTIONS "))]


def test_an_operate_credential_keeps_the_operate_writes(client: TestClient) -> None:
    refused = _access(client, _headers("operate"))["refused"]
    assert isinstance(refused, dict)
    assert TRANSITION not in refused
    assert refused[JWKS_FLUSH] == "admin"


def test_an_audit_credential_does_not_hold_operate(client: TestClient) -> None:
    refused = _access(client, _headers("audit"))["refused"]
    assert isinstance(refused, dict)
    assert refused[TRANSITION] == "operate"


def test_what_is_reported_is_what_the_server_does(client: TestClient) -> None:
    headers = _headers("read")
    assert JWKS_FLUSH in _access(client, headers)["refused"]  # type: ignore[operator]
    assert client.post("/api/admin/flush-jwks-cache", headers=headers).status_code == 403
    transition = client.post(
        "/api/incidents/inc-000000000000/transition",
        headers=headers,
        json={"to_status": "reported"},
    )
    assert transition.status_code == 403


def test_nothing_is_claimed_when_no_credential_was_recorded() -> None:
    app = FastAPI()
    app.include_router(
        build_version_contract_router(
            lambda: None, package_version=lambda: "1.2.3", build_sha=lambda: "abc1234"
        )
    )
    with TestClient(app) as c:
        assert "access" not in c.get("/api/version").json()


def test_every_route_a_dashboard_control_names_is_in_the_scope_table() -> None:
    # A misspelt route never matches the server's answer: the control would stay
    # enabled for a credential that cannot use it, with nothing to show the mistake.
    text = FEATURE_GATE_TS.read_text(encoding="utf-8")
    routes = re.findall(r"\broute: '([A-Z]+) ([^']+)'", text)
    assert ("POST", "/api/incidents/{incident_id}/transition") in routes
    unknown = [pair for pair in routes if pair not in ROUTE_SCOPES]
    assert not unknown, f"featureGate.ts names routes the scope table lacks: {unknown}"
    readable = [pair for pair in routes if ROUTE_SCOPES[pair] is Scope.read]
    assert not readable, f"a read-scoped route needs no scope gate: {readable}"
