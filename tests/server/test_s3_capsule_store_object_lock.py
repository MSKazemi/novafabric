"""``capsule_store.require_object_lock``: refuse a store or a write without retention.

The server sets no lock itself (the bucket's default retention does). With the option
on, it starts only against a COMPLIANCE bucket and answers a publish only after S3
reports COMPLIANCE retention, not yet over, for every file and for the commit.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleAlreadyStoredError,
    CapsuleStoreUnavailableError,
    CapsuleStoreUnsupportedError,
)
from novafabric.server.config import CapsuleStoreConfig, ServerConfig  # noqa: E402
from novafabric.server.s3_capsule_store import S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeS3  # noqa: E402


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    seal_home(path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return path


def _bucket(monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> FakeS3:
    fake = FakeS3(**kwargs)  # type: ignore[arg-type]
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: fake)
    return fake


def _store(tmp_path: Path, *, lock: bool = True) -> S3CapsuleStore:
    return S3CapsuleStore(
        NovaObjectStore(bucket="evidence"),
        prefix="nova",
        staging_dir=tmp_path / "staging",
        require_object_lock=lock,
    )


def _staged(tmp_path: Path, name: str = "staged") -> tuple[Path, str]:
    import yaml

    path = tmp_path / name / "capsule"
    path.parent.mkdir(parents=True)
    sealed_capsule(path, {"logs/note.txt": "one"})
    return path, str(yaml.safe_load((path / "capsule.yaml").read_text())["run_id"])


# ---------- start-up ----------


@pytest.mark.parametrize(
    ("lock_mode", "words"),
    [
        (None, "no Object Lock"),
        ("none", "no default retention"),
        ("GOVERNANCE", "GOVERNANCE"),
    ],
    ids=["lock-off", "no-default-retention", "governance"],
)
def test_a_bucket_without_compliance_retention_stops_the_start_and_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path, lock_mode: str | None, words: str
) -> None:
    bucket = _bucket(monkeypatch, lock_mode=lock_mode)

    with pytest.raises(CapsuleStoreUnsupportedError, match=words):
        _store(tmp_path).check()

    assert bucket.objects == {}
    assert not [c for c in bucket.calls if c[0] == "put"]


def test_a_compliance_bucket_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    _bucket(monkeypatch, lock_mode="COMPLIANCE")

    _store(tmp_path).check()


def test_the_lock_is_not_looked_at_unless_it_is_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch)
    store = _store(tmp_path, lock=False)
    staged, run_id = _staged(tmp_path)

    store.check()
    store.publish(staged, run_id)

    assert not [c for c in bucket.calls if c[0] in ("lock-config", "head")]


def test_an_unreachable_store_at_the_lock_check_is_unavailable_not_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    bucket.fail = lambda op, _key: ConnectionError("down") if op == "lock-config" else None

    with pytest.raises(CapsuleStoreUnavailableError):
        _store(tmp_path).check()


# ---------- publish ----------


def test_a_locked_capsule_is_published_and_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    store = _store(tmp_path)
    staged, run_id = _staged(tmp_path)

    store.publish(staged, run_id)

    heads = {key for op, key in bucket.calls if op == "head"}
    assert f"nova/commits/{run_id}.json" in heads
    assert heads == set(bucket.objects)  # every blob and the commit were looked at
    with store.materialize(run_id) as cdir:
        assert (cdir / "capsule.yaml").is_file()


@pytest.mark.parametrize("how", ["unlocked", "expired"])
def test_a_file_without_retention_is_never_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path, how: str
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    store = _store(tmp_path)
    staged, run_id = _staged(tmp_path)
    original_put = bucket.put_object

    def _put(**kwargs: object) -> object:
        answer = original_put(**kwargs)  # type: ignore[arg-type]
        key = str(kwargs["Key"])
        if "/blobs/" in key:
            (bucket.unlocked if how == "unlocked" else bucket.expired).add(key)
        return answer

    bucket.put_object = _put  # type: ignore[method-assign]

    with pytest.raises(CapsuleStoreUnavailableError, match="COMPLIANCE retention"):
        store.publish(staged, run_id)

    assert not store.exists(run_id)
    assert not [k for k in bucket.objects if "/commits/" in k]


def test_a_commit_without_retention_is_not_acknowledged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    store = _store(tmp_path)
    staged, run_id = _staged(tmp_path)
    bucket.unlocked.add(f"nova/commits/{run_id}.json")

    with pytest.raises(CapsuleStoreUnavailableError, match="COMPLIANCE retention"):
        store.publish(staged, run_id)

    # Committed but never acknowledged: a retry cannot store it twice.
    again, _ = _staged(tmp_path, "again")
    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(again, run_id)


def test_a_head_that_fails_is_unavailable_and_nothing_is_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    store = _store(tmp_path)
    staged, run_id = _staged(tmp_path)
    bucket.fail = lambda op, _key: ConnectionError("down") if op == "head" else None

    with pytest.raises(CapsuleStoreUnavailableError):
        store.publish(staged, run_id)

    assert not [k for k in bucket.objects if "/commits/" in k]


# ---------- through the server ----------


def _zip_of(capsule: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(capsule.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(capsule).as_posix())
    return buf.getvalue()


def _app(tmp_path: Path) -> TestClient:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence", "require_object_lock": True},
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def test_the_server_does_not_start_on_a_bucket_without_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    _bucket(monkeypatch)

    with pytest.raises(CapsuleStoreUnsupportedError):
        _app(tmp_path)


def test_an_upload_to_an_unlocked_object_is_a_503_and_lists_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    bucket = _bucket(monkeypatch, lock_mode="COMPLIANCE")
    client = _app(tmp_path)
    staged, _ = _staged(tmp_path)
    original_put = bucket.put_object

    def _put(**kwargs: object) -> object:
        answer = original_put(**kwargs)  # type: ignore[arg-type]
        if "/blobs/" in str(kwargs["Key"]):
            bucket.unlocked.add(str(kwargs["Key"]))
        return answer

    bucket.put_object = _put  # type: ignore[method-assign]

    answer = client.post("/v0/capsules", files={"capsule": ("c.zip", _zip_of(staged), "application/zip")})

    assert answer.status_code == 503, answer.text
    assert answer.json()["error"]["code"] == "capsule_store_unavailable"
    assert client.get("/v0/capsules").json()["items"] == []


# ---------- configuration ----------


def test_the_option_needs_the_s3_backend() -> None:
    with pytest.raises(ValueError, match="applies to backend: s3"):
        CapsuleStoreConfig(backend="filesystem", require_object_lock=True)


def test_the_option_is_off_by_default_and_set_by_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CapsuleStoreConfig().require_object_lock is False
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND", "s3")
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_BUCKET", "evidence")
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_REQUIRE_OBJECT_LOCK", "true")

    assert ServerConfig().capsule_store.require_object_lock is True
