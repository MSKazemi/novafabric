"""The signed system card says which scores of a sealed capsule its seal covers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.compliance.system_card import SystemCardGenerator
from novafabric.eval.score_store import append_capsule_score
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, append_score

from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    _captured,
    _isolated,
    _seal,
)


def _score(value: bool = False, **extra: Any) -> Score:
    return Score(
        subject="sha256:" + "a" * 64,
        name="answer_correct",
        value=value,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.CODE,
        evaluator_id="ci://grader",
        eval_card_digest="sha256:" + "b" * 64,
        **extra,
    )


def _scores(capsule: Path) -> dict[str, Any]:
    scores = SystemCardGenerator().build_card(capsule)["scores"]
    assert scores is not None
    return dict(scores)


def test_a_score_sealed_with_the_capsule_is_sealed_and_a_stored_one_is_not(
    tmp_path: Path,
) -> None:
    capsule = _captured(tmp_path)
    append_score(capsule / "scores.jsonl", _score(True))
    _seal(capsule, tmp_path)
    append_capsule_score(capsule, _score(False))

    scores = _scores(capsule)

    assert scores["capsule_log"] == "sealed"
    assert [(e["origin"], e["coverage"], e["value"]) for e in scores["entries"]] == [
        ("capsule", "sealed", True),
        ("score_store", "not_covered", False),
    ]
    assert scores["coverage"] == {"sealed": 1, "not_covered": 1}


def test_a_stored_withdrawal_applies_to_a_sealed_score(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    first = _score(False)
    append_score(capsule / "scores.jsonl", first)
    _seal(capsule, tmp_path)
    append_capsule_score(capsule, _score(False, supersedes=first.score_id, withdrawn=True))

    scores = _scores(capsule)

    assert (scores["effective"], scores["set_aside"], scores["entries"]) == (0, 2, [])


def test_a_score_log_added_after_sealing_is_listed_as_not_covered(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    (capsule / "scores.jsonl").write_text(_score().model_dump_json(exclude_none=True) + "\n")

    scores = _scores(capsule)

    assert scores["capsule_log"] == "not_covered"
    assert [e["coverage"] for e in scores["entries"]] == ["not_covered"]


def test_a_sealed_score_log_that_was_edited_refuses_the_card(tmp_path: Path) -> None:
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError

    capsule = _captured(tmp_path)
    append_score(capsule / "scores.jsonl", _score(False))
    _seal(capsule, tmp_path)
    log = capsule / "scores.jsonl"
    log.write_text(log.read_text().replace("false", "true"))

    with pytest.raises(CapsuleSealInvalidError):
        SystemCardGenerator().build_card(capsule)
