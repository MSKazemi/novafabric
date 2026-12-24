"""The S3 capsule store against a real SeaweedFS S3 gateway (Apache-2.0).

The fake in ``test_s3_capsule_store.py`` cannot show what a server does with
``If-None-Match: *``, two writers at once, or a paginated listing; this does.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from _docker_image import started_container
from _sealed_capsule import seal_home, sealed_capsule, tree, verifies

from novafabric.server.capsule_store import (
    CapsuleAlreadyStoredError,
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
)
from novafabric.server.config import CapsuleStoreConfig
from novafabric.server.s3_capsule_store import S3CapsuleStore, build_s3_capsule_store

pytest.importorskip("boto3")
pytest.importorskip("testcontainers")

#: Keep equal to the image of .github/workflows/nightly-scale-gates.yml.
IMAGE = (
    "chrislusf/seaweedfs:4.48@sha256:"
    "4e61d15fd35994cb1e43e1e553dff106794841fd9a99ade2fc8c8bfce4d7872d"
)
_KEY, _SECRET = "novatest", "novatest-secret"  # throwaway, for this container only
_BUCKET = "nova-capsules-test"


def _client(endpoint: str, key: str = _KEY, secret: str = _SECRET) -> Any:
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        region_name="us-east-1",
    )


@pytest.fixture(scope="module")
def seaweedfs_s3_endpoint() -> Iterator[str]:
    from testcontainers.core.container import DockerContainer

    def _create() -> Any:
        return (
            DockerContainer(IMAGE)
            .with_env("AWS_ACCESS_KEY_ID", _KEY)
            .with_env("AWS_SECRET_ACCESS_KEY", _SECRET)
            .with_exposed_ports(8333)
            .with_command(
                "server -s3 -s3.port=8333 -ip.bind=0.0.0.0 -master.telemetry=false"
            )
        )

    def _ready(container: Any) -> None:
        endpoint = f"http://127.0.0.1:{container.get_exposed_port(8333)}"
        deadline = time.monotonic() + 120
        while True:
            try:
                client = _client(endpoint)
                if _BUCKET not in [b["Name"] for b in client.list_buckets()["Buckets"]]:
                    client.create_bucket(Bucket=_BUCKET)
                client.put_object(Bucket=_BUCKET, Key="ready", Body=b"ok")
                return
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(2)

    with started_container("SeaweedFS", _create, _ready) as container:
        yield f"http://127.0.0.1:{container.get_exposed_port(8333)}"


@pytest.fixture
def store(
    seaweedfs_s3_endpoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> S3CapsuleStore:
    seal_home(tmp_path / "home", monkeypatch)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _SECRET)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name in ("NOVA_S3_ACCESS_KEY", "NOVA_S3_SECRET_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    config = CapsuleStoreConfig(
        backend="s3",
        bucket=_BUCKET,
        prefix=f"t/{uuid.uuid4().hex}",
        endpoint_url=seaweedfs_s3_endpoint,
    )
    # build_s3_capsule_store runs the conditional-create check against the server.
    return build_s3_capsule_store(config, tmp_path / "staging")


def _staged(tmp_path: Path, name: str, note: str) -> tuple[Path, str]:
    import yaml

    (tmp_path / name).mkdir()
    path = sealed_capsule(tmp_path / name / "capsule", {"logs/note.txt": note})
    return path, str(yaml.safe_load((path / "capsule.yaml").read_text())["run_id"])


def test_a_sealed_capsule_round_trips(store: S3CapsuleStore, tmp_path: Path) -> None:
    staged, run_id = _staged(tmp_path, "a", "one")
    before = tree(staged)

    store.publish(staged, run_id)

    with store.materialize(run_id) as cdir:
        assert tree(cdir) == before
        assert verifies(cdir)
    assert [m["run_id"] for m in store.scan_manifests()] == [run_id]


def test_of_two_writers_at_once_one_wins(store: S3CapsuleStore, tmp_path: Path) -> None:
    writers = [_staged(tmp_path, name, name) for name in ("a", "b")]
    run_id = writers[0][1]

    def _publish(staged: Path) -> str:
        try:
            store.publish(staged, run_id)
        except CapsuleAlreadyStoredError:
            return "refused"
        except CapsuleStoreUnavailableError:  # 409: conditional writes in flight
            return "retry"
        return "stored"

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(_publish, [staged for staged, _ in writers]))

    assert outcomes.count("stored") == 1, outcomes
    with store.materialize(run_id) as cdir:
        assert verifies(cdir)


def test_a_changed_object_is_refused(
    store: S3CapsuleStore, seaweedfs_s3_endpoint: str, tmp_path: Path
) -> None:
    staged, run_id = _staged(tmp_path, "a", "one")
    store.publish(staged, run_id)
    client = _client(seaweedfs_s3_endpoint)
    listing = client.list_objects_v2(Bucket=_BUCKET, Prefix=store._prefix + "blobs/")
    client.put_object(Bucket=_BUCKET, Key=listing["Contents"][0]["Key"], Body=b"changed")

    with pytest.raises(CapsuleStoreIntegrityError):
        store.materialize(run_id)


def test_a_lost_object_is_not_listed_as_a_whole_capsule(
    store: S3CapsuleStore, seaweedfs_s3_endpoint: str, tmp_path: Path
) -> None:
    """The list and the parent check rely on the sizes and ETags the server lists."""
    staged, run_id = _staged(tmp_path, "a", "one")
    store.publish(staged, run_id)
    client = _client(seaweedfs_s3_endpoint)
    listing = client.list_objects_v2(Bucket=_BUCKET, Prefix=store._prefix + "blobs/")
    key = listing["Contents"][0]["Key"]
    held = client.get_object(Bucket=_BUCKET, Key=key)["Body"].read()

    def _statuses() -> list[object]:
        conn = store.open_index(tmp_path / "index.db")
        try:
            store.sync_index(conn)
            return [r[0] for r in conn.execute("SELECT status FROM runs_cache")]
        finally:
            conn.close()

    whole = _statuses()
    assert store.has_capsule(run_id) and whole != ["unreadable"]

    client.delete_object(Bucket=_BUCKET, Key=key)
    assert not store.has_capsule(run_id)
    assert _statuses() == ["unreadable"]

    client.put_object(Bucket=_BUCKET, Key=key, Body=held)
    assert _statuses() == whole


def test_rejected_credentials_are_unavailable_not_absent(
    store: S3CapsuleStore, tmp_path: Path
) -> None:
    staged, run_id = _staged(tmp_path, "a", "one")
    store.publish(staged, run_id)
    store._objects.access_key, store._objects.secret_key = _KEY, "rotated-away"
    store._objects._client = None

    with pytest.raises(CapsuleStoreUnavailableError):
        store.exists(run_id)


def _server_over(store: S3CapsuleStore, tmp_path: Path) -> Any:
    """A server whose capsule store is *store*: export and verify read through it."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    app = create_app(ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True))
    app.state.capsule_store = store
    return TestClient(app, raise_server_exceptions=False)


