"""Reads that no index answers are bounded, and every cut is stated.

With an empty runs index the run list, run search and run counts read the capsules
themselves, and the local cost report reads their model calls. One request reads at
most ``MAX_FALLBACK_CAPSULES`` of them. A list says what it left out; a count or a
cost total over part of the store is refused (ADR-0234 D2), never shown as the total.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.serve import capsule_loader
from novafabric.serve.app import create_app

TOKEN = "bound-token-0123456789abcdef"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
LIMIT = 3


@pytest.fixture(autouse=True)
def _local_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_CLICKHOUSE_URL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVA_EVIDENCE_DUCKDB_PATH", str(tmp_path / "evidence.duckdb"))
    monkeypatch.setattr(capsule_loader, "MAX_FALLBACK_CAPSULES", LIMIT)


def _capsule(root: Path, index: int) -> Path:
    now = dt.datetime.now(dt.timezone.utc)
    cap = root / f"run-{index:03d}"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": cap.name,
                "status": "success" if index % 2 else "failure",
                "created_at": f"2026-01-01T00:00:{index:02d}+00:00",
                "command": ["agent"],
            }
        )
    )
    (cap / "model-calls.jsonl").write_text(
        json.dumps(
            {
                "started_at": now.isoformat(),
                "gen_ai.request.model": "gpt-4o-mini",
                "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.output_tokens": 10,
            }
        )
        + "\n"
    )
    return cap


def _store(tmp_path: Path, count: int) -> Path:
    root = tmp_path / "runs"
    root.mkdir()
    for i in range(count):
        _capsule(root, i)
    return root


def _client(tmp_path: Path, root: Path) -> Iterator[TestClient]:
    app = create_app(
        token=TOKEN,
        capsule_dir=root,
        db_path=tmp_path / "registry.db",
        static_mounted_by_caller=True,
    )
    # No lifespan: the background refresh and watcher never start, so the index stays empty.
    yield TestClient(app)


@pytest.fixture()
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the capsules whose manifest the list fallback loaded."""
    seen: list[str] = []
    real = capsule_loader.load_capsule_manifest

    def _spy(capsule_dir: Path, *args: Any, **kwargs: Any) -> Any:
        seen.append(capsule_dir.name)
        return real(capsule_dir, *args, **kwargs)

    monkeypatch.setattr(capsule_loader, "load_capsule_manifest", _spy)
    return seen


@pytest.fixture()
def large(tmp_path: Path) -> Iterator[TestClient]:
    yield from _client(tmp_path, _store(tmp_path, LIMIT + 2))


@pytest.fixture()
def small(tmp_path: Path) -> Iterator[TestClient]:
    yield from _client(tmp_path, _store(tmp_path, LIMIT))


def test_run_list_reads_a_bounded_number_and_says_so(
    large: TestClient, reads: list[str]
) -> None:
    body = large.get("/api/runs", headers=AUTH).json()
    assert sorted(reads) == ["run-002", "run-003", "run-004"]
    assert [r["run_id"] for r in body["runs"]] == ["run-004", "run-003", "run-002"]
    assert body["total"] == LIMIT and body["has_more"] is False
    cut = body["truncation"]
    assert (cut["read"], cut["on_disk"]) == (LIMIT, LIMIT + 2)
    assert "3 of the 5 capsules" in cut["reason"]
    assert "reindex" in cut["remedy"]


def test_run_search_reads_a_bounded_number_and_says_so(
    large: TestClient, reads: list[str]
) -> None:
    body = large.get("/api/runs/search?status=failure", headers=AUTH).json()
    assert len(reads) == LIMIT
    # run-000 also failed: it was not read, and the response says runs were not.
    assert [r["run_id"] for r in body["items"]] == ["run-004", "run-002"]
    assert body["truncation"]["on_disk"] == LIMIT + 2


