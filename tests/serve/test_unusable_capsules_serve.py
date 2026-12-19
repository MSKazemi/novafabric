"""The dashboard's query surfaces skip a capsule they cannot index, and name it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}
SKIPPED = {"total": 1, "capsule_ids": ["bad-bare"]}


def _write(base: Path, name: str, **extra: str) -> None:
    capsule = base / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": "0.1.0", "run_id": name, "status": "success", **extra}
        )
    )


@pytest.fixture
def store(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    _write(base, "good-a", created_at="2026-09-20T00:00:00+00:00")
    _write(base, "bad-bare")
    return base


@pytest.fixture
def client(store: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        token=VALID_TOKEN, capsule_dir=store, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def test_query_panel_answers_and_names_the_skipped_capsule(client: TestClient) -> None:
    resp = client.post(
        "/api/query", headers=HEADERS, json={"q": json.dumps({"select": ["count()"]})}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["rows"] == [{"count()": 1}]
    assert resp.json()["unusable_capsules"] == SKIPPED


def test_filter_runs_lists_the_good_runs_and_is_not_complete(client: TestClient) -> None:
    resp = client.get("/api/filter/runs", params={"f": "status:success"}, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["run_id"] for item in body["items"]] == ["good-a"]
    assert body["unusable_capsules"] == SKIPPED
    assert body["complete"] is False


def test_filter_suggestions_still_answer(client: TestClient) -> None:
    resp = client.get(
        "/api/filter/suggest", params={"dimension": "status", "since": "3650d"}, headers=HEADERS
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["values"] == ["success"]
    assert resp.json()["unusable_capsules"] == SKIPPED


def test_a_clean_store_adds_no_field(client: TestClient, store: Path) -> None:
    (store / "bad-bare" / "capsule.yaml").unlink()
    body = client.get("/api/filter/runs", params={"f": ""}, headers=HEADERS).json()
    assert "unusable_capsules" not in body
    assert body["complete"] is True
