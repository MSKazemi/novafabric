"""What a browser may keep from ``nova serve``, and the headers on its outermost refusal.

A cached answer is chosen by URL and the request headers ``Vary`` names, so a read whose
answer depends on the credential must name the headers that carry one. A credentialed answer
with no cache policy of its own is not stored at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import SECURITY_HEADERS, create_app  # noqa: E402

TOKEN = "cache-headers-test-token-0123456789"
HOST = {"host": "127.0.0.1:4321"}
AUTH = {**HOST, "Authorization": f"Bearer {TOKEN}"}
OWN_PAGE = {**HOST, "sec-fetch-site": "same-origin"}

#: Reads that go through ``conditional_json`` (ETag and a freshness lifetime).
CONDITIONAL_READS = ["/api/stats", "/api/runs", "/api/alerts/recent", "/api/incidents"]
#: Credentialed reads that set no cache policy of their own.
UNCACHED_READS = ["/api/admin/tokens", "/api/audit"]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    (tmp_path / "runs").mkdir()
    return TestClient(
        create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    )


def _vary(value: str) -> set[str]:
    return {part.strip().lower() for part in value.split(",")}


def _session(client: TestClient) -> dict[str, str]:
    """Headers of a signed-in dashboard page; the cookie stays in *client*."""
    opened = client.post("/api/session", json={}, headers={**AUTH, **OWN_PAGE, "x-nova-session": "new"})
    assert opened.status_code == 200
    return {**OWN_PAGE, "x-nova-session": opened.json()["page_key"]}


@pytest.mark.parametrize("path", CONDITIONAL_READS)
def test_a_cached_read_is_keyed_on_the_credential(client: TestClient, path: str) -> None:
    first = client.get(path, headers=AUTH)
    assert first.status_code == 200
    assert {"authorization", "x-nova-session"} <= _vary(first.headers["vary"])

    again = client.get(path, headers={**AUTH, "if-none-match": first.headers["etag"]})
    if again.status_code == 304:
        assert {"authorization", "x-nova-session"} <= _vary(again.headers["vary"])


@pytest.mark.parametrize("path", UNCACHED_READS)
def test_a_credentialed_answer_without_a_policy_is_not_stored(
    client: TestClient, path: str
) -> None:
    res = client.get(path, headers=AUTH)

    assert res.status_code == 200
    assert res.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("path", UNCACHED_READS)
def test_the_same_holds_for_a_cookie_session(client: TestClient, path: str) -> None:
    res = client.get(path, headers=_session(client))

    assert res.status_code == 200
    assert res.headers["cache-control"] == "private, no-store"


def test_a_route_with_its_own_policy_keeps_it(client: TestClient) -> None:
    assert client.get("/api/runs", headers=AUTH).headers["cache-control"].startswith(
        "private, max-age="
    )


@pytest.mark.parametrize("path", ["/api/runs", "/api/runs/stream"])
def test_the_refused_query_token_answer_carries_the_security_headers(
    client: TestClient, path: str
) -> None:
    res = client.get(f"{path}?token={TOKEN}", headers=HOST)

    assert res.status_code == 401
    assert "token=" in res.json()["detail"]  # the refusal for a query token, not another 401
    for name, value in SECURITY_HEADERS.items():
        if name != "Content-Security-Policy":
            assert res.headers[name] == value, name
    assert "script-src 'self'" in res.headers["Content-Security-Policy"]
