"""How much of the runs index the run lists and the reports read.

Work is counted (SQLite VM steps, statements, text comparisons, the page cache each
connection has), never timed, so these hold on any machine. Every bound has a
companion that compares the answer with one computed from the seeded rows.
"""
from __future__ import annotations

import csv
import io
import random
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.registry import runs_cache
from novafabric.registry import store as registry_store
from novafabric.registry.runs_cache import PAGE_CACHE_KIB, ensure_runs_cache, query_runs
from novafabric.serve import reports
from novafabric.serve.app import create_app

TOKEN = "testtoken"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUNS = 3000


def _seed(db: Path, n: int = RUNS) -> list[dict[str, Any]]:
    """*n* runs stored in an order unrelated to their dates; returned newest first."""
    rng = random.Random(11)
    rows = [
        {
            "run_id": f"r{i:05d}",
            "status": rng.choice(["success", "failure"]),
            # Many share a time, and some have none: both ends of the page order.
            "created_at": None
            if i % 50 == 0
            else f"2026-07-{1 + rng.randrange(20):02d}T{rng.randrange(24):02d}:00:00Z",
            "duration_ms": 5.0,
            "exit_code": 0,
            "model_call_count": rng.randrange(6),
            "tool_call_count": rng.randrange(4),
            "command": [f"agent-{i % 7}", "run"],
        }
        for i in range(n)
    ]
    conn = registry_store.get_connection(db)
    registry_store.init_schema(conn)
    ensure_runs_cache(conn)
    for row in rows:
        runs_cache.upsert_run(conn, row)
    conn.commit()
    conn.close()
    return sorted(rows, key=lambda r: (r["created_at"] or "", r["run_id"]), reverse=True)


def _steps(conn: sqlite3.Connection, call: Callable[[], object]) -> int:
    """SQLite virtual-machine steps of *call*, to the nearest 100."""
    ticks = 0

    def tick() -> int:
        nonlocal ticks
        ticks += 1
        return 0

    conn.set_progress_handler(tick, 100)
    try:
        call()
    finally:
        conn.set_progress_handler(None, 0)
    return ticks * 100


@pytest.fixture()
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[int, str]]]:
    """(page cache size, statement) of every read of the runs index."""
    seen: list[tuple[int, str]] = []
    connect = sqlite3.connect

    class _Connection(sqlite3.Connection):
        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if "FROM runs_cache" in sql:
                size = super().execute("PRAGMA cache_size").fetchone()[0]
                seen.append((size, " ".join(sql.split())))
            return super().execute(sql, *args)

    def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        return connect(*args, **{"factory": _Connection, **kwargs})

    monkeypatch.setattr(sqlite3, "connect", _connect)
    yield seen


# ── the page cache ───────────────────────────────────────────────────────────

_WINDOW = {"from_ts": "2026-07-03", "to_ts": "2026-07-15"}


def _window_reports(db: Path) -> list[Any]:
    caps = db.parent / "capsules"
    return [
        report(caps, db_path=db, **window)
        for report in (
            reports.report_throughput,
            reports.report_executive_summary,
            reports.report_cost_burn,
        )
        for window in ({}, _WINDOW)
    ]


def test_every_report_reads_the_runs_with_the_larger_page_cache(
    tmp_path: Path, opened: list[tuple[int, str]]
) -> None:
    """With the 2 MB default, runs not stored in date order are read page by page."""
    db = tmp_path / "registry.db"
    _seed(db, 60)
    opened.clear()
    _window_reports(db)
    reports.report_run_history_page(tmp_path / "capsules", db_path=db)
    assert len(opened) > 12
    assert {size for size, _ in opened} == {-PAGE_CACHE_KIB}


@pytest.mark.parametrize("cache_kib", [8, PAGE_CACHE_KIB])
def test_the_page_cache_size_changes_no_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_kib: int
) -> None:
    monkeypatch.setattr(runs_cache, "PAGE_CACHE_KIB", cache_kib)
    db = tmp_path / "registry.db"
    rows = _seed(db)
    dated = [r for r in rows if r["created_at"]]  # these reports cover dated runs only
    window = [r for r in dated if "03" <= r["created_at"][8:10] <= "15"]
    answers = _window_reports(db)
    for (_, summary), of in zip(answers[2:4], (dated, window), strict=True):
        assert summary[0]["total_runs"] == len(of)
        assert summary[0]["total_model_calls"] == sum(r["model_call_count"] for r in of)
    for (_, burn), of in zip(answers[4:6], (dated, window), strict=True):
        assert {b["agent"]: b["runs"] for b in burn} == {
            f"agent-{a}": sum(r["command"][0] == f"agent-{a}" for r in of) for a in range(7)
        }
    throughput = answers[1][1]
    assert {b["window"]: b["runs"] for b in throughput} == {
        day: sum(r["created_at"][:10] == day for r in window)
        for day in {r["created_at"][:10] for r in window}
    }


