"""Over HTTP, a stored capsule the server cannot use is a 409, never a 500 or a 404.

The run is there, so "not found" would be wrong, and a retry does not help.
"""

from __future__ import annotations

import io
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

needs_permissions = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs file permissions"
)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "capsules"
    path.mkdir()
    return path


@pytest.fixture
def client(tmp_path: Path, store: Path) -> TestClient:
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def closed(store: Path) -> Iterator[Path]:
    """A stored capsule whose folder the server may not enter."""
    capsule = store / "run-a"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-a\n")
    capsule.chmod(0)
    yield capsule
    capsule.chmod(0o700)


def _upload_child(client: TestClient) -> Any:
    manifest = {
        "run_id": "run-b",
        "status": "success",
        "created_at": "2026-04-15T10:00:00+00:00",
        "parent_run_id": "run-a",
    }
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("capsule.yaml", yaml.safe_dump(manifest))
    files = {"capsule": ("c.zip", packed.getvalue(), "application/zip")}
    return client.post("/v0/capsules", files=files)


REQUESTS = {
    "get": lambda client: client.get("/v0/capsules/run-a"),
    "score": lambda client: client.post("/v0/capsules/run-a/scores", json={}),
    "upload of a child": _upload_child,
    "evidence export": lambda client: client.post("/v0/evidence", json={"run_id": "run-a"}),
    "replay": lambda client: client.post(
        "/v0/replays", json={"run_id": "run-a", "mode": "forensic"}
    ),
    "delete": lambda client: client.delete("/v0/capsules/run-a"),
}


def _assert_unusable(response: Any, tmp_path: Path) -> str:
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "capsule_file_unusable"
    assert error["message"].startswith("capsule.yaml of run-a is present but cannot be used")
    assert "error ref " in error["message"]
    assert str(tmp_path) not in response.text
    return str(error["message"])


@needs_permissions
@pytest.mark.parametrize("request_name", REQUESTS)
def test_a_folder_the_server_may_not_enter(
    client: TestClient,
    closed: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    request_name: str,
) -> None:
    message = _assert_unusable(REQUESTS[request_name](client), tmp_path)
    assert "Errno" not in message
    assert "Permission denied" in caplog.text


@needs_permissions
def test_a_manifest_the_server_may_not_read(
    client: TestClient, store: Path, tmp_path: Path
) -> None:
    (store / "run-a").mkdir()
    (store / "run-a" / "capsule.yaml").write_text("run_id: run-a\n")
    (store / "run-a" / "capsule.yaml").chmod(0)

    _assert_unusable(client.get("/v0/capsules/run-a"), tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "run_id: [stored-word-5521",
        "- stored-word-5521\n",
        "stored-word-5521\n",
        "created_at: 2026-13-45\nnote: stored-word-5521\n",
        "",
        "[]\n",
    ],
    ids=["syntax", "list", "text", "bad date", "empty", "empty list"],
)
def test_a_manifest_that_is_not_a_yaml_mapping(
    client: TestClient, store: Path, tmp_path: Path, text: str
) -> None:
    (store / "run-a").mkdir()
    (store / "run-a" / "capsule.yaml").write_text(text)

    assert "stored-word" not in _assert_unusable(client.get("/v0/capsules/run-a"), tmp_path)


def test_a_run_that_is_not_there_is_still_a_404(client: TestClient, store: Path) -> None:
    (store / "a-file").write_text("x")

    for run_id in ("run-a", "a-file"):
        assert client.get(f"/v0/capsules/{run_id}").status_code == 404
