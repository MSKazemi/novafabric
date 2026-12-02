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


@pytest.mark.parametrize("path", DASHBOARD_GETS)
def test_header_alone_is_accepted(client: TestClient, path: str) -> None:
    response = client.get(path, headers=BEARER)
    # Some routes answer 503/422 without an optional backend; none may refuse the credential.
    assert response.status_code not in (401, 403), (path, response.status_code, response.text[:200])
    assert "token=" not in str(response.request.url)


@pytest.mark.parametrize("path", DASHBOARD_GETS)
def test_no_credential_is_still_refused(client: TestClient, path: str) -> None:
    assert client.get(path, headers=LOCAL).status_code == 401


def test_wrong_header_is_refused_even_with_no_query(client: TestClient) -> None:
    response = client.get("/api/runs", headers={**LOCAL, "authorization": "Bearer nope"})
    assert response.status_code == 401


@pytest.mark.parametrize("origin", ["http://localhost:4321", "http://127.0.0.1:4322"])
def test_cors_preflight_allows_the_authorization_header(client: TestClient, origin: str) -> None:
    response = client.options(
        "/api/runs",
        headers={
            **LOCAL,
            "origin": origin,
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization",
        },
    )
    assert response.status_code == 200, response.text
    allowed = response.headers.get("access-control-allow-headers", "").lower()
    # A literal "*" does not cover Authorization in the Fetch standard; it must be named.
    assert "authorization" in allowed
    assert response.headers.get("access-control-allow-origin") == origin


def test_responses_send_no_referrer(client: TestClient) -> None:
    response = client.get("/api/runs", headers=BEARER)
    assert response.headers.get("referrer-policy") == "no-referrer"
