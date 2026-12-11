"""Tests for B-2 KG entity-queue REST API endpoints.

Covers:
  GET  /api/kg/entity-queue          — list pending ReviewItems
  GET  /api/kg/entity-queue/stats    — pending/approved/rejected counts
  POST /api/kg/entity-queue/{id}/approve
  POST /api/kg/entity-queue/{id}/reject
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterator

import pytest

fastapi_installed = pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.auth import token_fingerprint  # noqa: E402

VALID_TOKEN = "test-token-entity-queue-0001"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def queue_db(tmp_path: Path) -> Path:
    return tmp_path / ".nova" / "kg" / "review_queue.db"


@pytest.fixture
def client(
    capsule_dir: Path, tmp_path: Path, queue_db: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    # Point the serve app at our tmp queue db
    monkeypatch.setenv("NOVA_KG_QUEUE_DB", str(queue_db))
    app = create_app(
        capsule_dir=capsule_dir,
        token=VALID_TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def _pre_enqueue(queue_db: Path, aliases: list[str]) -> list[str]:
    """Helper: enqueue items directly into SQLite before hitting API."""
    from novafabric.kg.review_queue import HumanReviewQueueWriter, ReviewItem

    q = HumanReviewQueueWriter(db_path=queue_db)
    ids: list[str] = []
    for alias in aliases:
        item = ReviewItem(alias=alias, entity_type="model", confidence=0.3)
        q.enqueue(item)
        ids.append(item.item_id)
    q.close()
    return ids


# ---------------------------------------------------------------------------
# GET /api/kg/entity-queue
# ---------------------------------------------------------------------------


def test_entity_queue_list_empty(client: TestClient) -> None:
    """GET /api/kg/entity-queue returns ok=True and empty items list."""
    r = client.get("/api/kg/entity-queue", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["count"] == 0
    assert data["items"] == []


def test_entity_queue_list_returns_pending_items(
    client: TestClient, queue_db: Path
) -> None:
    """GET /api/kg/entity-queue returns enqueued items."""
    _pre_enqueue(queue_db, ["mystery-model-a", "mystery-model-b"])
    r = client.get("/api/kg/entity-queue", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    aliases = {i["alias"] for i in data["items"]}
    assert aliases == {"mystery-model-a", "mystery-model-b"}


def test_entity_queue_list_requires_auth(client: TestClient) -> None:
    """GET /api/kg/entity-queue rejects requests without a valid token."""
    r = client.get("/api/kg/entity-queue", headers=H)
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# GET /api/kg/entity-queue/stats
# ---------------------------------------------------------------------------


def test_entity_queue_stats_empty(client: TestClient) -> None:
    """GET /api/kg/entity-queue/stats returns all-zero counts."""
    r = client.get("/api/kg/entity-queue/stats", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["pending"] == 0
    assert data["approved"] == 0
    assert data["rejected"] == 0


def test_entity_queue_stats_after_enqueue(
    client: TestClient, queue_db: Path
) -> None:
    """Stats reflect enqueued items."""
    _pre_enqueue(queue_db, ["stat-model"])
    r = client.get("/api/kg/entity-queue/stats", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["pending"] == 1


# ---------------------------------------------------------------------------
# POST /api/kg/entity-queue/{item_id}/approve
# ---------------------------------------------------------------------------


def test_entity_queue_approve(client: TestClient, queue_db: Path) -> None:
    """POST /approve sets status to approved."""
    ids = _pre_enqueue(queue_db, ["approve-model"])
    item_id = ids[0]

    r = client.post(
        f"/api/kg/entity-queue/{item_id}/approve",
        headers=AUTH_HEADERS,
        json={"canonical": "gpt-4o", "resolved_by": "test-reviewer"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["item_id"] == item_id
    assert data["canonical"] == "gpt-4o"

    # Verify via stats
    r2 = client.get("/api/kg/entity-queue/stats", headers=AUTH_HEADERS)
    stats = r2.json()
    assert stats["approved"] == 1
    assert stats["pending"] == 0


def test_entity_queue_approve_missing_canonical(
    client: TestClient, queue_db: Path
) -> None:
    """POST /approve without canonical returns 422."""
    ids = _pre_enqueue(queue_db, ["bad-approve"])
    r = client.post(
        f"/api/kg/entity-queue/{ids[0]}/approve",
        headers=AUTH_HEADERS,
        json={"resolved_by": "tester"},
    )
    assert r.status_code == 422


def test_entity_queue_approve_requires_auth(client: TestClient) -> None:
    """POST /approve rejects unauthenticated requests."""
    r = client.post(
        "/api/kg/entity-queue/some-id/approve",
        headers=H,
        json={"canonical": "x"},
    )
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# POST /api/kg/entity-queue/{item_id}/reject
# ---------------------------------------------------------------------------


def test_entity_queue_reject(client: TestClient, queue_db: Path) -> None:
    """POST /reject sets status to rejected."""
    ids = _pre_enqueue(queue_db, ["reject-model"])
    item_id = ids[0]

    r = client.post(
        f"/api/kg/entity-queue/{item_id}/reject",
        headers=AUTH_HEADERS,
        json={"resolved_by": "reviewer"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["status"] == "rejected"

    # Verify via stats
    r2 = client.get("/api/kg/entity-queue/stats", headers=AUTH_HEADERS)
    stats = r2.json()
    assert stats["rejected"] == 1
    assert stats["pending"] == 0


def test_entity_queue_reject_requires_auth(client: TestClient) -> None:
    """POST /reject rejects unauthenticated requests."""
    r = client.post(
        "/api/kg/entity-queue/some-id/reject",
        headers=H,
        json={},
    )
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# resolved_by
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("claimed", [{"resolved_by": "someone-else"}, {}])
def test_resolved_by_is_the_calling_token(
    client: TestClient, queue_db: Path, action: str, claimed: dict[str, str]
) -> None:
    (item_id,) = _pre_enqueue(queue_db, [f"{action}-who"])

    r = client.post(
        f"/api/kg/entity-queue/{item_id}/{action}",
        headers=AUTH_HEADERS,
        json={"canonical": "gpt-4o", **claimed},
    )

    assert r.status_code == 200, r.text
    with closing(sqlite3.connect(queue_db)) as conn:
        (recorded,) = conn.execute(
            "SELECT resolved_by FROM entity_review_queue WHERE item_id = ?", (item_id,)
        ).fetchone()
    assert recorded == f"serve:{token_fingerprint(VALID_TOKEN)}"


# ---------------------------------------------------------------------------
# Nothing to resolve
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_unknown_item_is_404(client: TestClient, queue_db: Path, action: str) -> None:
    _pre_enqueue(queue_db, ["someone-else-pending"])

    r = client.post(
        f"/api/kg/entity-queue/no-such-item/{action}",
        headers=AUTH_HEADERS,
        json={"canonical": "gpt-4o"},
    )

    assert r.status_code == 404, r.text
    assert "no-such-item" in r.json()["detail"]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_resolved_item_is_404_and_keeps_its_resolution(
    client: TestClient, queue_db: Path, action: str
) -> None:
    (item_id,) = _pre_enqueue(queue_db, [f"{action}-twice"])
    url = f"/api/kg/entity-queue/{item_id}"
    first = client.post(f"{url}/approve", headers=AUTH_HEADERS, json={"canonical": "first"})
    assert first.status_code == 200, first.text

    r = client.post(f"{url}/{action}", headers=AUTH_HEADERS, json={"canonical": "second"})

    assert r.status_code == 404, r.text
    with closing(sqlite3.connect(queue_db)) as conn:
        row = conn.execute(
            "SELECT status, suggested_canonical FROM entity_review_queue WHERE item_id = ?",
            (item_id,),
        ).fetchone()
    assert row == ("approved", "first")
