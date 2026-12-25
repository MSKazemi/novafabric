"""A call count that is not a whole number fails no report and is not added up.

``capsule.yaml`` can hold anything under ``model_call_count`` and
``tool_call_count``: the schema asks for a non-negative integer, and a report
reads whatever is there. Such a count is left out of every total, and the report
says how many runs that happened to.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.registry.runs_cache import (
    build_runs_index,
    ensure_runs_cache,
    query_runs_page,
    upsert_run,
)
from novafabric.registry.store import get_connection, init_schema
from novafabric.serve import reports

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
WHEN = "2026-07-01T08:00:00Z"
MISSING = "runs_missing_counts"

BAD: dict[str, Any] = {
    "text": "many",
    "digits-as-text": "7",
    "negative": -1,
    "past-int64": 10**30,
    "past-int64-sum": 2**62,
    "boolean": True,
    "list": [3],
    "mapping": {"n": 3},
    "infinite": float("inf"),
    "not-a-number": float("nan"),
    "fraction": 2.5,
    "null": None,
}
#: Two good runs and one bad value per run; ``tool-bad`` has a good model count.
MODEL_CALLS = 3 + 2 + 1
TOOL_CALLS = 1 + 0 + len(BAD)
RUNS = 2 + len(BAD) + 1
RUNS_MISSING = len(BAD) + 1


def _strict_json(value: Any) -> str:
    """As the server writes an answer: ``inf`` and ``nan`` are not JSON."""
    return json.dumps(value, allow_nan=False)


def _capsule(base: Path, run_id: str, model: Any, tool: Any) -> None:
    capsule = base / run_id
    capsule.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "status": "success",
        "created_at": WHEN,
        "exit_code": 0,
        "command": ["agent-a"],
        "model_call_count": model,
        "tool_call_count": tool,
        "mutating_tool_count": 0,
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _store(base: Path) -> Path:
    _capsule(base, "good-1", 3, 1)
    _capsule(base, "good-2", 2.0, 0)  # an integral number is a count
    for run_id, value in BAD.items():
        _capsule(base, run_id, value, 1)
    _capsule(base, "tool-bad", 1, "x")
    return base


def _index(base: Path, db: Path) -> None:
    conn = get_connection(db)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(base, conn)
    finally:
        conn.close()


@pytest.fixture
def base(tmp_path: Path) -> Path:
    return _store(tmp_path / "capsules")


@pytest.fixture(params=["index", "scan"])
def db(request: pytest.FixtureRequest, base: Path, tmp_path: Path) -> Path | None:
    if request.param == "scan":
        return None
    path = tmp_path / "registry.db"
    _index(base, path)
    return path


def test_cost_burn_leaves_bad_counts_out_and_says_so(base: Path, db: Path | None) -> None:
    columns, rows = reports.report_cost_burn(base, db_path=db)

    assert columns == [*reports.COST_BURN_COLS, MISSING]
    assert rows == [
        {
            "agent": "agent-a",
            "runs": RUNS,
            "model_calls": MODEL_CALLS,
            "tool_calls": TOOL_CALLS,
            MISSING: RUNS_MISSING,
        }
    ]
    assert all(type(rows[0][c]) is int for c in ("model_calls", "tool_calls"))


def test_executive_summary_leaves_bad_counts_out_and_says_so(
    base: Path, db: Path | None
) -> None:
    columns, rows = reports.report_executive_summary(base, db_path=db)

    assert columns == [*reports.EXECUTIVE_COLS, MISSING]
    assert rows[0]["total_runs"] == RUNS
    assert rows[0]["total_model_calls"] == MODEL_CALLS
    assert rows[0]["total_tool_calls"] == TOOL_CALLS
    assert rows[0][MISSING] == RUNS_MISSING


def test_throughput_counts_every_run(base: Path, db: Path | None) -> None:
    _columns, rows = reports.report_throughput(base, db_path=db)

    assert [(r["runs"], r["successes"]) for r in rows] == [(RUNS, RUNS)]


def test_run_history_shows_no_bad_count(base: Path, db: Path | None) -> None:
    _columns, rows = reports.report_run_history(base, db_path=db)
    by_id = {r["run_id"]: r for r in rows}

    assert len(by_id) == RUNS
    assert {by_id[run_id]["model_call_count"] for run_id in BAD} == {None}
    assert by_id["tool-bad"]["tool_call_count"] is None
    assert by_id["good-2"]["model_call_count"] == 2
    _strict_json(rows)


@pytest.mark.parametrize(
    "report", [reports.report_cost_burn, reports.report_executive_summary]
)
def test_good_counts_add_no_column(
    report: Callable[..., tuple[list[str], list[dict[str, Any]]]], tmp_path: Path
) -> None:
    base = tmp_path / "clean"
    _capsule(base, "good-1", 3, 1)
    db = tmp_path / "registry.db"
    _index(base, db)

    for path in (db, None):
        columns, rows = report(base, db_path=path)
        assert MISSING not in columns
        assert MISSING not in rows[0]


def test_one_run_written_by_ingest_holds_no_bad_count(tmp_path: Path) -> None:
    con = sqlite3.connect(str(tmp_path / "registry.db"))
    con.row_factory = sqlite3.Row
    ensure_runs_cache(con)
    upsert_run(
        con,
        {
            "run_id": "r",
            "created_at": WHEN,
            "model_call_count": [1],
            "tool_call_count": 10**30,
            "mutating_tool_count": "many",
        },
    )
    (row,) = query_runs_page(con)
    con.close()

    assert row["model_call_count"] is None
    assert row["tool_call_count"] is None
    assert row["mutating_tool_count"] is None


def _index_of_an_earlier_release(db: Path) -> None:
    """Rows holding what SQLite was given before counts were checked."""
    con = get_connection(db)
    init_schema(con)
    ensure_runs_cache(con)
    values = ["abc", -5, float("inf"), 2**62, 2**62, 2.5, b"\x00", 4]
    for i, value in enumerate(values):
        con.execute(
            "INSERT INTO runs_cache (run_id, status, created_at, model_call_count,"
            " tool_call_count, command_json) VALUES (?, 'success', ?, ?, 1, '[\"a\"]')",
            (f"old-{i}", WHEN, value),
        )
    con.commit()
    con.close()


def test_rows_of_an_earlier_release_are_checked_when_read(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _index_of_an_earlier_release(db)

    _columns, by_agent = reports.report_cost_burn(tmp_path, db_path=db)
    _columns, summary = reports.report_executive_summary(tmp_path, db_path=db)
    _columns, history = reports.report_run_history(tmp_path, db_path=db)

    assert (by_agent[0]["model_calls"], by_agent[0]["tool_calls"]) == (4, 8)
    assert by_agent[0][MISSING] == 7
    assert (summary[0]["total_model_calls"], summary[0][MISSING]) == (4, 7)
    assert sorted(r["model_call_count"] is None for r in history) == [False] + [True] * 7
    _strict_json([by_agent, summary, history])


@pytest.fixture(params=["index", "scan"])
def client(request: pytest.FixtureRequest, base: Path, tmp_path: Path) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    db = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db)
    if request.param == "index":
        _index(base, db)
    return TestClient(app)


@pytest.mark.parametrize("name", ["cost-burn", "executive-summary"])
def test_the_report_routes_answer(client: Any, name: str) -> None:
    answer = client.get(f"/api/reports/{name}", headers=HEADERS)
    assert answer.status_code == 200, answer.text
    assert answer.json()["rows"][0][MISSING] == RUNS_MISSING

    csv = client.get(f"/api/reports/{name}?format=csv", headers=HEADERS)
    assert csv.status_code == 200, csv.text
    assert MISSING in csv.text.splitlines()[0]

    page = client.get(f"/api/reports/{name}/export?format=html", headers=HEADERS)
    assert page.status_code == 200, page.text
    assert MISSING in page.text


@pytest.mark.parametrize("run_id", ["infinite", "not-a-number", "list", "past-int64"])
def test_capsule_compare_answers(client: Any, run_id: str) -> None:
    answer = client.get(
        f"/api/reports/capsule-compare?run_a={run_id}&run_b=good-1", headers=HEADERS
    )

    assert answer.status_code == 200, answer.text
    row = next(r for r in answer.json()["rows"] if r["field"] == "model_call_count")
    assert (row["value_a"], row["value_b"], row["changed"]) == (
        reports.NOT_A_COUNT,
        3,
        True,
    )


def test_analytics_summary_states_the_runs_it_could_not_add(
    base: Path, tmp_path: Path
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    db = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db)
    _index(base, db)

    answer = TestClient(app).get("/api/analytics/summary", headers=HEADERS)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["totals"]["model_call_count"] == MODEL_CALLS
    assert body["totals"]["tool_call_count"] == TOOL_CALLS
    assert body["aggregate"]["notes"][MISSING] == RUNS_MISSING


def test_analytics_summary_reads_rows_of_an_earlier_release(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    base = tmp_path / "capsules"
    base.mkdir()
    db = tmp_path / "registry.db"
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db)
    _index_of_an_earlier_release(db)

    answer = TestClient(app).get("/api/analytics/summary", headers=HEADERS)

    assert answer.status_code == 200, answer.text
    assert answer.json()["totals"]["model_call_count"] == 4
    assert answer.json()["aggregate"]["notes"][MISSING] == 7
