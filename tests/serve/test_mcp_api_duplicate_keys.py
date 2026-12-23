"""``/api/mcp/*`` refuses a body that repeats a key, as ``nova mcp scan`` does."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-mcp-dupkeys"
HEADERS = {
    "host": "127.0.0.1:4321",
    "authorization": f"Bearer {TOKEN}",
    "content-type": "application/json",
}
ROUTES = ("/api/mcp/scan", "/api/mcp/risk-report")
TOOL = '{"name": "t", "description": "Reads a file."}'
CLEAN = '{"manifest": {"tools": [' + TOOL + "]}}"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        capsule_dir=tmp_path / "runs",
        token=TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "body",
    [
        '{"manifest": {"tools": [' + TOOL + '], "tools": []}}',
        '{"manifest": {"tools": [{"name": "t", "description": "x", "description": "y"}]}}',
        '{"manifest": {"tools": [' + TOOL + ']}, "manifest": {"tools": []}}',
        # The same key written with an escape is still the same key.
        '{"manifest": {"tools": [' + TOOL + '], "tool\\u0073": []}}',
    ],
    ids=["tools", "nested", "wrapper", "escaped"],
)
def test_repeated_key_is_refused(client: TestClient, route: str, body: str) -> None:
    r = client.post(route, headers=HEADERS, content=body)
    assert r.status_code == 422, r.text
    assert "appears twice" in r.json()["detail"]


@pytest.mark.parametrize("route", ROUTES)
def test_manifest_without_repeats_is_scanned(client: TestClient, route: str) -> None:
    r = client.post(route, headers=HEADERS, content=CLEAN)
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is not False


@pytest.mark.parametrize("route", ROUTES)
def test_too_deep_body_is_still_refused(client: TestClient, route: str) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    r = client.post(route, headers=HEADERS, content='{"manifest": {"tools": ' + deep + "}}")
    assert 400 <= r.status_code < 500, r.text


@pytest.mark.parametrize("route", ROUTES)
def test_token_is_checked_before_the_body(client: TestClient, route: str) -> None:
    headers = {k: v for k, v in HEADERS.items() if k != "authorization"}
    r = client.post(route, headers=headers, content='{"manifest": {}, "manifest": {}}')
    assert r.status_code == 401, r.text