def test_an_export_through_the_server_returns_the_stored_capsule(
    store: S3CapsuleStore, tmp_path: Path
) -> None:
    import zipfile

    staged, run_id = _staged(tmp_path, "a", "one")
    before = {k: v for k, v in tree(staged).items() if v is not None}
    store.publish(staged, run_id)

    answer = _server_over(store, tmp_path).post("/v0/evidence", json={"run_id": run_id})

    assert answer.status_code == 202, answer.text
    with zipfile.ZipFile(answer.json()["bundle_path"]) as zf:
        exported = {
            n.removeprefix("run-capsule/"): zf.read(n) for n in zf.namelist() if "run-capsule/" in n
        }
    assert exported == before
    assert list(store.staging_dir.glob("materialized-*")) == []


def test_an_export_of_a_changed_object_is_a_500_and_writes_no_bundle(
    store: S3CapsuleStore, tmp_path: Path
) -> None:
    import hashlib

    from novafabric.server.routes import evidence

    evidence._BUNDLES.clear()
    staged, run_id = _staged(tmp_path, "a", "one")
    note = (staged / "logs" / "note.txt").read_bytes()  # publish removes the staged copy
    store.publish(staged, run_id)
    store._objects.put_object(
        store._blob_key(run_id, hashlib.sha256(note).hexdigest()), b"changed in the bucket"
    )
    client = _server_over(store, tmp_path)

    for answer in (
        client.post("/v0/evidence", json={"run_id": run_id}),
        client.post(f"/v0/seal/{run_id}/verify"),
    ):
        assert answer.status_code == 500, answer.text
        assert answer.json()["error"]["code"] == "capsule_integrity_failed"
    assert evidence._BUNDLES == {}
    assert list(store.staging_dir.glob("materialized-*")) == []


def test_a_bucket_without_object_lock_stops_a_store_that_requires_it(
    store: S3CapsuleStore, tmp_path: Path
) -> None:
    """This bucket was made without Object Lock: the check must refuse, and write nothing."""
    from novafabric.server.capsule_store import CapsuleStoreUnsupportedError

    before = sorted(store._objects.list_keys(""))
    strict = S3CapsuleStore(
        store._objects,
        prefix="t/strict",
        staging_dir=tmp_path / "strict",
        require_object_lock=True,
    )

    with pytest.raises((CapsuleStoreUnsupportedError, CapsuleStoreUnavailableError)) as raised:
        strict.check()

    print("object lock check on SeaweedFS:", type(raised.value).__name__, raised.value)
    assert sorted(store._objects.list_keys("")) == before



class _WithoutLock:
    """The real gateway for a bucket without Object Lock: only the lock is made up.

    The body and its checksum reach the gateway exactly as the adapter sent them.
    """

    def __init__(self, client: Any) -> None:
        self._client = client
        self._until: Any = None

    def put_object(self, **request: Any) -> dict[str, Any]:
        request.pop("ObjectLockMode")
        self._until = request.pop("ObjectLockRetainUntilDate")
        return {"VersionId": "none", **self._client.put_object(**request)}

    def get_object_retention(self, **_request: Any) -> dict[str, Any]:
        return {"Retention": {"Mode": "COMPLIANCE", "RetainUntilDate": self._until}}


def test_the_worm_adapter_sends_a_checksum_the_gateway_accepts(
    seaweedfs_s3_endpoint: str,
) -> None:
    """The object capsule store's S3 adapter, not the server's store. Object Lock is not tested."""
    import base64

    from botocore.exceptions import ClientError

    from novafabric.object_capsule_store.cas import compute_sha256
    from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

    client = _client(seaweedfs_s3_endpoint)
    key, body = f"worm/{uuid.uuid4().hex}", b"capsule bytes"
    address = compute_sha256(body)
    # The gateway does check the header: the content address is not the body's SHA-256.
    with pytest.raises(ClientError) as refused:
        client.put_object(
            Bucket=_BUCKET,
            Key=key,
            Body=body,
            ChecksumSHA256=base64.b64encode(bytes.fromhex(address)).decode(),
        )
    assert refused.value.response["Error"]["Code"] == "BadDigest"

    S3WormAdapter(bucket=_BUCKET, client=_WithoutLock(client)).put_object(key, body, address, 1)

    assert client.get_object(Bucket=_BUCKET, Key=key)["Body"].read() == body
