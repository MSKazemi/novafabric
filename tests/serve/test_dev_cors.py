"""Development CORS origins are opt-in.

The bundled dashboard is served by the server it talks to and needs no CORS. A
dashboard on another loopback port (``npm run dev``, or a second ``nova serve``)
does, and gets it only when ``NOVAFABRIC_SERVE_DEV_CORS`` is on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

ENV = "NOVAFABRIC_SERVE_DEV_CORS"
TOKEN = "dev-cors-test-token-0123456789"
DEV_ORIGINS = [
    "http://localhost:4321",
    "http://127.0.0.1:4321",
    "http://localhost:4322",
    "http://127.0.0.1:4322",
]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "capsules").mkdir()
    return tmp_path


def _serve(home: Path) -> TestClient:
    from novafabric.serve.app import create_app

    app = create_app(capsule_dir=home / "capsules", token=TOKEN, db_path=home / "r.db")
    return TestClient(app, base_url="http://127.0.0.1:4321")


def _allowed_origin(client: TestClient, origin: str, path: str) -> tuple[str | None, str | None]:
    """``Access-Control-Allow-Origin`` of a preflight and of the request itself."""
    preflight = client.options(
        path,
        headers={
            "origin": origin,
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization",
        },
    )
    simple = client.get(path, headers={"origin": origin, "authorization": f"Bearer {TOKEN}"})
    return (
        preflight.headers.get("access-control-allow-origin"),
        simple.headers.get("access-control-allow-origin"),
    )


@pytest.mark.parametrize("origin", DEV_ORIGINS)
def test_no_development_origin_is_allowed_by_default(home: Path, origin: str) -> None:
    assert _allowed_origin(_serve(home), origin, "/api/version") == (None, None)


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "enabled"])
def test_only_a_clear_yes_opts_in(
    home: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(ENV, value)
    assert _allowed_origin(_serve(home), DEV_ORIGINS[0], "/api/version") == (None, None)


@pytest.mark.parametrize("value", ["1", "true", "YES", " on "])
@pytest.mark.parametrize("origin", DEV_ORIGINS)
def test_opting_in_allows_the_development_origins(
    home: Path, monkeypatch: pytest.MonkeyPatch, origin: str, value: str
) -> None:
    monkeypatch.setenv(ENV, value)
    assert _allowed_origin(_serve(home), origin, "/api/version") == (origin, origin)


def test_opting_in_allows_no_other_origin(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    client = _serve(home)
    for origin in ("http://localhost:5173", "http://evil.example.org", "null"):
        assert _allowed_origin(client, origin, "/api/version") == (None, None), origin


@pytest.mark.parametrize("value", [None, "1"])
def test_nova_server_allows_no_origin(
    home: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    """``nova server`` has no CORS at all, with or without the dashboard's switch."""
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    if value is not None:
        monkeypatch.setenv(ENV, value)
    client = TestClient(create_app(ServerConfig(local_token=TOKEN)), base_url="http://127.0.0.1")
    for origin in DEV_ORIGINS:
        assert _allowed_origin(client, origin, "/v0/assets") == (None, None), origin