@pytest.mark.parametrize("path", ["/api/runs", "/api/runs/search"])
def test_the_run_lists_have_the_larger_page_cache(
    tmp_path: Path, opened: list[tuple[int, str]], path: str
) -> None:
    db = tmp_path / "registry.db"
    _seed(db, 60)
    (tmp_path / "capsules").mkdir()
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=tmp_path / "capsules", db_path=db, static_dir=None)
    )
    opened.clear()
    answer = client.get(path, params={"q": "agent-3"}, headers=AUTH)
    assert answer.status_code == 200
    listed = [size for size, sql in opened if "nf_text_matches" in sql]
    assert listed
    assert set(listed) == {-PAGE_CACHE_KIB}


# ── one page of the list ─────────────────────────────────────────────────────

_FILTERS: list[dict[str, Any]] = [
    {},
    {"status": "failure"},
    {"since": "2026-07-05"},
    {"until": "2026-07-09"},
    {"since": "2026-07-05", "until": "2026-07-09", "status": "success"},
    {"q": "agent-3"},
    {"q": "nowhere"},
]


def _matching(rows: list[dict[str, Any]], f: dict[str, Any]) -> list[str]:
    def keep(r: dict[str, Any]) -> bool:
        day = (r["created_at"] or "")[:10]
        return (
            f.get("status", r["status"]) == r["status"]
            and f.get("since", "") <= day
            and ("until" not in f or "" < day <= f["until"])
            and f.get("q", "") in " ".join(r["command"])
        )

    return [r["run_id"] for r in rows if keep(r)]


@pytest.mark.parametrize("filters", _FILTERS)
def test_the_cursor_pages_hold_every_run_once_in_order(
    tmp_path: Path, filters: dict[str, Any]
) -> None:
    db = tmp_path / "registry.db"
    expected = _matching(_seed(db, 600), filters)
    conn = registry_store.get_connection(db)
    walked: list[str] = []
    after: tuple[str | None, str] | None = None
    # 7 ends pages inside a shared time, between the dated and the undated runs, and in both.
    for _ in range(600):
        page, total = query_runs(conn, limit=7, after=after, **filters)
        assert total == len(expected)
        walked += [r["run_id"] for r in page]
        if len(page) < 7:
            break
        after = (page[-1]["created_at"], page[-1]["run_id"])
    conn.close()
    assert walked == expected


def test_a_page_deep_in_the_list_reads_no_more_runs_than_the_first(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    rows = _seed(db)
    conn = registry_store.get_connection(db)
    count = _steps(conn, lambda: query_runs(conn, limit=0))
    first = _steps(conn, lambda: query_runs(conn, limit=20)) - count
    for depth in (20, 1500, 2900, 2980):
        cursor = (rows[depth]["created_at"], rows[depth]["run_id"])
        page = _steps(conn, lambda cursor=cursor: query_runs(conn, limit=20, after=cursor))
        assert page - count < 3 * first, f"after {depth} runs"
    conn.close()


# ── counting the matches ─────────────────────────────────────────────────────


@pytest.fixture()
def compared(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[object]]:
    """The run_id argument of every text comparison (a full decode of a command)."""
    seen: list[object] = []
    matches = runs_cache._text_matches

    def _matches(run_id: object, command_json: object, needle: str) -> int:
        seen.append(run_id)
        return matches(run_id, command_json, needle)

    monkeypatch.setattr(runs_cache, "_text_matches", _matches)
    yield seen


@pytest.mark.parametrize("filters", _FILTERS)
@pytest.mark.parametrize("limit", [1, 50, 600, 601])
@pytest.mark.parametrize("offset", [0, 40, 599, 600, 900])
def test_the_total_is_every_match_at_any_offset(
    tmp_path: Path, filters: dict[str, Any], limit: int, offset: int
) -> None:
    db = tmp_path / "registry.db"
    expected = _matching(_seed(db, 600), filters)
    conn = registry_store.get_connection(db)
    page, total = query_runs(conn, limit=limit, offset=offset, **filters)
    conn.close()
    assert total == len(expected)
    assert [r["run_id"] for r in page] == expected[offset : offset + limit]


def test_a_search_that_ends_on_its_page_compares_each_run_once(
    tmp_path: Path, compared: list[object]
) -> None:
    db = tmp_path / "registry.db"
    _seed(db, 600)
    conn = registry_store.get_connection(db)
    assert query_runs(conn, limit=100, q="nowhere") == ([], 0)
    assert len(compared) == 600
    compared.clear()
    page, total = query_runs(conn, limit=100, q="agent-3")
    conn.close()
    assert len(page) == total == 86
    assert len(compared) == 600


@pytest.mark.parametrize("agent", [None, "agent-3"])
def test_the_run_history_csv_counts_nothing(
    tmp_path: Path, opened: list[tuple[int, str]], compared: list[object], agent: str | None
) -> None:
    db = tmp_path / "registry.db"
    expected = _matching(_seed(db, 600), {"q": agent or ""})
    opened.clear()
    body = "".join(
        reports.iter_run_history_csv(tmp_path / "caps", agent=agent, db_path=db, page_size=50)
    )
    assert [row["run_id"] for row in csv.DictReader(io.StringIO(body))] == expected
    assert [sql for _, sql in opened if "COUNT(" in sql] == []
    # Each run once, and the few that share a time with the last run of a page again.
    assert len(compared) <= (660 if agent else 0)