def test_run_counts_are_refused_without_reading_part_of_the_store(
    large: TestClient, reads: list[str]
) -> None:
    body = large.get("/api/stats", headers=AUTH).json()
    assert reads == []
    assert body["run_count"] is None and body["failed_run_count"] is None
    assert body["incomplete_run_count"] is None
    assert body["aggregate"]["condition"] == "truncated_source"


def test_a_store_at_the_limit_is_whole(small: TestClient) -> None:
    assert "truncation" not in small.get("/api/runs", headers=AUTH).json()
    assert "truncation" not in small.get("/api/runs/search", headers=AUTH).json()
    assert small.get("/api/stats", headers=AUTH).json()["run_count"] == LIMIT
    report = small.get("/api/cost/report", headers=AUTH).json()
    assert report["totals"]["input_tokens"] == 100 * LIMIT


def test_cost_report_refuses_a_total_over_part_of_the_store(large: TestClient) -> None:
    body = large.get("/api/cost/report?days=7", headers=AUTH).json()
    assert body["backend"] == "capsules"
    assert body["totals"] is None and body["by_model"] == []
    aggregate = body["aggregate"]
    assert aggregate["computable"] is False
    assert aggregate["condition"] == "truncated_source"
    assert "5 capsules" in aggregate["reason"]
    assert "NOVA_CLICKHOUSE_URL" in aggregate["remedy"]


def test_cost_report_for_one_run_is_not_cut(large: TestClient) -> None:
    body = large.get("/api/cost/report?run_id=run-000", headers=AUTH).json()
    assert body["totals"]["input_tokens"] == 100


def _finish(cap: Path, days_ago: int) -> None:
    """The run ended then, and its files have that date too."""
    ended = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)
    with (cap / "capsule.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write(yaml.safe_dump({"finished_at": ended.isoformat()}))
    os.utime(cap / "model-calls.jsonl", (ended.timestamp(), ended.timestamp()))


def test_cost_report_leaves_out_runs_that_ended_before_the_window(
    tmp_path: Path, large: TestClient
) -> None:
    for name in ("run-000", "run-001"):
        _finish(tmp_path / "runs" / name, 30)
    for _ in range(2):  # the second time from the dates that were kept
        body = large.get("/api/cost/report?days=7", headers=AUTH).json()
        assert body["totals"]["input_tokens"] == 100 * LIMIT


def test_cost_report_does_not_go_by_the_date_of_a_file(
    tmp_path: Path, large: TestClient
) -> None:
    """A copy or a restore can give a file of the window an old date."""
    runs = tmp_path / "runs"
    _finish(runs / "run-000", 30)
    _finish(runs / "run-001", 1)
    os.utime(runs / "run-001" / "model-calls.jsonl", (0, 0))
    os.utime(runs / "run-002" / "model-calls.jsonl", (0, 0))  # its manifest names no end
    refused = large.get("/api/cost/report?days=7", headers=AUTH).json()
    assert refused["totals"] is None and "4 capsules" in refused["aggregate"]["reason"]
    _finish(runs / "run-003", 30)
    body = large.get("/api/cost/report?days=7", headers=AUTH).json()
    assert body["totals"]["input_tokens"] == 100 * LIMIT


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_an_unreadable_run_with_an_old_file_date_is_counted_as_unreadable(
    tmp_path: Path, small: TestClient
) -> None:
    runs = tmp_path / "runs"
    for name, days_ago in (("run-000", 30), ("run-001", 1)):
        _finish(runs / name, days_ago)
        os.utime(runs / name / "model-calls.jsonl", (0, 0))
        (runs / name / "model-calls.jsonl").chmod(0)
    totals = small.get("/api/cost/report?days=7", headers=AUTH).json()["totals"]
    assert totals["unreadable_runs"] == 1


def test_cost_summary_reads_no_capsule(large: TestClient, reads: list[str]) -> None:
    body = large.get("/api/runs/cost-summary?run_ids=run-000", headers=AUTH).json()
    assert body["aggregate"]["condition"] == "source_unavailable"
    assert reads == []
