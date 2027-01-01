"""The scoring and losing rules of the Langfuse comparison, on made-up results.

Nothing here runs Langfuse or NovaFabric: it shows that the rules cannot be satisfied by an
empty store, by exchanged truths, or by an import that knows more than its source.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

_PATH = Path(__file__).resolve().parents[2] / "integrations/langfuse/compare/comparison_rules.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("langfuse_comparison_rules", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rules = _load()


def _all(result: str) -> dict[tuple[int, str], str]:
    """Every case of every question with one result."""
    return {
        (question, str(number)): result
        for question, count in rules.CASES.items()
        for number in range(count)
    }


def _with(base: str, **questions: str) -> dict[tuple[int, str], str]:
    """*base* everywhere, except ``q7="wrong"`` and the like."""
    results = _all(base)
    for name, result in questions.items():
        for case in results:
            if case[0] == int(name[1:]):
                results[case] = result
    return results


def test_there_are_thirty_two_cases() -> None:
    assert sum(rules.CASES.values()) == 32


@pytest.mark.parametrize(
    ("answer", "truth", "result"),
    [(None, "a", "no_answer"), ("a", "a", "correct"), ("b", "a", "wrong"), ([], [], "correct")],
)
def test_an_answer_is_correct_wrong_or_missing(answer: Any, truth: Any, result: str) -> None:
    assert rules.score(answer, truth) == result


def test_both_answers_with_the_store_that_speaks_and_not_over_a_contradiction() -> None:
    assert rules.joined(None, "b") == ("b", False)
    assert rules.joined("a", None) == ("a", False)
    assert rules.joined("a", "a") == ("a", False)
    assert rules.joined("a", "b") == (None, True)


def test_a_case_counts_only_if_every_round_agrees() -> None:
    assert rules.over_rounds(["correct"] * 3) == "correct"
    assert rules.over_rounds(["correct", "wrong", "correct"]) == "unstable"
    assert rules.over_rounds([]) == "no_answer"


def test_a_wrong_answer_loses_the_question_whatever_else_is_correct() -> None:
    careful = {(1, "a"): "no_answer", (1, "b"): "no_answer"}
    bold = {(1, "a"): "correct", (1, "b"): "wrong"}

    assert rules.question_winner(careful, bold, 1) == 1
    assert rules.question_winner(bold, careful, 1) == -1


def test_novafabric_loses_as_a_whole_only_if_the_rival_also_costs_less() -> None:
    results = {"langfuse+code": _all("correct"), "novafabric": _with("correct", q7="wrong")}

    assert rules.novafabric_loses_as_a_whole(results, code_costs_less=True)
    assert not rules.novafabric_loses_as_a_whole(results, code_costs_less=False)


def test_one_better_counted_question_means_novafabric_did_not_lose_as_a_whole() -> None:
    results = {"langfuse+code": _with("correct", q4="no_answer"), "novafabric": _all("correct")}

    assert not rules.novafabric_loses_as_a_whole(results, code_costs_less=True)


def test_better_only_in_proof_and_repeating_is_said_so() -> None:
    rival = _with("correct", q6="no_answer", q7="no_answer", q8="no_answer")
    results = {"langfuse+code": rival, "novafabric": _all("correct")}

    assert rules.novafabric_is_only_for_proof_and_repeating(results)

    results["langfuse+code"] = _with("correct", q1="no_answer", q7="no_answer")

    assert not rules.novafabric_is_only_for_proof_and_repeating(results)


def test_use_both_needs_more_correct_and_no_more_wrong() -> None:
    results = {
        "langfuse": _with("correct", q6="no_answer", q7="no_answer"),
        "novafabric": _with("correct", q9="no_answer"),
        "both": _all("correct"),
    }
    assert rules.use_both_is_allowed(results)

    results["both"] = _with("correct", q10="wrong")
    assert not rules.use_both_is_allowed(results)


def test_every_wrong_answer_is_named() -> None:
    assert rules.wrong_answers({(6, "swapped"): "wrong", (1, "a"): "correct"}) == [(6, "swapped")]


def _controls(**changes: Any) -> Any:
    values: dict[str, Any] = {
        "empty_store": _all("no_answer"),
        "swapped_truth": _all("wrong"),
        "imported": _all("no_answer"),
        "langfuse": _all("no_answer"),
        "imported_recorder_answers": ["told", "told", "not seen"],
        "fake_server_was_refused": True,
        "untouched_store_called_altered": False,
    }
    return rules.Controls(**{**values, **changes})


def test_controls_that_fail_as_they_must_leave_the_run_valid() -> None:
    assert rules.void_reasons(_controls()) == []


@pytest.mark.parametrize(
    "change",
    [
        {"empty_store": _with("no_answer", q5="correct")},
        {"swapped_truth": _all("correct")},
        {"swapped_truth": _with("wrong", q5="correct")},
        {"imported_recorder_answers": ["seen"]},
        {"imported": _with("no_answer", q1="correct")},
        {"fake_server_was_refused": False},
        {"untouched_store_called_altered": True},
    ],
    ids=["empty", "swapped", "swapped-in-part", "seen", "import-knows-more", "fake-server", "untouched"],
)
def test_a_control_that_does_not_fail_voids_the_run(change: dict[str, Any]) -> None:
    assert len(rules.void_reasons(_controls(**change))) == 1


def test_an_import_may_notice_an_edit_of_itself_that_langfuse_cannot() -> None:
    assert rules.void_reasons(_controls(imported=_with("no_answer", q6="correct"))) == []


def test_the_table_has_a_row_per_question_and_no_total() -> None:
    text = rules.table({"langfuse": _all("correct"), "novafabric": _all("no_answer")})

    assert len(text.strip().splitlines()) == 2 + len(rules.CASES)
    assert "total" not in text.lower()
