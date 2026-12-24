"""``nova server`` reads no ``capsule.yaml`` over the manifest limit, and says so."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import capsule_loader  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402
from novafabric.server.routes import capsules  # noqa: E402

LIMIT = 1_000


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    root = tmp_path / "capsules"
    root.mkdir()
    monkeypatch.delenv("NOVA_INDEX_MAX_MANIFEST_KB", raising=False)
    monkeypatch.setattr(capsules, "MAX_MANIFEST_BYTES", LIMIT)
    monkeypatch.setattr(capsule_loader, "DEFAULT_INDEX_MAX_MANIFEST_BYTES", LIMIT)
    app = create_app(ServerConfig(db_path=str(tmp_path / "r.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: root
    for name, size in (("at", LIMIT), ("over", LIMIT + 1), ("small", 0)):
        text = f"run_id: {name}\nstatus: success\n"
        text += "#" + "x" * (size - len(text) - 1) if size else ""
        (root / name).mkdir()
        (root / name / "capsule.yaml").write_text(text)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("name", ["small", "at"])
def test_a_manifest_within_the_limit_is_answered(client: TestClient, name: str) -> None:
    response = client.get(f"/v0/capsules/{name}")
    assert response.status_code == 200, response.text
    assert (response.json()["run_id"], response.json()["status"]) == (name, "success")


def test_a_manifest_over_the_limit_is_413(client: TestClient) -> None:
    response = client.get("/v0/capsules/over")
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "capsule_file_too_large"
    assert "1,000 bytes" in response.json()["error"]["message"]


def test_the_offset_listing_names_a_run_whose_manifest_is_over_the_limit(
    client: TestClient,
) -> None:
    response = client.get("/v0/capsules", params={"cursor": encode_cursor(0)})
    assert response.status_code == 200, response.text
    listed = {item["run_id"]: item["status"] for item in response.json()["items"]}
    assert listed == {"at": "success", "over": "unreadable", "small": "success"}
