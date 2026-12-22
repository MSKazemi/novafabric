"""The bundled UI's HTML is revalidated on every load; its hashed files are not touched.

``index.html`` names the hashed chunks of one build. A browser that keeps an old copy after
the server is upgraded asks for chunks the new wheel no longer holds. The static mount sends
only validators (``ETag``, ``Last-Modified``), which leaves the freshness to the browser's
guess, so every HTML response says ``no-cache``: store it, but ask the server before use.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "static-html-test-token-0123456789"
HOST = {"host": "127.0.0.1:4321"}
PAGE = "<!doctype html><html><head><title>x</title></head><body>hello</body></html>"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    static = tmp_path / "static"
    for rel, text in {
        "index.html": PAGE,
        "404.html": PAGE.replace("hello", "missing"),
        "dashboard/index.html": PAGE,
        "topology/index.html": PAGE,
        "_astro/app.abc12345.js": "console.log(1)",
        "topology/assets/index-abc12345.js": "console.log(2)",
    }.items():
        (static / rel).parent.mkdir(parents=True, exist_ok=True)
        (static / rel).write_text(text)
    (tmp_path / "runs").mkdir()
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", static_dir=static)
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("path", ["/", "/dashboard/", "/dashboard", "/topology/", "/index.html"])
def test_every_html_page_is_revalidated(client: TestClient, path: str) -> None:
    res = client.get(path, headers=HOST)

    assert res.status_code == 200, (path, res.status_code)
    assert res.headers["content-type"].startswith("text/html")
    assert res.headers["cache-control"] == "no-cache"
    assert res.headers["etag"], "the validator the revalidation uses"


def test_the_not_found_page_is_revalidated_too(client: TestClient) -> None:
    res = client.get("/no/such/page", headers=HOST)

    assert res.status_code == 404
    assert res.headers["cache-control"] == "no-cache"


def test_a_conditional_request_costs_no_body(client: TestClient) -> None:
    first = client.get("/", headers=HOST)
    again = client.get("/", headers={**HOST, "if-none-match": first.headers["etag"]})

    assert again.status_code == 304


@pytest.mark.parametrize("path", ["/_astro/app.abc12345.js", "/topology/assets/index-abc12345.js"])
def test_hashed_files_are_left_alone(client: TestClient, path: str) -> None:
    res = client.get(path, headers=HOST)

    assert res.status_code == 200
    assert "cache-control" not in res.headers


def test_a_route_that_sets_its_own_value_keeps_it(client: TestClient) -> None:
    """The event streams say ``no-cache`` themselves; JSON answers get nothing added."""
    res = client.get("/api/health", headers=HOST)

    assert res.headers["content-type"].startswith("application/json")
    assert "cache-control" not in res.headers
