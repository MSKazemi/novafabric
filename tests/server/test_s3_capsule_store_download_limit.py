"""The S3 store holds a bounded number of downloaded capsules at once.

A slot is taken before the first read and given back when the lent copy is removed,
also when the download fails or the lease is dropped without being used.
"""

from __future__ import annotations

import gc
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleNotStoredError,
    CapsuleStoreBusyError,
    CapsuleStoreIntegrityError,
)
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


def _publish(tmp_path: Path, store: S3CapsuleStore) -> str:
    import yaml

    staged = tmp_path / "staged" / "capsule"
    staged.parent.mkdir()
    sealed_capsule(staged, {"logs/note.txt": "one"})
    run_id = str(yaml.safe_load((staged / "capsule.yaml").read_text())["run_id"])
    store.publish(staged, run_id)
    return run_id


def _one_slot(tmp_path: Path) -> S3CapsuleStore:
    return S3CapsuleStore(
        NovaObjectStore(bucket="evidence"),
        prefix="nova",
        staging_dir=tmp_path / "staging",
        max_concurrent_downloads=1,
    )


def _copies(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "staging").glob("materialized-*"))


def test_a_download_past_the_limit_is_refused_until_a_slot_is_free(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    store = _one_slot(tmp_path)
    run_id = _publish(tmp_path, store)

    with store.materialize(run_id) as first:
        assert (first / "capsule.yaml").is_file()
        with pytest.raises(CapsuleStoreBusyError):
            store.materialize(run_id)
    assert _copies(tmp_path) == []
    with store.materialize(run_id):
        pass


@pytest.mark.parametrize("how", ["not stored", "damaged", "error while lent", "never entered"])
def test_a_failed_or_abandoned_download_gives_its_slot_back(
    tmp_path: Path, bucket: FakeS3, home: Path, how: str
) -> None:
    store = _one_slot(tmp_path)
    run_id = _publish(tmp_path, store)

    if how == "not stored":
        with pytest.raises(CapsuleNotStoredError):
            store.materialize("no-such-run")
    elif how == "damaged":
        held = dict(bucket.objects)
        for key in [k for k in bucket.objects if "/blobs/" in k]:
            del bucket.objects[key]
        with pytest.raises(CapsuleStoreIntegrityError):
            store.materialize(run_id)
        bucket.objects.update(held)
    elif how == "error while lent":
        with pytest.raises(RuntimeError), store.materialize(run_id):
            raise RuntimeError("the request failed")
    else:
        store.materialize(run_id)
        gc.collect()

    assert _copies(tmp_path) == []
    with store.materialize(run_id):
        pass


def test_a_get_past_the_limit_is_503_with_retry_after(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence", "max_concurrent_downloads": 1},
    )
    app = create_app(config)
    client = TestClient(app, raise_server_exceptions=False)
    store = app.state.capsule_store
    run_id = _publish(tmp_path, store)

    with store.materialize(run_id):
        refused = client.get(f"/v0/capsules/{run_id}")
    assert refused.status_code == 503
    assert refused.headers["Retry-After"] == "5"
    assert refused.json()["error"]["code"] == "server_busy"
    assert client.get(f"/v0/capsules/{run_id}").status_code == 200
