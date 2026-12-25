"""``GET /api/storage/stats`` says whether this server can rebuild the metadata DB.

The Storage tab offers the rebuild only then. The field is a convenience for the page: the
route's own refusal of the in-memory ``local`` backend is the control, and is tested here too.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _paths  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "rebuild-source-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
BUCKET = "a-private-bucket-name"
ENDPOINT = "http://store.internal.example:9000"
SETTINGS = (
    "NOVA_OCS_BACKEND", "NOVA_S3_BUCKET", "NOVA_S3_ENDPOINT_URL", "NOVA_S3_ACCESS_KEY",
    "NOVA_S3_SECRET_KEY", "NOVA_OBJECT_STORE_PATH", "NOVA_OBJECT_STORE_BACKEND",
)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
        )
    )


def _stats(client: TestClient) -> dict[str, Any]:
    answer = client.get("/api/storage/stats", headers=HEADERS)
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.mark.parametrize(
    ("settings", "source"),
    [
        ({}, {"configured": False, "backend": "local"}),
        ({"NOVA_OCS_BACKEND": ""}, {"configured": False, "backend": "local"}),
        ({"NOVA_OCS_BACKEND": "local"}, {"configured": False, "backend": "local"}),
        # A bucket alone selects no backend: the route would still use `local`.
        ({"NOVA_S3_BUCKET": BUCKET}, {"configured": False, "backend": "local"}),
        # Durable kinds that this environment cannot open.
        ({"NOVA_OCS_BACKEND": "s3"}, {"configured": False, "backend": "s3"}),
        (
            {"NOVA_OCS_BACKEND": "minio", "NOVA_S3_BUCKET": BUCKET},
            {"configured": False, "backend": "minio"},
        ),
        (
            {"NOVA_OCS_BACKEND": "gcs", "NOVA_S3_BUCKET": BUCKET},
            {"configured": False, "backend": "gcs"},
        ),
        (
            {"NOVA_OCS_BACKEND": "azure_blob", "NOVA_S3_BUCKET": BUCKET},
            {"configured": False, "backend": "azure_blob"},
        ),
        (
            {"NOVA_OCS_BACKEND": "s3", "NOVA_S3_BUCKET": BUCKET},
            {"configured": True, "backend": "s3"},
        ),
        *(
            (
                {
                    "NOVA_OCS_BACKEND": kind,
                    "NOVA_S3_BUCKET": BUCKET,
                    "NOVA_S3_ENDPOINT_URL": ENDPOINT,
                },
                {"configured": True, "backend": kind},
            )
            for kind in ("minio", "ceph_rgw")
        ),
    ],
)
def test_the_stats_say_whether_a_rebuild_source_is_configured(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, str],
    source: dict[str, Any],
) -> None:
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert _stats(client)["rebuild_source"] == source


def test_the_field_carries_no_bucket_url_path_or_secret(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key_id, key = "id-" + "one", "hidden-" + "word"
    monkeypatch.setenv("NOVA_OCS_BACKEND", "minio")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", ENDPOINT)
    monkeypatch.setenv("NOVA_S3_ACCESS_KEY", key_id)
    monkeypatch.setenv("NOVA_S3_SECRET_KEY", key)
    monkeypatch.setenv("NOVA_OBJECT_STORE_PATH", str(tmp_path / "store"))
    stats = _stats(client)
    assert set(stats["rebuild_source"]) == {"configured", "backend"}
    text = json.dumps(stats)
    for private in (BUCKET, ENDPOINT, "store.internal.example", key_id, key, str(tmp_path)):
        assert private not in text


def test_a_backend_nobody_knows_is_not_repeated(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A URL or a key pasted into the wrong variable must not reach the page."""
    monkeypatch.setenv("NOVA_OCS_BACKEND", f"https://user:pw@{BUCKET}.example")
    stats = _stats(client)
    assert stats["rebuild_source"] == {"configured": False, "backend": None}
    assert BUCKET not in json.dumps(stats)


def test_the_field_is_there_also_when_the_stats_cannot_be_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Path:
        raise OSError("no such store")

    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setattr(_paths, "object_store_dir", broken)
    stats = _stats(client)
    assert stats["error"] == "could not load stats"
    assert stats["rebuild_source"] == {"configured": True, "backend": "s3"}


@pytest.mark.parametrize("body", [{}, {"backend": "local"}])
def test_the_route_still_refuses_the_local_backend(
    client: TestClient, tmp_path: Path, body: dict[str, str]
) -> None:
    """Whatever the page shows: a client that sends the request anyway gets the refusal."""
    answer = client.post(
        "/api/admin/rebuild-metadata-db", headers=HEADERS, json={"confirmed": True, **body}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["ok"] is False
    assert "in-memory test adapter" in answer.json()["error"]
    assert not list(tmp_path.rglob("nova-metadata-rebuild.db"))
