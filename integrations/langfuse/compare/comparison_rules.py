"""The scoring and the losing rules of the Langfuse comparison, fixed before any run.

No Langfuse and no NovaFabric import, and no judgement call: a reader per store gives an
answer to every case, the harness writes down what really happened, and these functions say
who was right and who lost. ``None`` means the store does not say.

Status: nothing has been run. The readers and the run itself are not written yet.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

CORRECT, WRONG, NO_ANSWER, UNSTABLE = "correct", "wrong", "no_answer", "unstable"

LANGFUSE, WITH_CODE, NOVAFABRIC, BOTH = "langfuse", "langfuse+code", "novafabric", "both"
#: A control, not a contender: the spans of ``langfuse`` imported into a capsule.
IMPORTED = "imported"
ARMS = (LANGFUSE, WITH_CODE, NOVAFABRIC, BOTH)

#: The number of cases of each of the ten questions.
CASES = {1: 5, 2: 3, 3: 3, 4: 4, 5: 3, 6: 4, 7: 3, 8: 3, 9: 3, 10: 1}
#: Questions about the run. 6 is about the stored record and 7 about who recorded it.
ABOUT_THE_RUN = frozenset({1, 2, 3, 4, 5, 8, 9, 10})

Case = tuple[int, str]
Results = Mapping[Case, str]


def score(answer: object, truth: object) -> str:
    """One answer against what the program itself wrote down."""
    if answer is None:
        return NO_ANSWER
    return CORRECT if answer == truth else WRONG


def joined(first: object, second: object) -> tuple[object, bool]:
    """The answer of ``both`` from its two stores, and whether they contradict each other.

    A silent store lets the other one answer. A contradiction is no answer.
    """
    if first is None:
        return second, False
    if second is None or first == second:
        return first, False
    return None, True


def over_rounds(results: Sequence[str]) -> str:
    """One result of a case from its rounds. It counts only if every round agrees."""
    if not results:
        return NO_ANSWER
    return results[0] if len(set(results)) == 1 else UNSTABLE


def counted(results: Results, question: int) -> Counter[str]:
    return Counter(result for (number, _), result in results.items() if number == question)


def question_winner(first: Results, second: Results, question: int) -> int:
    """1 if *first* wins the question, -1 if *second* does, 0 for neither.

    A question is lost by the store with more wrong answers. If those are equal, by the one
    with fewer correct ones.
    """
    a, b = counted(first, question), counted(second, question)
    key_a, key_b = (-a[WRONG], a[CORRECT]), (-b[WRONG], b[CORRECT])
    return (key_a > key_b) - (key_a < key_b)


def novafabric_loses_as_a_whole(results: Mapping[str, Results], *, code_costs_less: bool) -> bool:
    """``langfuse+code`` is at least as good in questions 1 to 6, 9 and 10 and costs less."""
    return code_costs_less and all(
        question_winner(results[WITH_CODE], results[NOVAFABRIC], question) >= 0
        for question in (1, 2, 3, 4, 5, 6, 9, 10)
    )


def novafabric_is_only_for_proof_and_repeating(results: Mapping[str, Results]) -> bool:
    """NovaFabric is better than ``langfuse+code`` in nothing but questions 6, 7 and 8."""
    better = {
        question for question in CASES
        if question_winner(results[NOVAFABRIC], results[WITH_CODE], question) > 0
    }
    return better <= {6, 7, 8}


def use_both_is_allowed(results: Mapping[str, Results]) -> bool:
    """``both`` has more correct answers than each alone, and no more wrong than the better."""
    def total(arm: str, result: str) -> int:
        return sum(1 for value in results[arm].values() if value == result)

    return (
        total(BOTH, CORRECT) > max(total(LANGFUSE, CORRECT), total(NOVAFABRIC, CORRECT))
        and total(BOTH, WRONG) <= min(total(LANGFUSE, WRONG), total(NOVAFABRIC, WRONG))
    )


def wrong_answers(results: Results) -> list[Case]:
    """Every case a store answered wrongly. The summary names each one of NovaFabric."""
    return sorted(case for case, result in results.items() if result == WRONG)


@dataclass(frozen=True)
class Controls:
    """What must fail. The run is void if one of them does not."""

    empty_store: Results
    #: The cases that depend on two runs, scored with the truth of the two exchanged.
    swapped_truth: Results
    imported: Results
    langfuse: Results
    #: What ``imported`` said to question 7, for each case.
    imported_recorder_answers: Sequence[object]
    fake_server_was_refused: bool
    untouched_store_called_altered: bool


def void_reasons(controls: Controls) -> list[str]:
    """Why the run counts for nothing; empty if every control failed as it must."""
    reasons = []
    if CORRECT in controls.empty_store.values():
        reasons.append("an empty store got a correct answer")
    if controls.swapped_truth and set(controls.swapped_truth.values()) <= {CORRECT}:
        reasons.append("the scoring says correct with the truth of two runs exchanged")
    if "seen" in controls.imported_recorder_answers:
        reasons.append("an imported record was reported as seen")
    if any(
        result == CORRECT and controls.langfuse.get(case) != CORRECT
        for case, result in controls.imported.items()
        if case[0] in ABOUT_THE_RUN
    ):
        reasons.append("the import answers about the run what Langfuse cannot")
    if not controls.fake_server_was_refused:
        reasons.append("a fake receiver was accepted in place of Langfuse")
    if controls.untouched_store_called_altered:
        reasons.append("an untouched store was called altered")
    return reasons


def table(results: Mapping[str, Results]) -> str:
    """One row per question and no total: the number of cases per question is our choice."""
    arms = [arm for arm in (*ARMS, IMPORTED) if arm in results]
    rows = ["| Question | " + " | ".join(arms) + " |", "|---" * (len(arms) + 1) + "|"]
    for question in CASES:
        cells = []
        for arm in arms:
            found = counted(results[arm], question)
            cells.append(", ".join(
                f"{found[result]} {result.replace('_', ' ')}"
                for result in (CORRECT, WRONG, NO_ANSWER, UNSTABLE) if found[result]
            ) or "not asked")
        rows.append(f"| {question} | " + " | ".join(cells) + " |")
    return "\n".join(rows) + "\n"
