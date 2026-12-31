"""P8 safe mutation — POST /api/admin/reindex-runs (dashboard safe-mutations policy).

Rebuilds the runs_cache index from the capsule filesystem. Idempotent and
lossless (INSERT-OR-REPLACE per capsule; never deletes). Confirm-gated.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Iterator

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"}


def _write_capsule(capsule_dir: Path, run_id: str) -> None:
    cdir = capsule_dir / run_id
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "0.1.0",
                "novafabric_version": "0.63.0",
                "run_id": run_id,
                "created_at": "2026-07-24T10:00:00+00:00",
                "status": "success",
                "command": ["echo", "hi"],
            }
        )
    )


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    capsule_dir = tmp_path / "runs"
    capsule_dir.mkdir()
    app = create_app(
        token=VALID_TOKEN, capsule_dir=capsule_dir, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c, capsule_dir


def test_requires_token(ctx: tuple[TestClient, Path]) -> None:
    c, _ = ctx
    assert c.post("/api/admin/reindex-runs", json={"confirmed": True}, headers=HEADERS).status_code == 401


def test_requires_confirmation(ctx: tuple[TestClient, Path]) -> None:
    c, _ = ctx
    r = c.post("/api/admin/reindex-runs", json={}, headers=AUTH_HEADERS)
    assert r.status_code == 400


def test_reindexes_capsules(ctx: tuple[TestClient, Path]) -> None:
    c, capsule_dir = ctx
    _write_capsule(capsule_dir, "run-a")
    _write_capsule(capsule_dir, "run-b")
    r = c.post("/api/admin/reindex-runs", json={"confirmed": True}, headers=AUTH_HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["reindexed"] == 2
    assert body["total"] == 2


def test_is_idempotent(ctx: tuple[TestClient, Path]) -> None:
    c, capsule_dir = ctx
    _write_capsule(capsule_dir, "run-a")
    first = c.post("/api/admin/reindex-runs", json={"confirmed": True}, headers=AUTH_HEADERS).json()
    second = c.post("/api/admin/reindex-runs", json={"confirmed": True}, headers=AUTH_HEADERS).json()
    # Re-running does not lose or duplicate rows (INSERT-OR-REPLACE, full rebuild).
    assert first["total"] == second["total"] == 1


# ---------------------------------------------------------------------------
# Orphan pruning (opt-in): a rebuild is additive, so a row whose capsule
# directory has disappeared survives forever and 404s on every drill-in.
# ---------------------------------------------------------------------------


@pytest.fixture
def unwatched(tmp_path: Path) -> tuple[TestClient, Path]:
    """The app without its lifespan, so no background thread writes the runs index.

    With the thread, a row could go before the reindex under test ran: a watcher
    that indexes a capsule while its folder is being removed drops the row
    (the test below), and a loaded machine made that overlap happen.
    """
    capsule_dir = tmp_path / "runs"
    capsule_dir.mkdir()
    app = create_app(
        token=VALID_TOKEN, capsule_dir=capsule_dir, db_path=tmp_path / "r.db", static_dir=None
    )
    return TestClient(app), capsule_dir


def test_a_watcher_that_reads_a_capsule_as_it_is_removed_drops_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The overlap that left a later prune with nothing to count; dropping is right."""
    from novafabric.registry.runs_cache import count_cached_runs, ensure_runs_cache, index_runs
    from novafabric.registry.store import get_connection, init_schema
    from novafabric.serve import capsule_loader
    from novafabric.serve.capsule_watcher import WatchdogBackend

    capsule_dir = tmp_path / "runs"
    capsule_dir.mkdir()
    _write_capsule(capsule_dir, "run-vanishes")
    conn = get_connection(tmp_path / "r.db")
    init_schema(conn)
    ensure_runs_cache(conn)
    index_runs(capsule_dir, conn, incremental=False)
    assert count_cached_runs(conn) == 1
    content_rows = "SELECT COUNT(*) FROM capsule_docs WHERE run_id = 'run-vanishes'"
    assert conn.execute(content_rows).fetchone()[0] > 0

    load = capsule_loader.load_manifest_for_index

    def load_then_remove(path: Path) -> dict[str, object]:
        manifest = load(path)
        shutil.rmtree(path)
        return manifest

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", load_then_remove)
    # One event, as the watcher handles it; no observer is started.
    watcher = WatchdogBackend.__new__(WatchdogBackend)
    assert watcher._ingest_candidate(conn, capsule_dir / "run-vanishes") == 0
    conn.commit()

    assert count_cached_runs(conn) == 0
    # No cache row is left for a prune to start from: the text goes with the row.
    assert conn.execute(content_rows).fetchone()[0] == 0
    conn.close()


class TestOrphanPruning:
    def test_default_run_keeps_orphans(self, unwatched: tuple[TestClient, Path]) -> None:
        """Pruning is opt-in — a plain reindex must not delete index rows."""
        client, capsule_dir = unwatched
        _write_capsule(capsule_dir, "run-keep")
        _write_capsule(capsule_dir, "run-vanishes")
        client.post(
            "/api/admin/reindex-runs", headers=AUTH_HEADERS, json={"confirmed": True}
        )

        # The capsule disappears (moved store / deleted run), index row remains.
        shutil.rmtree(capsule_dir / "run-vanishes")

        resp = client.post(
            "/api/admin/reindex-runs", headers=AUTH_HEADERS, json={"confirmed": True}
        )
        body = resp.json()
        assert body["ok"] is True
        assert body["pruned"] == 0
        assert body["total"] == 2  # orphan still listed

    def test_prune_removes_only_the_orphan(self, unwatched: tuple[TestClient, Path]) -> None:
        client, capsule_dir = unwatched
        _write_capsule(capsule_dir, "run-keep")
        _write_capsule(capsule_dir, "run-vanishes")
        client.post(
            "/api/admin/reindex-runs", headers=AUTH_HEADERS, json={"confirmed": True}
        )
        shutil.rmtree(capsule_dir / "run-vanishes")

        resp = client.post(
            "/api/admin/reindex-runs",
            headers=AUTH_HEADERS,
            json={"confirmed": True, "prune": True},
        )
        body = resp.json()
        assert body["pruned"] == 1
        assert body["total"] == 1

        listed = client.get("/api/runs", headers=AUTH_HEADERS).json()
        ids = {r["run_id"] for r in listed["runs"]}
        assert ids == {"run-keep"}, "surviving capsule must stay indexed"

    def test_prune_is_idempotent(self, unwatched: tuple[TestClient, Path]) -> None:
        client, capsule_dir = unwatched
        _write_capsule(capsule_dir, "run-keep")
        payload = {"confirmed": True, "prune": True}
        client.post("/api/admin/reindex-runs", headers=AUTH_HEADERS, json=payload)
        second = client.post(
            "/api/admin/reindex-runs", headers=AUTH_HEADERS, json=payload
        ).json()
        assert second["pruned"] == 0
        assert second["total"] == 1

    def test_prune_never_deletes_a_capsule(self, ctx: tuple[TestClient, Path]) -> None:
        """Only the derived index row is removed — capsules are evidence."""
        client, capsule_dir = ctx
        _write_capsule(capsule_dir, "run-keep")
        client.post(
            "/api/admin/reindex-runs",
            headers=AUTH_HEADERS,
            json={"confirmed": True, "prune": True},
        )
        assert (capsule_dir / "run-keep" / "capsule.yaml").is_file()
