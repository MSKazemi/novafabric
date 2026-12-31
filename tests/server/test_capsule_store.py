"""The capsule store interface and its filesystem form."""

from __future__ import annotations

import errno
import io
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric._safe_path import PathEscapeError, UnsafePathSegmentError  # noqa: E402
from novafabric.server import capsule_store, deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleAlreadyStoredError,
    CapsuleNotStoredError,
    FilesystemCapsuleStore,
)
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "capsules"
    path.mkdir()
    return path


def _staged(tmp_path: Path, name: str = "staged", text: str = "run_id: run-a\n") -> Path:
    path = tmp_path / name
    path.mkdir()
    (path / "capsule.yaml").write_text(text)
    return path


def test_publish_moves_the_staged_capsule_into_place(tmp_path: Path, root: Path) -> None:
    store = FilesystemCapsuleStore(root)
    staged = _staged(tmp_path)

    dest = store.publish(staged, "run-a")

    assert dest == root / "run-a"
    assert (dest / "capsule.yaml").read_text() == "run_id: run-a\n"
    assert not staged.exists()
    assert store.exists("run-a")
    assert store.has_capsule("run-a")


def test_publish_refuses_a_stored_run_id_and_keeps_both(tmp_path: Path, root: Path) -> None:
    store = FilesystemCapsuleStore(root)
    store.publish(_staged(tmp_path), "run-a")
    second = _staged(tmp_path, "second", "run_id: run-a\nstatus: other\n")

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(second, "run-a")

    assert (root / "run-a" / "capsule.yaml").read_text() == "run_id: run-a\n"
    assert second.is_dir()


