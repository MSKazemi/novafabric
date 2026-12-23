"""A date bound leaves out a run with no date, with and without the runs index."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.query.content_index import fts5_available
from novafabric.registry.runs_cache import index_runs
from novafabric.registry.store import get_connection, init_schema
from novafabric.serve import reports
from novafabric.serve.app import create_app

TOKEN = "testtoken"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _store(root: Path) -> Path:
    capsules = root / "capsules"
    for run_id, created_at in (
        ("dated", "2026-01-01T10:00:00+00:00"),
        ("missing", None),
        ("empty", ""),
    ):
        cap = capsules / run_id
        cap.mkdir(parents=True)
        manifest: dict[str, Any] = {"run_id": run_id, "command": ["agent.py"]}
        if created_at is not None:
            manifest["created_at"] = created_at
        (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
        (cap / "trace.jsonl").write_text('{"name": "needle"}\n')
    return capsules


def _db(root: Path, capsules: Path, *, indexed: bool) -> Path:
    db = root / "registry.db"
    if indexed:
        conn = get_connection(db)
        init_schema(conn)
        index_runs(capsules, conn)
        conn.close()
    return db


def _client(capsules: Path, db: Path) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=capsules, db_path=db, static_dir=None))


@pytest.mark.parametrize("indexed", [True, False])
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        ("", ["dated", "empty", "missing"]),
        ("until=2026-12-31", ["dated"]),
        ("since=2025-01-01", ["dated"]),
        ("until=2025-12-31", []),
    ],
)
def test_run_lists_agree_on_undated_runs(
    tmp_path: Path, indexed: bool, bounds: str, expected: list[str]
) -> None:
    capsules = _store(tmp_path)
    client = _client(capsules, _db(tmp_path, capsules, indexed=indexed))
    listed = client.get(f"/api/runs?{bounds}", headers=H).json()
    assert sorted(r["run_id"] for r in listed["runs"]) == expected
    assert listed["total"] == len(expected)
    found = client.get(f"/api/runs/search?{bounds}", headers=H).json()
    assert sorted(r["run_id"] for r in found["items"]) == expected


@pytest.mark.parametrize("indexed", [True, False])
def test_run_history_report_leaves_out_undated_runs(tmp_path: Path, indexed: bool) -> None:
    capsules = _store(tmp_path)
    db = _db(tmp_path, capsules, indexed=indexed)
    _, rows = reports.report_run_history(capsules, to_ts="2026-12-31", db_path=db)
    assert [r["run_id"] for r in rows] == ["dated"]


@pytest.mark.skipif(not fts5_available(), reason="sqlite build lacks FTS5")
def test_content_search_leaves_out_undated_runs(tmp_path: Path) -> None:
    capsules = _store(tmp_path)
    client = _client(capsules, _db(tmp_path, capsules, indexed=True))
    url = "/api/runs/search?scope=content&q=needle"
    everything = client.get(url, headers=H).json()["items"]
    assert len(everything) == 3
    bounded = client.get(f"{url}&until=2026-12-31", headers=H).json()["items"]
    assert [r["run_id"] for r in bounded] == ["dated"]
