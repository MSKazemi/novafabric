"""A stored capsule that lost part of itself is never reported as present and whole.

Publishing is all-or-nothing, but a bucket can lose or change objects afterwards
(an expiry rule, a partial restore, a bad copy). The list and the parent check do
not download a capsule, so they compare the commit with what the bucket lists.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
)
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402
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


@pytest.fixture
def client(tmp_path: Path, bucket: FakeS3, home: Path) -> TestClient:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence", "prefix": "nova"},
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def _publish(tmp_path: Path, store: S3CapsuleStore) -> str:
    import yaml

    staged = tmp_path / "staged" / "capsule"
    staged.parent.mkdir()
    sealed_capsule(staged, {"logs/note.txt": "one"})
    run_id = str(yaml.safe_load((staged / "capsule.yaml").read_text())["run_id"])
    store.publish(staged, run_id)
    return run_id


def _blob_of(bucket: FakeS3, run_id: str, path: str) -> str:
    commit = json.loads(bucket.objects[f"nova/commits/{run_id}.json"])
    sha256 = next(f["sha256"] for f in commit["files"] if f["path"] == path)
    return f"nova/blobs/{run_id}/{sha256}"


def _damage(bucket: FakeS3, run_id: str, how: str) -> tuple[str, bytes]:
    """Damage one object; return its key and what it held."""
    commit_key = f"nova/commits/{run_id}.json"
    key = commit_key if how == "commit" else _blob_of(bucket, run_id, "logs/note.txt")
    held = bucket.objects[key]
    if how == "missing":
        del bucket.objects[key]
    elif how == "truncated":
        bucket.objects[key] = held[:-1]
    else:
        bucket.objects[key] = b"not json"
    return key, held


def _listed(client: TestClient, **params: str) -> list[tuple[str, str]]:
    answer = client.get("/v0/capsules", params=params)
    assert answer.status_code == 200, answer.text
    return [(r["run_id"], r["status"]) for r in answer.json()["items"]]


HOW = ["missing", "truncated", "commit"]


@pytest.mark.parametrize("how", HOW)
def test_a_capsule_damaged_after_it_was_listed_turns_unreadable(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient, how: str
) -> None:
    run_id = _publish(tmp_path, store)
    before = _listed(client)
    assert before[0][0] == run_id and before[0][1] != "unreadable"

    key, held = _damage(bucket, run_id, how)

    assert _listed(client) == [(run_id, "unreadable")]

    bucket.objects[key] = held  # the operator puts the same bytes back

    assert _listed(client) == before


@pytest.mark.parametrize("how", HOW)
def test_a_capsule_that_is_already_incomplete_is_never_listed_as_whole(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient, how: str
) -> None:
    run_id = _publish(tmp_path, store)
    _damage(bucket, run_id, how)

    assert _listed(client) == [(run_id, "unreadable")]
    assert _listed(client, cursor=encode_cursor(0)) == [(run_id, "unreadable")]


@pytest.mark.parametrize("how", HOW)
def test_an_incomplete_capsule_is_taken_but_not_present(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, how: str
) -> None:
    run_id = _publish(tmp_path, store)
    assert store.has_capsule(run_id)

    _damage(bucket, run_id, how)

    assert not store.has_capsule(run_id)
    assert store.exists(run_id)  # the run id stays taken: nothing is written over it


def test_presence_is_unknown_not_false_when_the_files_cannot_be_listed(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient
) -> None:
    run_id = _publish(tmp_path, store)
    assert _listed(client)
    bucket.fail = lambda op, key: (
        ConnectionError("down") if op == "list" and "/blobs/" in key else None
    )

    with pytest.raises(CapsuleStoreUnavailableError):
        store.has_capsule(run_id)
    assert client.get("/v0/capsules").status_code == 503


@pytest.mark.parametrize("damaged", [False, True])
def test_a_child_upload_does_not_take_a_damaged_parent_as_present(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient, damaged: bool
) -> None:
    parent = _publish(tmp_path, store)
    if damaged:
        _damage(bucket, parent, "missing")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "capsule.yaml",
            f"run_id: child\nparent_run_id: {parent}\n"
            f"created_at: '{datetime.now(timezone.utc).isoformat()}'\n",
        )

    answer = client.post(
        "/v0/capsules", files={"capsule": ("c.zip", buf.getvalue(), "application/zip")}
    )

    # An intact parent passes on to the seal check (this child has none).
    expected = (409, "parent_not_found") if damaged else (422, "capsule_not_sealed")
    assert (answer.status_code, answer.json()["error"]["code"]) == expected, answer.text


def test_an_unchanged_capsule_is_not_read_again_to_be_listed(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient
) -> None:
    _publish(tmp_path, store)
    first = _listed(client)
    bucket.calls.clear()

    assert _listed(client) == first
    assert {op for op, _key in bucket.calls} == {"list"}


def test_a_commit_that_omits_the_folder_of_a_file_is_damage_not_an_outage(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, client: TestClient
) -> None:
    run_id = _publish(tmp_path, store)
    assert client.get(f"/v0/capsules/{run_id}").status_code == 200
    key = f"nova/commits/{run_id}.json"
    commit = json.loads(bucket.objects[key])
    assert "logs" in commit["directories"]
    commit["directories"].remove("logs")
    bucket.objects[key] = json.dumps(commit).encode()

    with pytest.raises(CapsuleStoreIntegrityError, match="does not list the folder of 'logs/"):
        store.materialize(run_id)
    answer = client.get(f"/v0/capsules/{run_id}")

    assert answer.status_code == 500, answer.text
    assert answer.json()["error"]["code"] == "capsule_integrity_failed"
    assert _listed(client) == [(run_id, "unreadable")]
