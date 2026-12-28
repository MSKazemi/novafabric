"""``--mode semantic`` compares a bounded part of a large run and never scores it."""

from __future__ import annotations

import difflib
import itertools
import json
from pathlib import Path

import pytest

from novafabric.replay import ReplayEngine, ReplayFlags, _semantic
from novafabric.replay._semantic import compare_responses

TEXTS = ["the run was approved", "the run was rejected", "no verdict", "approved"]


def _mean(texts: list[str]) -> float:
    ratios = [
        difflib.SequenceMatcher(None, a, b).ratio()
        for a, b in itertools.combinations(texts, 2)
    ]
    return round(sum(ratios) / len(ratios), 4)


def test_a_run_within_the_limits_has_the_score_it_always_had() -> None:
    result = compare_responses(TEXTS)
    assert (result.score, result.reason, result.incomplete) == (_mean(TEXTS), None, False)


def test_the_sampled_pairs_are_distinct_and_cover_the_pair_space() -> None:
    pairs = [_semantic._pair(k) for k in range(10)]
    assert sorted(pairs) == list(itertools.combinations(range(5), 2))


def test_past_the_pair_limit_there_is_no_score(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_semantic, "MAX_PAIRS", 2)
    result = compare_responses(["same"] * 4)
    assert result.score is None and result.incomplete
    assert result.reason is not None
    assert "2 of 6 pairs of responses with text compared (the limit of 2 pairs)" in result.reason
    assert result == compare_responses(["same"] * 4)  # the same pairs every time


def test_a_response_over_the_length_limit_is_not_a_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_semantic, "MAX_CHARS", 4)
    # Equal up to the limit, different after it.
    result = compare_responses(["same-one", "same-two"])
    assert result.score is None and result.incomplete
    assert result.reason is not None
    assert "2 of 2 responses with text are longer than 4 characters" in result.reason


def test_a_long_response_with_no_pair_is_not_reported_as_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_semantic, "MAX_CHARS", 4)
    result = compare_responses(["", "long enough"])
    assert result.score is None and result.incomplete
    assert result.reason is not None
    assert "1 of 1 responses with text are longer than 4 characters" in result.reason
    assert "no text was compared" in result.reason
    assert "were compared only" not in result.reason
    assert "1 of them were in no compared pair" in result.reason


def test_a_long_response_left_out_by_a_limit_is_not_reported_as_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_semantic, "MAX_CHARS", 4)
    monkeypatch.setattr(_semantic, "MAX_PAIRS", 1)
    result = compare_responses(["long-one", "long-two", "long-three"])
    assert result.reason is not None
    assert "3 of 3 responses with text are longer than 4 characters" in result.reason
    assert "1 of them were in no compared pair" in result.reason
    assert "were compared only" not in result.reason


@pytest.mark.parametrize("count", [2, 3])
def test_responses_that_all_lack_text_get_no_score(count: int) -> None:
    result = compare_responses([""] * count)
    assert (result.score, result.incomplete) == (None, False)
    assert result.reason is not None
    assert f"none of the {count} model responses has text" in result.reason


@pytest.mark.parametrize(
    ("texts", "score"), [(["", "abc"], 0.0), (["", "", "abc"], 0.3333)]
)
def test_a_response_without_text_still_counts_against_one_with_text(
    texts: list[str], score: float
) -> None:
    assert compare_responses(texts).score == score


def test_one_response_without_text_is_not_called_one_with_text() -> None:
    reason = compare_responses([""]).reason or ""
    assert "fewer than 2 model responses (1)" in reason


def test_empty_responses_do_not_count_toward_the_pair_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool-call-only turns are free, and the score stays the mean over every pair."""
    texts = ["", *TEXTS[:2], "", ""]
    monkeypatch.setattr(_semantic, "MAX_PAIRS", 1)
    result = compare_responses(texts)
    assert (result.score, result.incomplete) == (_mean(texts), False)


def test_a_few_hundred_responses_are_within_the_pair_limit() -> None:
    assert _semantic.MAX_PAIRS >= 300 * 299 // 2


def test_the_time_limit_stops_the_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_semantic, "TIME_LIMIT_SECONDS", 0.0)
    result = compare_responses(TEXTS)
    assert result.score is None and result.incomplete
    assert result.reason is not None
    assert "0 of 6 pairs of responses with text compared (the time limit of 0 s)" in result.reason


def test_a_cut_replay_is_not_a_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_semantic, "MAX_PAIRS", 1)
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(json.dumps({"run_id": "run-long"}))
    call = {"gen_ai.response.choices": [{"message": {"content": "same"}}]}
    (cap / "model-calls.jsonl").write_text("".join(json.dumps(call) + "\n" for _ in range(3)))

    result = ReplayEngine(
        capsule_dir=cap, flags=ReplayFlags(mode="semantic"), base_dir=tmp_path / "replays"
    ).run()

    assert (result.status, result.exit_code) == ("failure", 1)
    assert result.similarity_score is None and result.matched_run_id is None
    assert (result.divergence_reason or "").startswith("incomplete comparison:")
