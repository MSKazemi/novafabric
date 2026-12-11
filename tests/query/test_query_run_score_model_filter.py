"""``run_query`` refuses a model filter on a score aggregation (owner decision A51)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from novafabric.query import QueryParseError, run_query, select_run_ids
from novafabric.query.parser import parse_where, validate_query_object

CapsuleFactory = Callable[..., Path]
RecordFactory = Callable[..., dict[str, Any]]


@pytest.fixture
def capsules(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> Path:
    make_capsule(
        "run-1",
        created_at="2026-07-10T00:00:00Z",
        model_calls=[model_call(model="m1", cost=0.01)],
        scores=[score("faithfulness", 0.8)],
    )
    return capsule_dir


@pytest.mark.parametrize("scope", ["node", "tree"])
def test_a_score_aggregation_with_a_model_filter_is_refused(
    capsules: Path, scope: str
) -> None:
    plan = validate_query_object(
        {"select": ["avg(score[faithfulness])"], "where": "model = m1", "scope": scope}
    )
    with pytest.raises(QueryParseError, match="score rows have no model"):
        run_query(plan, capsules, use_cache=False)


def test_a_call_aggregation_with_a_model_filter_still_runs(capsules: Path) -> None:
    plan = validate_query_object({"select": ["sum(cost)"], "where": "model = m1"})
    assert run_query(plan, capsules, use_cache=False)["row_count"] == 1


def test_run_selection_with_a_model_filter_still_runs(capsules: Path) -> None:
    selection = select_run_ids(parse_where("model = m1"), capsules, use_cache=False)
    assert list(selection.run_ids) == ["run-1"]
