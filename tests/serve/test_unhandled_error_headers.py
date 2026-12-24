"""The 500 of an unhandled exception: the headers of any other answer, and no error text.

Starlette answers it outside every middleware of the app, so both servers give the app a
handler for it (``install_security_headers``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app as serve_app  # noqa: E402
from novafabric.server.app import create_app as server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TOKEN = "unhandled-error-test-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
)
#: Text that only the exception holds.
SECRET = "/srv/private-store/registry.db"
#: A path each server knows: ``nova serve`` refuses one that has no declared scope.
PATHS = {"serve": "/api/runs", "server": "/v0/assets"}
#: ``nova serve`` has handlers for the last two that pass on what they do not know.
ERRORS = (RuntimeError(SECRET), sqlite3.OperationalError(SECRET), OSError(5, SECRET))


def _app(kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    if kind == "server":
        return server_app(ServerConfig(local_token=TOKEN))
    runs = tmp_path / "runs"
    runs.mkdir()
    return serve_app(token=TOKEN, capsule_dir=runs, static_dir=None)


def _client(app: FastAPI, path: str, error: Exception) -> TestClient:
    """A client of *app* in which ``GET path`` raises *error*."""

    async def broken() -> None:
        raise error

    app.add_api_route(path, broken)
    app.router.routes.insert(0, app.router.routes.pop())  # ahead of the real route
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("kind", ["serve", "server"])
def test_an_unhandled_error_carries_the_headers_and_no_error_text(
    kind: str, error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(_app(kind, tmp_path, monkeypatch), PATHS[kind], error)

    res = client.get(PATHS[kind], headers=AUTH)
    normal = client.get("/no/such/route", headers=AUTH)

    assert res.status_code == 500
    assert res.text == "Internal Server Error"
    assert SECRET not in str(res.headers)
    assert normal.status_code != 500
    for name in HEADERS:
        assert res.headers[name] == normal.headers[name], name
    assert res.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("kind", ["serve", "server"])
def test_the_exception_still_reaches_the_server_log(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer hides the cause from the caller, never from the operator."""
    app = _app(kind, tmp_path, monkeypatch)
    _client(app, PATHS[kind], RuntimeError(SECRET))

    with pytest.raises(RuntimeError, match="private-store"):
        TestClient(app, base_url="http://127.0.0.1").get(PATHS[kind], headers=AUTH)


def test_hsts_and_the_cache_rule_follow_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Any = _app("server", tmp_path, monkeypatch)
    plain = _client(app, PATHS["server"], RuntimeError(SECRET)).get(PATHS["server"])
    tls = TestClient(app, base_url="https://nova.example.org", raise_server_exceptions=False)

    assert plain.status_code == 500
    assert "strict-transport-security" not in plain.headers
    assert "cache-control" not in plain.headers  # no credential on the request
    assert tls.get(PATHS["server"]).headers["strict-transport-security"] == "max-age=31536000"
