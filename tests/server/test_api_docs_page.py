"""``nova server`` ``/docs`` runs no script and loads nothing from another host.

FastAPI's built-in Swagger UI and ReDoc load their script from a CDN, so neither is
mounted; ``/docs`` is a page that links to the OpenAPI document, which stays served.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

CSP = "Content-Security-Policy"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(ServerConfig()))


def test_the_docs_page_loads_nothing_and_runs_no_script(client: TestClient) -> None:
    res = client.get("/docs")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    text = res.text.lower()
    assert "<script" not in text
    assert "src=" not in text
    assert "http:" not in text and "https:" not in text
    # One relative link, so the page also works behind a path prefix.
    assert re.findall(r'href="([^"]*)"', res.text) == ["openapi.json"]
    assert "script-src 'none'" in res.headers[CSP]
    assert "default-src 'none'" in res.headers[CSP]
    assert "frame-ancestors 'none'" in res.headers[CSP]


def test_no_cdn_docs_page_is_mounted(client: TestClient) -> None:
    app = client.app
    assert app.docs_url is None  # type: ignore[attr-defined]
    assert app.redoc_url is None  # type: ignore[attr-defined]
    for path in ("/docs/oauth2-redirect", "/redoc"):
        assert client.get(path).status_code == 404, path


def test_the_openapi_document_is_still_served(client: TestClient) -> None:
    res = client.get("/openapi.json")
    assert res.status_code == 200
    assert res.json()["openapi"].startswith("3.")
    assert "/docs" not in res.json()["paths"]
