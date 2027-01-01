"""The S3-compatible server capsule store, against an in-process bucket."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule, tree, verifies  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._paths import default_capsule_dir  # noqa: E402
from novafabric._safe_path import UnsafePathSegmentError  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleAlreadyStoredError,
    CapsuleNotSealedError,
    CapsuleNotStoredError,
    CapsuleRejectedError,
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
    CapsuleStoreUnsupportedError,
)
from novafabric.server.config import (  # noqa: E402
    ServerConfig,
    UnpartitionedStoreError,
    check_multi_org_shared_store,
)
from novafabric.server.ingest import SPOOL_DIR_NAME, SPOOL_REAP_GRACE_S  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402
from novafabric.server.s3_capsule_store import S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeClientError, FakeS3  # noqa: E402

RUN_ID = "run-a"
COMMIT = "nova/commits/run-a.json"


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


def _staged(tmp_path: Path, name: str = "staged", *, run_id: str = RUN_ID, note: str = "") -> Path:
    path = tmp_path / name / run_id
    path.parent.mkdir(parents=True)
    sealed_capsule(path, {"logs/note.txt": note or "one"})
    return path


def _run_id(capsule: Path) -> str:
    import yaml

    return str(yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"])


def _leftovers(store: S3CapsuleStore) -> list[Path]:
    return list(store.staging_dir.iterdir()) if store.staging_dir.exists() else []


# ---------- publish and read ----------


def test_publish_then_materialize_returns_the_same_sealed_bytes(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    (staged / "empty-dir").mkdir()
    before = tree(staged)

    assert store.publish(staged, run_id) is None

    assert not staged.exists()
    assert store.exists(run_id)
    assert store.has_capsule(run_id)
    with store.materialize(run_id) as cdir:
        assert cdir.name == run_id
        assert tree(cdir) == before
        assert verifies(cdir)
    assert _leftovers(store) == []


@pytest.mark.parametrize("how", ["unsealed", "edited"])
def test_only_a_capsule_with_a_verifying_seal_is_stored(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, how: str
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    if how == "unsealed":
        shutil.rmtree(staged / ".seal")
    else:
        (staged / "model-calls.jsonl").write_text('{"edited": true}\n')

    with pytest.raises(CapsuleNotSealedError):
        store.publish(staged, run_id)

    assert bucket.objects == {}
    assert staged.is_dir()


def test_a_link_in_the_tree_is_not_stored(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged = _staged(tmp_path)
    (staged / "link").symlink_to(tmp_path)

    with pytest.raises(CapsuleRejectedError):
        store.publish(staged, _run_id(staged))

    assert bucket.objects == {}


@pytest.mark.parametrize("run_id", ["../escape", "a/b", "", "..", "a\x00b"])
def test_an_unsafe_run_id_never_reaches_the_bucket(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, run_id: str
) -> None:
    for call in (
        lambda: store.publish(tmp_path, run_id),
        lambda: store.exists(run_id),
        lambda: store.has_capsule(run_id),
        lambda: store.materialize(run_id),
    ):
        with pytest.raises(UnsafePathSegmentError):
            call()
    assert bucket.calls == []


def test_a_second_capsule_under_a_stored_run_id_changes_nothing(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    first = _staged(tmp_path)
    run_id = _run_id(first)
    store.publish(first, run_id)
    before = dict(bucket.objects)
    second = _staged(tmp_path, "second", note="two")

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(second, run_id)

    assert bucket.objects == before
    assert second.is_dir()


def test_the_writer_that_loses_a_race_is_told_so(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    commit = f"nova/commits/{run_id}.json"

    def other_writer_wins(operation: str, key: str) -> None:
        if operation == "put" and "/blobs/" in key:
            bucket.objects.setdefault(commit, b"{}")

    bucket.after = other_writer_wins

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(staged, run_id)

    assert bucket.objects[commit] == b"{}"
    assert staged.is_dir()


# ---------- a failing store ----------


def test_a_lost_answer_to_the_commit_is_settled_by_reading_it_back(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)

    def answer_lost(operation: str, key: str) -> None:
        if operation == "put" and "/commits/" in key:
            raise ConnectionError("answer lost")

    bucket.after = answer_lost

    store.publish(staged, run_id)

    assert not staged.exists()
    with store.materialize(run_id) as cdir:
        assert verifies(cdir)


@pytest.mark.parametrize("at", ["/blobs/", "/commits/"])
def test_a_failed_write_stores_no_capsule(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, at: str
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    bucket.fail = lambda op, key: ConnectionError("down") if op == "put" and at in key else None

    with pytest.raises(CapsuleStoreUnavailableError):
        store.publish(staged, run_id)

    assert staged.is_dir()
    bucket.fail = lambda _op, _key: None
    assert not store.exists(run_id)


def test_bytes_that_read_back_wrong_are_never_committed(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)

    def corrupt(operation: str, key: str) -> None:
        if operation == "put" and "/blobs/" in key:
            bucket.objects[key] += b"x"

    bucket.after = corrupt

    with pytest.raises(CapsuleStoreIntegrityError):
        store.publish(staged, run_id)

    assert not any("/commits/" in key for key in bucket.objects)


def test_a_capsule_too_large_for_one_commit_is_refused_before_any_upload(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    monkeypatch.setattr("novafabric.server.s3_capsule_store._MAX_COMMIT_BYTES", 10)

    with pytest.raises(CapsuleRejectedError, match="too many entries"):
        store.publish(staged, run_id)

    assert not any("/blobs/" in key for key in bucket.objects)
    assert staged.is_dir()


def test_a_failed_publish_says_where_files_may_be_left_and_deletes_none(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, caplog: pytest.LogCaptureFixture
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    bucket.fail = (
        lambda op, key: ConnectionError("down") if op == "put" and "/commits/" in key else None
    )

    with pytest.raises(CapsuleStoreUnavailableError):
        store.publish(staged, run_id)

    assert any("/blobs/" in key for key in bucket.objects)
    assert f"nova/blobs/{run_id}/" in caplog.text


def test_an_upload_that_loses_to_another_does_not_promise_a_retry(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, caplog: pytest.LogCaptureFixture
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)

    def another_commits_first(op: str, key: str) -> None:
        if op == "put" and "/commits/" in key:
            bucket.objects.setdefault(key, b"{}")

    bucket.fail = another_commits_first

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(staged, run_id)

    assert "capsule_store_publish_lost" in caplog.text
    assert "capsule_store_publish_failed" not in caplog.text


def test_an_unreachable_store_is_never_reported_as_an_absent_capsule(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    bucket.fail = lambda _op, _key: FakeClientError("NoSuchBucket", 404)

    for call in (
        lambda: store.exists(RUN_ID),
        lambda: store.has_capsule(RUN_ID),
        lambda: store.materialize(RUN_ID),
        lambda: list(store.scan_manifests()),
    ):
        with pytest.raises(CapsuleStoreUnavailableError):
            call()


def test_materialize_of_an_unknown_run_id(bucket: FakeS3, store: S3CapsuleStore) -> None:
    assert not store.exists(RUN_ID)
    with pytest.raises(CapsuleNotStoredError):
        store.materialize(RUN_ID)


@pytest.mark.parametrize("damage", ["missing", "changed", "longer", "commit", "swapped"])
def test_a_damaged_capsule_is_refused_not_served(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, damage: str
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    store.publish(staged, run_id)
    commit_key = f"nova/commits/{run_id}.json"
    blob = next(k for k in sorted(bucket.objects) if "/blobs/" in k)
    if damage == "missing":
        del bucket.objects[blob]
    elif damage == "changed":
        bucket.objects[blob] = b"X" * len(bucket.objects[blob])
    elif damage == "longer":
        bucket.objects[blob] += b"x" * 10_000
    elif damage == "commit":
        bucket.objects[commit_key] = b"not json"
    else:  # the commit of this run id copied under another one
        commit_key = "nova/commits/other.json"
        bucket.objects[commit_key] = bucket.objects[f"nova/commits/{run_id}.json"]
        run_id = "other"

    with pytest.raises(CapsuleStoreIntegrityError):
        store.materialize(run_id)

    assert _leftovers(store) == []


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd", "a/../../outside", "a\\b"])
def test_a_commit_cannot_name_a_path_outside_the_capsule(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore, path: str
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    store.publish(staged, run_id)
    key = f"nova/commits/{run_id}.json"
    commit = json.loads(bucket.objects[key])
    commit["files"][0]["path"] = path
    bucket.objects[key] = json.dumps(commit).encode()

    with pytest.raises(CapsuleStoreIntegrityError):
        store.materialize(run_id)

    assert not (tmp_path / "staging" / "outside").exists()
    assert not (tmp_path / "outside").exists()


def test_a_capsule_rewritten_in_the_bucket_fails_its_seal(
    tmp_path: Path, bucket: FakeS3, store: S3CapsuleStore
) -> None:
    """Bytes and commit that agree with each other are still not the sealed capsule."""
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    store.publish(staged, run_id)
    key = f"nova/commits/{run_id}.json"
    commit = json.loads(bucket.objects[key])
    entry = next(f for f in commit["files"] if f["path"] == "model-calls.jsonl")
    forged = b'{"forged": true}\n'
    entry.update(sha256=hashlib.sha256(forged).hexdigest(), size=len(forged))
    bucket.objects[f"nova/blobs/{run_id}/{entry['sha256']}"] = forged
    bucket.objects[key] = json.dumps(commit).encode()

    with pytest.raises(CapsuleStoreIntegrityError):
        store.materialize(run_id)


# ---------- start-up check ----------


def test_check_accepts_a_store_that_refuses_a_second_create(
    bucket: FakeS3, store: S3CapsuleStore
) -> None:
    store.check()

    assert bucket.objects == {}


def test_check_refuses_a_store_that_overwrites_on_a_conditional_create(
    bucket: FakeS3, store: S3CapsuleStore
) -> None:
    bucket.honours_if_none_match = False

    with pytest.raises(CapsuleStoreUnsupportedError):
        store.check()


# ---------- through the API ----------


def _zip_of(capsule: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(capsule.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(capsule).as_posix())
    return buf.getvalue()


def _app(tmp_path: Path, **capsule_store: object) -> TestClient:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence", **capsule_store},
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def _upload(client: TestClient, capsule: Path):  # type: ignore[no-untyped-def]
    files = {"capsule": ("c.zip", _zip_of(capsule), "application/zip")}
    return client.post("/v0/capsules", files=files)


def test_ingest_get_and_list_serve_from_the_bucket_only(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _app(tmp_path)
    staged = _staged(tmp_path)
    run_id = _run_id(staged)

    assert _upload(client, staged).status_code == 201

    assert f"nova/commits/{run_id}.json" in bucket.objects
    assert not (home / "capsules" / run_id).exists()
    assert client.get(f"/v0/capsules/{run_id}").json()["run_id"] == run_id
    assert [r["run_id"] for r in client.get("/v0/capsules").json()["items"]] == [run_id]
    legacy = client.get("/v0/capsules", params={"cursor": encode_cursor(0)})
    assert [r["run_id"] for r in legacy.json()["items"]] == [run_id]
    assert _upload(client, staged).status_code == 409
    assert client.get("/v0/capsules/nothing").status_code == 404
    assert not list((home / "capsules" / ".ingest-tmp").iterdir())


def test_the_list_follows_the_bucket_and_keeps_local_runs_apart(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _app(tmp_path)
    local = home / "capsules" / "local-run"
    local.mkdir(parents=True)
    (local / "capsule.yaml").write_text("run_id: local-run\n")
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    assert _upload(client, staged).status_code == 201
    assert [r["run_id"] for r in client.get("/v0/capsules").json()["items"]] == [run_id]
    assert client.get("/v0/capsules/local-run").status_code == 404

    del bucket.objects[f"nova/commits/{run_id}.json"]

    assert client.get("/v0/capsules").json()["items"] == []


def test_a_damaged_capsule_stays_in_the_list_and_is_not_served(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _app(tmp_path)
    bucket.objects["nova/commits/broken.json"] = b"not json"

    items = client.get("/v0/capsules").json()["items"]

    assert [(r["run_id"], r["status"]) for r in items] == [("broken", "unreadable")]
    answer = client.get("/v0/capsules/broken")
    assert answer.status_code == 500
    assert answer.json()["error"]["code"] == "capsule_integrity_failed"


def test_a_manifest_the_index_cannot_hold_does_not_take_the_list_down(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _app(tmp_path)
    manifest = b"run_id: odd\nstatus: {a: 1}\n"
    digest = hashlib.sha256(manifest).hexdigest()
    bucket.objects[f"nova/blobs/odd/{digest}"] = manifest
    bucket.objects["nova/commits/odd.json"] = json.dumps(
        {
            "format": 1,
            "run_id": "odd",
            "publish_id": "x",
            "directories": [],
            "files": [{"path": "capsule.yaml", "size": len(manifest), "sha256": digest}],
        }
    ).encode()

    items = client.get("/v0/capsules").json()["items"]

    assert [(r["run_id"], r["status"]) for r in items] == [("odd", "unreadable")]


def test_an_outage_is_a_503_and_leaves_nothing_behind(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _app(tmp_path)
    staged = _staged(tmp_path)
    bucket.fail = lambda _op, _key: ConnectionError("secret-endpoint.internal refused")

    for answer in (
        _upload(client, staged),
        client.get(f"/v0/capsules/{RUN_ID}"),
        client.get("/v0/capsules"),
    ):
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "capsule_store_unavailable"
        assert "secret-endpoint" not in answer.text
    assert not (home / "capsules" / _run_id(staged)).exists()


def test_an_unsealed_upload_is_refused(tmp_path: Path, bucket: FakeS3, home: Path) -> None:
    client = _app(tmp_path)
    staged = _staged(tmp_path)
    shutil.rmtree(staged / ".seal")

    answer = _upload(client, staged)

    assert answer.status_code == 422
    assert answer.json()["error"]["code"] == "capsule_not_sealed"
    assert bucket.objects == {}


def test_a_broken_seal_is_refused_here_not_stored_and_flagged(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    """A filesystem server stores such an upload and sets ``seal_invalid``."""
    client = _app(tmp_path)
    intact = _staged(tmp_path, "one")
    edited = _staged(tmp_path, "two", run_id="run-b")
    (edited / "logs" / "note.txt").write_text("edited after sealing\n")

    refused = _upload(client, edited)

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "capsule_not_sealed"
    assert bucket.objects == {}

    stored = _upload(client, intact)

    assert stored.status_code == 201, stored.text
    assert "seal_invalid" not in stored.json()
    assert "seal_invalid" not in client.get(f"/v0/capsules/{_run_id(intact)}").json()


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("DELETE", "/v0/capsules/local-run", None),
        ("POST", "/v0/capsules/bulk-delete", {"run_ids": ["local-run"]}),
        ("POST", "/v0/capsules/local-run/scores", {}),
        ("POST", "/v0/replays", {"run_id": "local-run"}),
        ("GET", "/v0/runs/suggest-register", None),
        ("GET", "/v0/usage", None),
    ],
)
def test_routes_that_work_on_a_capsule_directory_are_refused(
    tmp_path: Path, bucket: FakeS3, home: Path, method: str, url: str, body: object
) -> None:
    client = _app(tmp_path)
    local = home / "capsules" / "local-run"
    local.mkdir(parents=True)
    (local / "capsule.yaml").write_text("run_id: local-run\n")

    answer = client.request(method, url, json=body)

    assert answer.status_code == 501, answer.text
    assert answer.json()["error"]["code"] == "unsupported_with_object_store"
    assert (local / "capsule.yaml").exists()


def test_a_copy_left_by_a_killed_server_is_removed_at_a_later_start(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    staging = default_capsule_dir() / SPOOL_DIR_NAME
    old, new = staging / "materialized-old", staging / "materialized-new"
    for copy in (old, new):
        (copy / RUN_ID).mkdir(parents=True)
        (copy / RUN_ID / "capsule.yaml").write_text("run_id: run-a\n", encoding="utf-8")
    an_age_ago = time.time() - SPOOL_REAP_GRACE_S - 60
    os.utime(old, (an_age_ago, an_age_ago))

    with _app(tmp_path):
        pass

    assert not old.exists()
    assert new.exists()  # another worker's request may still be reading it


def test_a_bucket_that_cannot_be_reached_stops_the_start(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    bucket.fail = lambda _op, _key: ConnectionError("down")

    with pytest.raises(CapsuleStoreUnavailableError):
        _app(tmp_path)


# ---------- configuration ----------


def test_the_filesystem_is_the_default_and_needs_no_bucket(tmp_path: Path, home: Path) -> None:
    config = ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True)
    app = create_app(config)

    assert config.capsule_store.backend == "filesystem"
    assert getattr(app.state, "capsule_store", None) is None
    assert deps.require_local_capsules(config) is None


def test_s3_is_selected_by_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND", "s3")
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_BUCKET", "evidence")
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_PREFIX", "team/prod")
    monkeypatch.setenv("NOVAFABRIC_SERVER_CAPSULE_STORE_ENDPOINT_URL", "https://s3.example.org")

    store = ServerConfig().capsule_store

    assert (store.backend, store.bucket, store.prefix, store.endpoint_url) == (
        "s3", "evidence", "team/prod", "https://s3.example.org"
    )


def test_s3_variables_alone_select_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", "https://s3.example.org")
    monkeypatch.setenv("NOVA_S3_BUCKET", "evidence")

    assert ServerConfig().capsule_store.backend == "filesystem"


@pytest.mark.parametrize(
    "block",
    [
        {"backend": "gcs"},
        {"backend": "s3"},
        {"backend": "s3", "bucket": "b", "prefix": "../up"},
        {"backend": "s3", "bucket": "b", "prefix": "a//b"},
        {"backend": "s3", "bucket": "b", "endpoint_url": "http://store.internal:8333"},
        {"backend": "s3", "bucket": "b", "endpoint_url": "https://user:pw@store.internal"},
        {"backend": "s3", "bucket": "b", "endpoint_url": "ftp://store.internal"},
    ],
)
def test_a_bad_capsule_store_block_is_refused(block: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ServerConfig(capsule_store=block)


@pytest.mark.parametrize(
    "block",
    [
        {"endpoint_url": "http://127.0.0.1:8333"},
        {"endpoint_url": "http://localhost:8333"},
        {"endpoint_url": "http://store:8333", "allow_insecure_endpoint": True},
    ],
)
def test_a_plain_http_endpoint_needs_loopback_or_an_opt_in(block: dict[str, object]) -> None:
    ServerConfig(capsule_store={"backend": "s3", "bucket": "b", **block})


@pytest.mark.parametrize(
    "extra",
    [
        {"rate_limits": {"enabled": True, "quota": {"max_capsules_hard": 5}}},
        {"rate_limits": {"enabled": True}, "usage": {"metering_enabled": True}},
    ],
)
def test_quotas_and_metering_of_the_local_directory_stop_the_start(
    tmp_path: Path, bucket: FakeS3, home: Path, extra: dict[str, object]
) -> None:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store={"backend": "s3", "bucket": "evidence"},
        **extra,
    )

    with pytest.raises(ValueError, match="s3 capsule store"):
        create_app(config)


def test_more_than_one_organization_is_refused_even_when_acknowledged(tmp_path: Path) -> None:
    config = ServerConfig(
        capsule_store={"backend": "s3", "bucket": "b"}, i_accept_shared_capsule_store=True
    )

    check_multi_org_shared_store(config, 1)
    with pytest.raises(UnpartitionedStoreError, match="s3 capsule store"):
        check_multi_org_shared_store(config, 2)
