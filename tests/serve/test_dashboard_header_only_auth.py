"""The dashboard's ``fetch()`` requests authenticate with the header alone (issue #278).

The dashboard sends its token as ``Authorization: Bearer`` on every ``fetch()``
and no longer as ``?token=``. This pins the server side of that contract on the
routes the dashboard calls that way: a header and no query token is accepted,
the CORS preflight a cross-origin dev server sends for that header is allowed,
and responses keep ``Referrer-Policy: no-referrer``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "dashboard-header-only-token-278"
LOCAL = {"host": "127.0.0.1:4321"}
BEARER = {**LOCAL, "authorization": f"Bearer {TOKEN}"}

#: GET routes the dashboard calls with ``fetch()`` (request(), the run list's cost
#: column, the Home cost card, the compliance-export client, reports, saved views).
DASHBOARD_GETS = [
    "/api/runs",
    "/api/runs/cost-summary?run_ids=run-a",
    "/api/cost/report?days=7",
    "/api/compliance/export/kinds",
    "/api/reports/catalog",
    "/api/views",
]


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    store = tmp_path / "runs"
    store.mkdir()
    return TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))


#: Non-GET calls the dashboard makes with ``fetch()``: ``postJson()`` (saved views),
#: the evidence-cart export, ``deleteRequest()`` (saved views) and the
#: dashboard-document export. Each is (method, path, JSON body or None).
DASHBOARD_WRITES = [
    ("POST", "/api/views", {"name": "header-only-278", "overwrite": True}),
    ("POST", "/api/evidence/cart/export", {"items": [], "confirmed": True}),
    ("DELETE", "/api/views/no-such-view-278", None),
    ("GET", "/api/dashboards/no-such-dashboard-278/export", None),
]


def _assert_authenticated(response: object, label: str) -> None:
    status_code = response.status_code  # type: ignore[attr-defined]
    detail = (label, status_code, response.text[:200])  # type: ignore[attr-defined]
    # The credential is accepted (no 401/403) and the route answered without a
    # server error; a 404/409/422 for an absent object or an empty body is fine.
    assert status_code not in (401, 403), detail
    assert status_code < 500, detail
    assert "token=" not in str(response.request.url)  # type: ignore[attr-defined]


@pytest.mark.parametrize("path", DASHBOARD_GETS)
def test_header_alone_is_accepted(client: TestClient, path: str) -> None:
    _assert_authenticated(client.get(path, headers=BEARER), path)


@pytest.mark.parametrize(("method", "path", "body"), DASHBOARD_WRITES)
def test_header_alone_is_accepted_on_writes_and_exports(
    client: TestClient, method: str, path: str, body: dict[str, object] | None
) -> None:
    response = client.request(method, path, headers=BEARER, json=body)
    _assert_authenticated(response, f"{method} {path}")


@pytest.mark.parametrize(("method", "path", "body"), DASHBOARD_WRITES)
def test_writes_without_a_credential_are_refused(
    client: TestClient, method: str, path: str, body: dict[str, object] | None
) -> None:
    assert client.request(method, path, headers=LOCAL, json=body).status_code == 401


@pytest.mark.parametrize("path", DASHBOARD_GETS)
def test_no_credential_is_still_refused(client: TestClient, path: str) -> None:
    assert client.get(path, headers=LOCAL).status_code == 401


def test_wrong_header_is_refused_even_with_no_query(client: TestClient) -> None:
    response = client.get("/api/runs", headers={**LOCAL, "authorization": "Bearer nope"})
    assert response.status_code == 401


@pytest.fixture()
def dev_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cross-origin dashboards are opt-in (``test_dev_cors.py``); read at app creation."""
    monkeypatch.setenv("NOVAFABRIC_SERVE_DEV_CORS", "1")


@pytest.mark.parametrize(
    ("origin", "method", "path", "requested"),
    [
        ("http://localhost:4321", "GET", "/api/runs", "authorization"),
        ("http://127.0.0.1:4322", "GET", "/api/runs", "authorization"),
        # postJson(): a JSON POST asks for both headers in one preflight.
        ("http://localhost:4321", "POST", "/api/views", "authorization, content-type"),
        ("http://127.0.0.1:4322", "DELETE", "/api/views/v1", "authorization"),
    ],
)
def test_cors_preflight_allows_the_authorization_header(
    dev_cors: None, client: TestClient, origin: str, method: str, path: str, requested: str
) -> None:
    response = client.options(
        path,
        headers={
            **LOCAL,
            "origin": origin,
            "access-control-request-method": method,
            "access-control-request-headers": requested,
        },
    )
    assert response.status_code == 200, response.text
    allowed = {
        h.strip()
        for h in response.headers.get("access-control-allow-headers", "").lower().split(",")
    }
    # A literal "*" does not cover Authorization in the Fetch standard; it must be named.
    for header in (h.strip() for h in requested.split(",")):
        assert header in allowed, (header, allowed)
    assert method in response.headers.get("access-control-allow-methods", "")
    assert response.headers.get("access-control-allow-origin") == origin


def test_responses_send_no_referrer(client: TestClient) -> None:
    response = client.get("/api/runs", headers=BEARER)
    assert response.headers.get("referrer-policy") == "no-referrer"
