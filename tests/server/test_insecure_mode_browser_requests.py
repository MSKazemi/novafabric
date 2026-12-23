"""``insecure_no_auth`` is anonymous admin: a web page must not reach it."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.server.app import create_app
from novafabric.server.browser_guard import ALLOWED_HOSTS_ENV
from novafabric.server.config import ServerConfig


def _client(tmp_path: Path, *, base_url: str = "http://127.0.0.1:7433", **cfg: object) -> TestClient:
    config = ServerConfig(db_path=str(tmp_path / "registry.db"), **cfg)  # type: ignore[arg-type]
    # TestClient takes the connection's local address from base_url.
    return TestClient(create_app(config), base_url=base_url)


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example:7433"},
        {"Host": "evil.example:7433", "Origin": "http://evil.example:7433"},
        {"Origin": "https://evil.example"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "null"},
    ],
)
def test_a_web_page_is_refused(tmp_path: Path, headers: dict[str, str]) -> None:
    client = _client(tmp_path, insecure_no_auth=True)
    response = client.get("/v0/assets", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_cross_site_upload_is_refused(tmp_path: Path) -> None:
    client = _client(tmp_path, insecure_no_auth=True)
    response = client.post(
        "/v0/capsules",
        headers={"Origin": "https://evil.example"},
        files={"capsule": ("a.zip", b"x")},
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Host": "localhost:7433"},
        {"Host": "192.0.2.7:7433"},
        {"Origin": "http://127.0.0.1:7433"},
    ],
)
def test_clients_and_own_pages_pass(tmp_path: Path, headers: dict[str, str]) -> None:
    client = _client(tmp_path, insecure_no_auth=True)
    assert client.get("/v0/assets", headers=headers).status_code == 200


def test_a_listed_name_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_HOSTS_ENV, "nova.example.test")
    client = _client(tmp_path, insecure_no_auth=True)
    headers = {"Host": "nova.example.test", "Origin": "https://nova.example.test"}
    assert client.get("/v0/assets", headers=headers).status_code == 200


def test_a_network_connection_keeps_its_host_name(tmp_path: Path) -> None:
    client = _client(tmp_path, base_url="http://nova-server:7433", insecure_no_auth=True)
    assert client.get("/v0/assets").status_code == 200


def test_with_authentication_on_nothing_changes(tmp_path: Path) -> None:
    client = _client(tmp_path, local_token="local" + "-test-token")
    headers = {
        "Host": "nova.example.test",
        "Origin": "https://evil.example",
        "Authorization": "Bearer local" + "-test-token",
    }
    assert client.get("/v0/assets", headers=headers).status_code == 200
