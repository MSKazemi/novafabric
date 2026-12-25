"""An uploaded capsule's ``run_id`` is a string, as the capsule schema says."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402


@pytest.mark.parametrize(
    "value", ["[a, b]", "{a: 1}", "7", "7.5", "true", "false", "0", "[]", "2026-01-02"]
)
def test_a_run_id_that_is_not_a_string_is_refused(tmp_path: Path, value: str) -> None:
    store = tmp_path / "capsules"
    store.mkdir()
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("capsule.yaml", f"run_id: {value}\n")

    response = client.post(
        "/v0/capsules", files={"capsule": ("c.zip", packed.getvalue(), "application/zip")}
    )

    assert response.status_code == 400, response.text
    assert "run_id" in response.json()["error"]["message"]
    assert list(store.glob("*/capsule.yaml")) == []
