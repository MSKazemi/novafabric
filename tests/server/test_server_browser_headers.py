"""``nova server`` sends browser security headers, and credentialed answers are not stored."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TOKEN = "server-headers-test-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    return TestClient(create_app(ServerConfig(local_token=TOKEN)), base_url="http://127.0.0.1")


@pytest.mark.parametrize(
    ("path", "headers", "status"),
    [
        ("/health", {}, 200),
        ("/openapi.json", {}, 200),
        ("/v0/assets", AUTH, 200),
        ("/v0/assets", {}, 401),
        ("/no/such/route", {}, 404),
    ],
)
def test_every_answer_carries_the_headers(
    client: TestClient, path: str, headers: dict[str, str], status: int
) -> None:
    res = client.get(path, headers=headers)

    assert res.status_code == status
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    policy = res.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy


def test_a_credentialed_answer_is_not_stored(client: TestClient) -> None:
    assert client.get("/v0/assets", headers=AUTH).headers["cache-control"] == "private, no-store"
    assert "cache-control" not in client.get("/health").headers


def test_hsts_only_over_tls_and_never_for_a_loopback_name(client: TestClient) -> None:
    assert "strict-transport-security" not in client.get("/health").headers
    over_tls = TestClient(client.app, base_url="https://nova.example.org")
    assert over_tls.get("/health").headers["strict-transport-security"] == "max-age=31536000"
    loopback = TestClient(client.app, base_url="https://localhost")
    assert "strict-transport-security" not in loopback.get("/health").headers
