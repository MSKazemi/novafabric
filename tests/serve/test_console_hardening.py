"""What ``nova serve`` tells and allows a caller it cannot trust (console hardening)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "console-token-0123456789abcdefABCDEF"
HOST = {"host": "127.0.0.1:4321"}
AUTH = {**HOST, "Authorization": f"Bearer {TOKEN}"}
DETAIL = {"db_path", "keystore_ok", "opa_available", "novaseal_configured", "backend_type"}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    for name in ("NOVA_OIDC_ISSUER", "NOVA_OIDC_CLIENT_ID", "NOVAFABRIC_SERVE_ALLOWED_HOSTS"):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path: Path, **kwargs: object) -> TestClient:
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "registry.db", **kwargs)  # type: ignore[arg-type]
    return TestClient(app)


def _issued(scope: str) -> dict[str, str]:
    secret = f"issued-{scope}-token-abcdefghijklmnop"
    token_store.issue(f"test-{scope}", secret, scope)
    return {**HOST, "Authorization": f"Bearer {secret}"}


# ---------- health and the API document ----------


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic abc", "Bearer "])
def test_anonymous_health_is_ok_and_version_only(
    tmp_path: Path, authorization: str | None
) -> None:
    headers = dict(HOST)
    if authorization is not None:
        headers["Authorization"] = authorization
    response = _client(tmp_path, loopback_bind=True).get("/api/health", headers=headers)
    assert response.status_code == 200
    assert set(response.json()) == {"ok", "version"}


def test_health_detail_needs_a_credential_that_can_read(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for headers in (AUTH, _issued("read")):
        assert DETAIL <= set(client.get("/api/health", headers=headers).json())


def test_health_detail_reaches_a_browser_session(tmp_path: Path) -> None:
    client = _client(tmp_path)
    page = {**HOST, "X-Nova-Session": "open", "Sec-Fetch-Site": "same-origin"}
    opened = client.post(
        "/api/session", headers={**page, "Authorization": f"Bearer {TOKEN}"}, json={}
    )
    page["X-Nova-Session"] = opened.json()["page_key"]
    assert DETAIL <= set(client.get("/api/health", headers=page).json())


@pytest.mark.parametrize(
    "shared", [{}, {"loopback_bind": True, "allowed_hosts": ["nova.example.org"]}]
)
def test_openapi_needs_a_credential_on_a_shared_server(
    tmp_path: Path, shared: dict[str, object]
) -> None:
    client = _client(tmp_path, **shared)
    refused = client.get("/api/openapi.json", headers=HOST)
    assert refused.status_code == 401
    assert "paths" not in refused.json()
    assert client.head("/api/openapi.json", headers=HOST).status_code == 401
    for headers in (AUTH, _issued("read")):
        assert "paths" in client.get("/api/openapi.json", headers=headers).json()


def test_openapi_stays_open_on_a_local_server(tmp_path: Path) -> None:
    client = _client(tmp_path, loopback_bind=True)
    assert client.get("/api/openapi.json", headers=HOST).status_code == 200


# ---------- Strict-Transport-Security ----------


@pytest.mark.parametrize(
    ("url", "sent"),
    [
        ("https://nova.example.org:4321", True),
        ("https://127.0.0.1:4321", False),
        ("https://localhost", False),
        ("https://[::1]:4321", False),
        ("http://nova.example.org:4321", False),
    ],
)
def test_hsts_only_over_tls_to_a_name_that_is_not_loopback(
    tmp_path: Path, url: str, sent: bool
) -> None:
    client = _client(tmp_path, allowed_hosts=["nova.example.org"])
    client.base_url = url  # type: ignore[assignment]
    host = url.split("://", 1)[1]
    for path in ("/api/health", "/no/such/page"):
        response = client.get(path, headers={"host": host})
        assert response.status_code in (200, 404)
        expected = "max-age=31536000" if sent else None
        assert response.headers.get("strict-transport-security") == expected
