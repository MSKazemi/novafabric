"""One tenant must not reach another's capsules through the S3 capsule store.

The store is not partitioned by organization, so the only isolation it can offer is
that there is ONE organization (the server refuses to start with more) and that
nothing a request names can leave its own key prefix. Both are tested here, with
two stores sharing one bucket as the "other tenant".
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from _sealed_capsule import seal_home, sealed_capsule, tree  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._safe_path import UnsafePathSegmentError  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleAlreadyStoredError,
    CapsuleNotStoredError,
)
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.s3_capsule_store import S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeS3  # noqa: E402


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3(page_size=3)
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: fake)
    return fake


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    seal_home(path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return path


def _store(tmp_path: Path, prefix: str, name: str) -> S3CapsuleStore:
    return S3CapsuleStore(
        NovaObjectStore(bucket="evidence"), prefix=prefix, staging_dir=tmp_path / name
    )


def _capsule(tmp_path: Path, name: str, note: str) -> tuple[Path, str]:
    import yaml

    path = tmp_path / name / "capsule"
    path.parent.mkdir(parents=True)
    sealed_capsule(path, {"logs/note.txt": note})
    return path, str(yaml.safe_load((path / "capsule.yaml").read_text())["run_id"])


# ---------- the organization rule holds while the server runs ----------


def _client(tmp_path: Path, **capsule_store: object) -> TestClient:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        capsule_store=dict(capsule_store) or {"backend": "filesystem"},
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def test_a_second_organization_cannot_be_created_while_capsules_are_in_a_bucket(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    with _client(tmp_path, backend="s3", bucket="evidence") as client:  # runs the start-up
        before = client.get("/v0/orgs").json()["orgs"]
        assert len(before) == 1  # the default organization

        answer = client.post("/v0/orgs", json={"slug": "other", "name": "Other"})

        assert answer.status_code == 501, answer.text
        assert answer.json()["error"]["code"] == "unsupported_with_object_store"
        assert client.get("/v0/orgs").json()["orgs"] == before


def test_the_filesystem_store_still_creates_organizations_when_acknowledged(
    tmp_path: Path, home: Path
) -> None:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        insecure_no_auth=True,
        i_accept_shared_capsule_store=True,
    )
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        answer = client.post("/v0/orgs", json={"slug": "other", "name": "Other"})

        assert answer.status_code == 201, answer.text


# ---------- another tenant cannot overwrite, read or list ----------


def test_an_upload_under_a_stored_run_id_changes_no_object(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    store = _store(tmp_path, "nova", "staging")
    original, run_id = _capsule(tmp_path, "a", "tenant A")
    store.publish(original, run_id)
    before = dict(bucket.objects)
    intruder, other_id = _capsule(tmp_path, "b", "tenant B")
    assert other_id == run_id  # the corpus uses one run id: the worst case for a mix-up

    with pytest.raises(CapsuleAlreadyStoredError):
        store.publish(intruder, run_id)

    assert bucket.objects == before


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [("team", "team/blobs"), ("team", "team/commits"), ("team/a", "team/ab"), ("nova", "nova2")],
)
def test_stores_sharing_a_bucket_never_see_each_others_capsules(
    tmp_path: Path, bucket: FakeS3, home: Path, mine: str, theirs: str
) -> None:
    store_a = _store(tmp_path, mine, "sa")
    store_b = _store(tmp_path, theirs, "sb")
    capsule_a, run_a = _capsule(tmp_path, "a", "tenant A")
    capsule_b, run_b = _capsule(tmp_path, "b", "tenant B")
    assert run_a == run_b
    before_a = tree(capsule_a)
    store_a.publish(capsule_a, run_a)
    keys_a = set(bucket.objects)
    store_b.publish(capsule_b, run_b)  # same run id, other store: must be its own capsule
    keys_b = set(bucket.objects) - keys_a

    assert keys_a
    assert keys_b
    assert keys_a.isdisjoint(keys_b)
    assert all(k.startswith(f"{mine}/") for k in keys_a)
    assert all(k.startswith(f"{theirs}/") for k in keys_b)
    assert [m["run_id"] for m in store_a.scan_manifests()] == [run_a]
    assert [m["run_id"] for m in store_b.scan_manifests()] == [run_b]
    with store_a.materialize(run_a) as cdir:
        assert tree(cdir) == before_a  # A still reads A's bytes, not B's


def test_a_store_does_not_list_what_another_prefix_holds(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    store_a = _store(tmp_path, "team", "sa")
    store_b = _store(tmp_path, "team/commits", "sb")
    capsule_b, run_b = _capsule(tmp_path, "b", "tenant B")
    store_b.publish(capsule_b, run_b)

    assert list(store_a.scan_manifests()) == []
    assert not store_a.exists(run_b)
    with pytest.raises(CapsuleNotStoredError):
        store_a.materialize(run_b)


# ---------- object keys cannot leave the prefix ----------

NASTY = [
    "..", ".", "a/b", "a\\b", "../other/commits/x", "/abs", "a\x00b", "", " ", "a b/c",
    "%2e%2e", "x/../y", "C:x", "a" * 400,
]


@pytest.mark.parametrize("run_id", NASTY)
def test_a_run_id_that_is_not_one_segment_never_reaches_the_bucket(
    tmp_path: Path, bucket: FakeS3, home: Path, run_id: str
) -> None:
    store = _store(tmp_path, "nova", "staging")

    for call in (
        lambda: store.exists(run_id),
        lambda: store.has_capsule(run_id),
        lambda: store.materialize(run_id),
    ):
        try:
            call()
        except (UnsafePathSegmentError, CapsuleNotStoredError):
            pass
    # Whatever was asked, the only keys a request could touch sit under the prefix.
    assert all(key.startswith("nova/") for _op, key in bucket.calls)
    assert not [c for c in bucket.calls if c[0] == "put"]


def test_keys_of_one_run_are_one_segment_below_the_prefix(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    store = _store(tmp_path, "nova", "staging")
    capsule, run_id = _capsule(tmp_path, "a", "one")

    store.publish(capsule, run_id)

    for key in bucket.objects:
        head, _, rest = key.partition("/")
        assert head == "nova"
        kind, _, tail = rest.partition("/")
        assert kind in ("blobs", "commits")
        if kind == "commits":
            assert tail == f"{run_id}.json"
        else:
            assert tail.split("/")[0] == run_id
            assert tail.count("/") == 1


def _zip_of(capsule: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(capsule.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(capsule).as_posix())
    return buf.getvalue()


def test_an_api_request_cannot_name_another_runs_objects(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    client = _client(tmp_path, backend="s3", bucket="evidence")
    capsule, run_id = _capsule(tmp_path, "a", "tenant A")
    uploaded = client.post(
        "/v0/capsules", files={"capsule": ("c.zip", _zip_of(capsule), "application/zip")}
    )
    assert uploaded.status_code == 201, uploaded.text

    for url in (
        "/v0/capsules/..%2fcommits%2f" + run_id,
        "/v0/capsules/" + run_id + "%2f..%2f" + run_id,
        "/v0/capsules/" + run_id + ".json",
    ):
        answer = client.get(url)
        assert answer.status_code in (400, 404), (url, answer.text)
    assert client.post("/v0/evidence", json={"run_id": "../" + run_id}).status_code in (400, 422)
    assert client.post("/v0/seal/..%2f" + run_id + "/verify").status_code in (400, 404)
