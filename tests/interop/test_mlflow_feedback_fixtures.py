"""Golden fixtures of imported MLflow feedback: the returned receipt and the stored lines."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args

import jsonschema
import pytest
from pydantic import ValidationError

from novafabric.eval.scores import Score, effective_scores, read_scores
from novafabric.interop.mlflow_feedback import FeedbackImportReceipt, ItemStatus

FIXTURES = Path(__file__).parents[1] / "fixtures" / "mlflow_feedback"
SCHEMA = Path(__file__).parents[2] / "schemas" / "score-v1.schema.json"
STORED = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_the_receipt_fixture_shows_every_status() -> None:
    receipt = FeedbackImportReceipt.model_validate(_load("receipt_valid.json"))

    assert {item.status for item in receipt.items} == set(get_args(ItemStatus))


@pytest.mark.parametrize("case", sorted(_load("receipt_invalid.json")))
def test_a_wrong_receipt_is_refused(case: str) -> None:
    with pytest.raises(ValidationError):
        FeedbackImportReceipt.model_validate(_load("receipt_invalid.json")[case])


def test_the_stored_lines_are_scores_and_a_reinstated_one_counts_alone() -> None:
    path = FIXTURES / "scores_valid.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        STORED.validate(json.loads(line))
    scores = read_scores(path)

    assert [score.imported for score in scores] == [True] * 4
    assert [score.score_id for score in effective_scores(scores)] == [scores[-1].score_id]
    assert effective_scores(scores[:3]) == []


@pytest.mark.parametrize("case", sorted(_load("scores_invalid.json")))
def test_a_wrong_stored_line_is_refused_by_the_schema_and_the_model(case: str) -> None:
    line = _load("scores_invalid.json")[case]
    assert not STORED.is_valid(line)
    with pytest.raises(ValidationError):
        Score.model_validate(line)
