"""A model/model_id filter on a score aggregation is refused (owner decision A51).

Score rows are indexed with ``model``/``model_id`` NULL, so ``where model = X``
with ``avg(score[f])`` matched no score row and returned a null aggregate that
read as "no scores". The engine refuses it when asked to fetch scores for
aggregation; run selection (the filter bar) keeps its behaviour.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from novafabric.query import QueryParseError
from novafabric.query.engine import QueryIndex, check_score_predicates
from novafabric.query.indexer import scan_capsule_dir
from novafabric.query.parser import parse_where

CapsuleFactory = Callable[..., Path]
RecordFactory = Callable[..., dict[str, Any]]

_UNTIL = 4.2e9


def _index(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
    engine: str,
) -> QueryIndex:
    make_capsule(
        "run-1",
        created_at="2026-07-10T00:00:00Z",
        metadata={"asset": "summarizer"},
        model_calls=[model_call(model="m1", cost=0.01)],
        scores=[score("faithfulness", 0.8)],
    )
    return QueryIndex.build(scan_capsule_dir(capsule_dir), engine=engine)


@pytest.mark.parametrize("text", ["model = m1", "model_id = x", "model != m1", "model IN (a, b)"])
def test_check_refuses_every_model_predicate(text: str) -> None:
    with pytest.raises(QueryParseError, match="score rows have no model; filter scores by run or suite"):
        check_score_predicates(parse_where(text))


def test_check_names_the_offending_predicate() -> None:
    with pytest.raises(QueryParseError, match="model_id = x"):
        check_score_predicates(parse_where("asset = summarizer AND model_id = x"))


@pytest.mark.parametrize("text", ["asset = summarizer", "status = success", "tag IN (a)"])
def test_check_accepts_run_level_predicates(text: str) -> None:
    check_score_predicates(parse_where(text))


def test_check_accepts_no_predicates() -> None:
    check_score_predicates(())


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_fetch_scores_for_aggregation_refuses_a_model_filter(
    engine: str,
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> None:
    index = _index(make_capsule, capsule_dir, model_call, score, engine)
    try:
        with pytest.raises(QueryParseError, match="score rows have no model"):
            index.fetch_scores(parse_where("model = m1"), None, _UNTIL, for_aggregation=True)
    finally:
        index.close()


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_fetch_scores_for_aggregation_keeps_run_level_filters(
    engine: str,
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> None:
    index = _index(make_capsule, capsule_dir, model_call, score, engine)
    try:
        rows = index.fetch_scores(
            parse_where("asset = summarizer"), None, _UNTIL, for_aggregation=True
        )
    finally:
        index.close()
    assert [(r["run_id"], r["name"], r["value"]) for r in rows] == [("run-1", "faithfulness", 0.8)]


def test_fetch_scores_default_is_unchanged_for_run_selection(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> None:
    """The filter bar's run selection passes a model filter; it must not raise."""
    index = _index(make_capsule, capsule_dir, model_call, score, "sqlite")
    try:
        rows = index.fetch_scores(parse_where("model = m1"), None, _UNTIL)
    finally:
        index.close()
    assert rows == []
