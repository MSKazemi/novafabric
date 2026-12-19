"""What capsule ingest, get and list answer and leave on disk.

These pin the behaviour of the filesystem capsule store through the HTTP API
only, so they hold whatever sits between the routes and the disk.
"""

from __future__ import annotations

import io
import zipfile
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
from novafabric.server.pagination import encode_cursor  # noqa: E402

OLD = "2000-01-01T00:00:00+00:00"
FRESH = "2099-01-01T00:00:00+00:00"


def _manifest(run_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "status": "success",
        "created_at": "2026-04-15T10:00:00+00:00",
        "finished_at": "2026-04-15T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["true"],
        "exit_code": 0,
        **extra,
    }


def _summary(run_id: str, **extra: Any) -> dict[str, Any]:
    return _manifest(run_id, **extra)


def _zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _upload(client: TestClient, payload: bytes) -> Any:
    return client.post("/v0/capsules", files={"capsule": ("c.zip", payload, "application/zip")})


def _upload_manifest(client: TestClient, manifest: dict[str, Any]) -> Any:
    return _upload(client, _zip({"capsule.yaml": yaml.safe_dump(manifest)}))


def _write(store: Path, run_id: str, **extra: Any) -> Path:
    cdir = store / run_id
    cdir.mkdir()
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(_manifest(run_id, **extra)))
    return cdir


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every path under *root*; file bytes, ``None`` for a directory."""
    return {
        p.relative_to(root).as_posix(): None if p.is_dir() else p.read_bytes()
        for p in sorted(root.rglob("*"))
    }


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


def _error(response: Any) -> tuple[int, str, str]:
    error = response.json()["error"]
    return response.status_code, error["code"], error["message"]


# ---------- ingest ----------


def test_upload_answers_the_summary_and_publishes_the_members(
    client: TestClient, store: Path
) -> None:
    text = yaml.safe_dump(_manifest("run-a"))
    response = _upload(
        client, _zip({"top/capsule.yaml": text, "top/inputs/a.txt": "in"})
    )

    assert response.status_code == 201
    assert response.json() == _summary("run-a")
    assert _tree(store) == {
        ".ingest-tmp": None,
        "run-a": None,
        "run-a/capsule.yaml": text.encode(),
        "run-a/inputs": None,
        "run-a/inputs/a.txt": b"in",
    }


def test_duplicate_upload_conflicts_and_leaves_the_first(client: TestClient, store: Path) -> None:
    assert _upload_manifest(client, _manifest("run-a")).status_code == 201
    before = _tree(store)

    response = _upload_manifest(client, _manifest("run-a", status="failure"))

    assert _error(response) == (409, "conflict", "Capsule 'run-a' already exists.")
    assert _tree(store) == before


def test_any_entry_at_the_run_id_is_a_duplicate(client: TestClient, store: Path) -> None:
    (store / "run-a").write_text("not a directory")

    response = _upload_manifest(client, _manifest("run-a"))

    assert _error(response) == (409, "conflict", "Capsule 'run-a' already exists.")


@pytest.mark.parametrize(
    ("manifest", "field"),
    [
        (_manifest("../escape"), "run_id"),
        (_manifest("run-a", parent_run_id="../escape"), "parent_run_id"),
    ],
)
def test_an_unsafe_id_is_refused_and_nothing_is_stored(
    client: TestClient, store: Path, manifest: dict[str, Any], field: str
) -> None:
    status, code, message = _error(_upload_manifest(client, manifest))

    assert (status, code) == (400, "bad_request")
    assert message.startswith(f"capsule.yaml has an invalid {field}: {field} refused:")
    assert _tree(store) == {".ingest-tmp": None}


def test_a_fresh_child_without_its_parent_conflicts(client: TestClient, store: Path) -> None:
    (store / "parent").mkdir()  # a directory without capsule.yaml is no parent

    response = _upload_manifest(
        client, _manifest("child", parent_run_id="parent", created_at=FRESH)
    )

    status, code, message = _error(response)
    assert (status, code) == (409, "parent_not_found")
    assert message.startswith("Parent capsule 'parent' does not exist.")
    assert not (store / "child").exists()


@pytest.mark.parametrize(("parent_stored", "created_at"), [(True, FRESH), (False, OLD)])
def test_a_child_is_stored_with_a_parent_or_after_the_window(
    client: TestClient, store: Path, parent_stored: bool, created_at: str
) -> None:
    if parent_stored:
        _write(store, "parent")

    response = _upload_manifest(
        client, _manifest("child", parent_run_id="parent", created_at=created_at)
    )

    assert response.status_code == 201
    assert (store / "child" / "capsule.yaml").is_file()


def test_an_empty_upload_is_refused(client: TestClient, store: Path) -> None:
    assert _error(_upload(client, b"")) == (400, "bad_request", "Capsule file is empty.")
    assert _tree(store) == {".ingest-tmp": None}


# ---------- get ----------


def test_get_answers_the_detail(client: TestClient, store: Path) -> None:
    _write(store, "run-a", schema_version="0.1.0", capture_mode="cli-wrapper")

    response = client.get("/v0/capsules/run-a")

    assert response.status_code == 200
    assert response.json() == {
        **_summary("run-a"),
        "schema_version": "0.1.0",
        "novafabric_version": None,
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
        "capture_mode": "cli-wrapper",
    }


@pytest.mark.parametrize("make_dir", [False, True])
def test_get_without_a_capsule_is_not_found(
    client: TestClient, store: Path, make_dir: bool
) -> None:
    if make_dir:
        (store / "run-a").mkdir()

    response = client.get("/v0/capsules/run-a")

    assert _error(response) == (404, "not_found", "Capsule 'run-a' not found.")


def test_get_does_not_follow_a_linked_entry(
    client: TestClient, store: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "run-a")
    (store / "run-a").symlink_to(outside / "run-a", target_is_directory=True)

    status, code, message = _error(client.get("/v0/capsules/run-a"))

    assert (status, code) == (400, "bad_request")
    assert message.startswith("run_id refused:")


def test_get_of_an_unusable_manifest_conflicts(client: TestClient, store: Path) -> None:
    (store / "run-a" / "capsule.yaml").mkdir(parents=True)

    status, code, message = _error(client.get("/v0/capsules/run-a"))

    assert (status, code) == (409, "capsule_file_unusable")
    assert message.startswith("capsule.yaml of run-a is present but cannot be used")


# ---------- list ----------


def test_list_pages_newest_first(client: TestClient, store: Path) -> None:
    _write(store, "older", created_at="2026-01-01T00:00:00+00:00")
    _write(store, "newer", created_at="2026-02-01T00:00:00+00:00")

    first = client.get("/v0/capsules", params={"limit": 1}).json()
    second = client.get(
        "/v0/capsules", params={"limit": 1, "cursor": first["next_cursor"]}
    ).json()

    assert [i["run_id"] for i in first["items"]] == ["newer"]
    assert first["total"] == 2
    assert [i["run_id"] for i in second["items"]] == ["older"]
    assert second["next_cursor"] is None
    assert "total" not in second


def test_list_drops_a_capsule_removed_from_disk(client: TestClient, store: Path) -> None:
    cdir = _write(store, "run-a")
    assert client.get("/v0/capsules").json()["total"] == 1
    (cdir / "capsule.yaml").unlink()

    assert client.get("/v0/capsules").json() == {"items": [], "next_cursor": None, "total": 0}


def test_offset_cursor_lists_the_directory_by_name(
    client: TestClient, store: Path, tmp_path: Path
) -> None:
    _write(store, "run-a")
    _write(store, "run-b")
    (store / ".ingest-tmp").mkdir()
    (store / "no-manifest").mkdir()
    (store / "a-file").write_text("x")
    _write(store, "not-a-mapping").joinpath("capsule.yaml").write_text("- a\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (store / "linked").symlink_to(_write(outside, "linked"), target_is_directory=True)

    response = client.get("/v0/capsules", params={"cursor": encode_cursor(0)})

    assert response.status_code == 200
    assert response.headers["Deprecation"] == "true"
    assert response.json() == {
        "items": [_summary("run-b"), _summary("run-a")],
        "next_cursor": None,
        "total": 2,
    }
