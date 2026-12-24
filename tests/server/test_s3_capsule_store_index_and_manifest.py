"""Two list requests at once, and a manifest the S3 capsule store could not serve.

The derived index is shared by every request and worker, and filling it reads the
bucket. A request must not keep the others out while it waits for the bucket, nor
drop a row another request has just written. And an upload is acknowledged only
when the capsule can be read back later.
"""

from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import yaml  # noqa: E402
from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import s3_capsule_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import CapsuleRejectedError  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.s3_capsule_store import S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeS3  # noqa: E402


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: fake)
    return fake


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    seal_home(path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return path


@pytest.fixture
def store(tmp_path: Path, bucket: FakeS3, home: Path) -> S3CapsuleStore:
    return S3CapsuleStore(
        NovaObjectStore(bucket="evidence"), prefix="nova", staging_dir=tmp_path / "staging"
    )


def _staged(tmp_path: Path) -> tuple[Path, str]:
    staged = tmp_path / "staged" / "capsule"
    staged.parent.mkdir()
    sealed_capsule(staged, {"logs/note.txt": "one"})
    return staged, str(yaml.safe_load((staged / "capsule.yaml").read_text())["run_id"])


def _copy_under(bucket: FakeS3, run_id: str, other: str) -> None:
    """Store the capsule of *run_id* again as *other* (the list does not check seals)."""
    for key in [k for k in bucket.objects if f"/{run_id}/" in k]:
        bucket.objects[key.replace(f"/{run_id}/", f"/{other}/")] = bucket.objects[key]
    commit = bucket.objects[f"nova/commits/{run_id}.json"]
    bucket.objects[f"nova/commits/{other}.json"] = commit.replace(
        f'"run_id":"{run_id}"'.encode(), f'"run_id":"{other}"'.encode()
    )


def _rows(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["run_id"]: r["status"] for r in conn.execute("SELECT run_id, status FROM runs_cache")}


def test_filling_the_index_does_not_lock_it_while_the_bucket_is_read(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged, run_id = _staged(tmp_path)
    store.publish(staged, run_id)
    _copy_under(bucket, run_id, "other-run")
    db_path = tmp_path / "server.db"
    conn = store.open_index(db_path)
    index = conn.execute("PRAGMA database_list").fetchone()["file"]
    refused: list[tuple[str, str]] = []
    reads: list[str] = []

    def another_request_writes(operation: str, key: str) -> None:
        reads.append(key)
        other = sqlite3.connect(index, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        except sqlite3.OperationalError:
            refused.append((operation, key))
        finally:
            other.close()

    bucket.fail = another_request_writes
    store.sync_index(conn)

    assert refused == []
    assert any("/other-run" in key for key in reads) and any(f"/{run_id}" in key for key in reads)
    assert set(_rows(conn)) == {run_id, "other-run"}
    assert "unreadable" not in _rows(conn).values()
    conn.close()


def test_a_row_written_by_another_request_meanwhile_is_kept(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged, run_id = _staged(tmp_path)
    store.publish(staged, run_id)
    db_path = tmp_path / "server.db"
    conn = store.open_index(db_path)
    store.sync_index(conn)

    def another_request_stores_and_lists(operation: str, key: str) -> None:
        if (operation, key) != ("list", "nova/blobs/"):
            return  # this request has listed the commits, and lists the files next
        bucket.fail = lambda _op, _key: None
        _copy_under(bucket, run_id, "new-run")
        other = store.open_index(db_path)
        store.sync_index(other)
        assert set(_rows(other)) == {run_id, "new-run"}
        other.close()

    bucket.fail = another_request_stores_and_lists
    store.sync_index(conn)

    assert set(_rows(conn)) == {run_id, "new-run"}

    del bucket.objects["nova/commits/new-run.json"]  # a row that really is stale goes
    store.sync_index(conn)
    assert set(_rows(conn)) == {run_id}
    conn.close()


def test_a_manifest_over_the_read_limit_is_refused_before_anything_is_written(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, run_id = _staged(tmp_path)
    size = (staged / "capsule.yaml").stat().st_size
    monkeypatch.setattr(s3_capsule_store, "_MAX_MANIFEST_BYTES", size - 1)

    with pytest.raises(CapsuleRejectedError, match="too large"):
        store.publish(staged, run_id)
    assert bucket.objects == {}
    assert staged.is_dir()

    monkeypatch.setattr(s3_capsule_store, "_MAX_MANIFEST_BYTES", size)
    store.publish(staged, run_id)
    with store.materialize(run_id) as cdir:
        assert (cdir / "capsule.yaml").stat().st_size == size


def test_a_capsule_is_not_stored_under_another_run_id(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged, _run_id = _staged(tmp_path)

    with pytest.raises(CapsuleRejectedError, match="names another run"):
        store.publish(staged, "another-run")

    assert bucket.objects == {}


def test_an_upload_with_a_manifest_over_the_read_limit_is_a_400(
    tmp_path: Path, bucket: FakeS3, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = ServerConfig(
        db_path=str(tmp_path / "server.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence", "prefix": "nova"},
    )
    client = TestClient(create_app(config), raise_server_exceptions=False)
    staged, run_id = _staged(tmp_path)
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as zf:
        for path in sorted(p for p in staged.rglob("*") if p.is_file()):
            zf.write(path, path.relative_to(staged).as_posix())
    monkeypatch.setattr(s3_capsule_store, "_MAX_MANIFEST_BYTES", 10)

    answer = client.post("/v0/capsules", files={"capsule": ("c.zip", body.getvalue())})

    assert answer.status_code == 400, answer.text
    assert not [key for key in bucket.objects if run_id in key]