def test_two_publishes_of_one_run_id_at_once_refuse_the_second(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second upload that passed the taken check must not answer with a server error."""
    store = FilesystemCapsuleStore(root)
    first = _staged(tmp_path, "first", "run_id: run-a\nowner: first\n")
    second = _staged(tmp_path, "second", "run_id: run-a\nowner: second\n")
    fsync_tree = capsule_store.fsync_tree

    def the_other_publish_wins(staged: Path) -> None:
        # Between the second publish's check and its rename.
        monkeypatch.setattr(capsule_store, "fsync_tree", fsync_tree)
        store.publish(first, "run-a")
        fsync_tree(staged)

    monkeypatch.setattr(capsule_store, "fsync_tree", the_other_publish_wins)

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(second, "run-a")
    assert (root / "run-a" / "capsule.yaml").read_text() == "run_id: run-a\nowner: first\n"
    assert (second / "capsule.yaml").exists()


def test_a_publish_that_fails_for_another_reason_is_not_called_a_duplicate(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(source: object, target: object) -> None:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(capsule_store.os, "rename", refuse)

    with pytest.raises(PermissionError):
        FilesystemCapsuleStore(root).publish(_staged(tmp_path), "run-a")


@pytest.mark.parametrize("run_id", ["../escape", "a/b", ""])
def test_an_unsafe_run_id_is_refused_everywhere(tmp_path: Path, root: Path, run_id: str) -> None:
    store = FilesystemCapsuleStore(root)
    staged = _staged(tmp_path)

    for call in (
        lambda: store.publish(staged, run_id),
        lambda: store.exists(run_id),
        lambda: store.has_capsule(run_id),
        lambda: store.materialize(run_id),
    ):
        with pytest.raises(UnsafePathSegmentError):
            call()
    assert staged.is_dir()


def test_a_linked_entry_is_not_read(tmp_path: Path, root: Path) -> None:
    (root / "run-a").symlink_to(_staged(tmp_path), target_is_directory=True)

    with pytest.raises(PathEscapeError):
        FilesystemCapsuleStore(root).materialize("run-a")


@pytest.mark.parametrize("make_dir", [False, True])
def test_materialize_without_a_capsule_raises(root: Path, make_dir: bool) -> None:
    if make_dir:
        (root / "run-a").mkdir()

    with pytest.raises(CapsuleNotStoredError):
        FilesystemCapsuleStore(root).materialize("run-a")


def test_materialize_lends_the_capsule_and_leaves_it(tmp_path: Path, root: Path) -> None:
    store = FilesystemCapsuleStore(root)
    dest = store.publish(_staged(tmp_path), "run-a")

    lease = store.materialize("run-a")
    assert isinstance(lease, AbstractContextManager)
    with lease as cdir:
        assert cdir == dest

    assert (dest / "capsule.yaml").is_file()


def test_scan_manifests_skips_what_is_not_a_capsule(root: Path) -> None:
    for name, text in [("a", "run_id: a\n"), ("b", "run_id: b\n"), ("empty", ""),
                       ("listed", "- x\n"), ("broken", "a: [\n")]:
        (root / name).mkdir()
        (root / name / "capsule.yaml").write_text(text)
    (root / "no-manifest").mkdir()
    (root / "a-file").write_text("x")

    manifests = list(FilesystemCapsuleStore(root).scan_manifests())

    assert manifests == [{}, {"run_id": "b"}, {"run_id": "a"}]


def test_scan_manifests_of_a_missing_root_is_empty(tmp_path: Path) -> None:
    assert list(FilesystemCapsuleStore(tmp_path / "absent").scan_manifests()) == []


def test_staging_is_inside_the_root(root: Path) -> None:
    assert FilesystemCapsuleStore(root).staging_dir == root / ".ingest-tmp"


def test_ingest_get_and_list_go_through_the_store(tmp_path: Path, root: Path) -> None:
    calls: list[str] = []

    class Recording(FilesystemCapsuleStore):
        def publish(self, staged: Path, run_id: str) -> Path:
            calls.append("publish")
            return super().publish(staged, run_id)

        def materialize(self, run_id: str) -> AbstractContextManager[Path]:
            calls.append("materialize")
            return super().materialize(run_id)

        def sync_index(self, conn):  # type: ignore[no-untyped-def]
            calls.append("sync_index")
            super().sync_index(conn)

        def scan_manifests(self):  # type: ignore[no-untyped-def]
            calls.append("scan_manifests")
            return super().scan_manifests()

    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: root
    app.dependency_overrides[deps.get_capsule_store] = lambda: Recording(root)
    client = TestClient(app, raise_server_exceptions=False)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("capsule.yaml", "run_id: run-a\n")

    files = {"capsule": ("c.zip", buf.getvalue(), "application/zip")}
    assert client.post("/v0/capsules", files=files).status_code == 201
    assert client.get("/v0/capsules/run-a").status_code == 200
    assert client.get("/v0/capsules").status_code == 200
    assert client.get("/v0/capsules", params={"cursor": encode_cursor(0)}).status_code == 200
    assert calls == ["publish", "materialize", "sync_index", "scan_manifests"]


def test_two_uploads_of_one_capsule_at_once_answer_201_and_409(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: root
    app.dependency_overrides[deps.get_capsule_store] = lambda: FilesystemCapsuleStore(root)
    # Neither upload publishes until both have passed the check for a stored run id.
    both_checked = threading.Barrier(2, timeout=30)
    fsync_tree = capsule_store.fsync_tree

    def publish_together(staged: Path) -> None:
        both_checked.wait()
        fsync_tree(staged)

    monkeypatch.setattr(capsule_store, "fsync_tree", publish_together)

    def upload(owner: str) -> tuple[str, int]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("capsule.yaml", f"run_id: run-a\nowner: {owner}\n")
        files = {"capsule": ("c.zip", buf.getvalue(), "application/zip")}
        client = TestClient(app, raise_server_exceptions=False)
        return owner, client.post("/v0/capsules", files=files).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = dict(pool.map(upload, ["first", "second"]))

    assert sorted(answers.values()) == [201, 409]
    stored = next(owner for owner, status in answers.items() if status == 201)
    assert (root / "run-a" / "capsule.yaml").read_text() == f"run_id: run-a\nowner: {stored}\n"
