"""An empty or inverted time window is refused, never answered with 0 rows.

``created_at >= since AND created_at < until`` matches nothing when
``since >= until``; the result looked exactly like "no capsules in this
window". Typical causes: a typo'd timestamp, or a saved view pairing a relative
``since`` (``30d``) with a fixed ``until`` that time has since overtaken.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.query import QueryExecutionError, build_plan, run_query
from novafabric.query.engine import _build_where
from novafabric.query.executor import select_run_ids

CapsuleFactory = Callable[..., Path]
RecordFactory = Callable[..., dict[str, Any]]

NOW = datetime(2026, 7, 12, 14, 0, 0, tzinfo=timezone.utc)
runner = CliRunner()


def _seed(make_capsule: CapsuleFactory, model_call: RecordFactory) -> None:
    make_capsule(
        "run-1",
        created_at="2026-07-10T00:00:00Z",
        model_calls=[model_call(model="m1", cost=0.01)],
    )


# --- engine ----------------------------------------------------------------


def test_build_where_refuses_since_after_until() -> None:
    with pytest.raises(QueryExecutionError, match="empty time window"):
        _build_where((), since_epoch=200.0, until_epoch=100.0)


def test_build_where_refuses_since_equal_to_until() -> None:
    """``until`` is exclusive, so an equal pair is a zero-width window."""
    with pytest.raises(QueryExecutionError, match="until is exclusive"):
        _build_where((), since_epoch=100.0, until_epoch=100.0)


def test_build_where_names_both_bounds_in_rfc3339() -> None:
    with pytest.raises(QueryExecutionError) as excinfo:
        _build_where((), since_epoch=86400.0, until_epoch=0.0)
    message = str(excinfo.value)
    assert "1970-01-02T00:00:00Z" in message
    assert "1970-01-01T00:00:00Z" in message


def test_build_where_accepts_an_ordinary_window() -> None:
    sql, params = _build_where((), since_epoch=100.0, until_epoch=200.0)
    assert sql == "created_at < ? AND created_at >= ?"
    assert params == [200.0, 100.0]


def test_build_where_accepts_an_open_start() -> None:
    """No ``since`` is an unbounded start, never an empty window."""
    sql, params = _build_where((), since_epoch=None, until_epoch=0.0)
    assert sql == "created_at < ?"
    assert params == [0.0]


# --- executor --------------------------------------------------------------


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_run_query_refuses_an_inverted_absolute_window(
    engine: str,
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
) -> None:
    _seed(make_capsule, model_call)
    plan = build_plan(
        select="count()",
        since="2026-07-11T00:00:00Z",
        until="2026-07-01T00:00:00Z",
    )
    with pytest.raises(QueryExecutionError, match="empty time window"):
        run_query(plan, capsule_dir, engine=engine, now=NOW, use_cache=False)


def test_run_query_refuses_a_relative_since_past_a_fixed_until(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    """The saved-view case: ``since: 7d`` with an ``until`` older than now-7d."""
    _seed(make_capsule, model_call)
    plan = build_plan(select="count()", since="7d", until="2026-07-01T00:00:00Z")
    with pytest.raises(QueryExecutionError, match="empty time window"):
        run_query(plan, capsule_dir, now=NOW, use_cache=False)


def test_run_query_still_returns_rows_for_a_valid_window(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    _seed(make_capsule, model_call)
    plan = build_plan(
        select="count()",
        since="2026-07-09T00:00:00Z",
        until="2026-07-11T00:00:00Z",
    )
    result = run_query(plan, capsule_dir, now=NOW, use_cache=False)
    assert result["rows"] == [{"count()": 1}]


def test_run_query_valid_window_with_no_match_is_still_zero_rows(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    """A real, non-empty window that matches nothing stays an empty result."""
    _seed(make_capsule, model_call)
    plan = build_plan(
        select="count()",
        since="2026-06-01T00:00:00Z",
        until="2026-06-02T00:00:00Z",
    )
    result = run_query(plan, capsule_dir, now=NOW, use_cache=False)
    assert result["rows"] == []
    assert result["row_count"] == 0


def test_select_run_ids_refuses_an_inverted_window(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    """The dashboard filter-bar path shares the engine, so it is refused too."""
    _seed(make_capsule, model_call)
    with pytest.raises(QueryExecutionError, match="empty time window"):
        select_run_ids(
            (),
            capsule_dir,
            since="2026-07-11T00:00:00Z",
            until="2026-07-01T00:00:00Z",
            now=NOW,
            use_cache=False,
        )


# --- CLI -------------------------------------------------------------------


def test_cli_inverted_window_exits_1_with_a_clean_error(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    _seed(make_capsule, model_call)
    result = runner.invoke(
        app,
        [
            "query",
            "--select", "count()",
            "--since", "2026-07-11T00:00:00Z",
            "--until", "2026-07-01T00:00:00Z",
            "--capsule-dir", str(capsule_dir),
            "--no-cache",
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "empty time window" in result.output
