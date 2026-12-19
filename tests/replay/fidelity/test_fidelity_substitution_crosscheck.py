"""The engine's ``recorded_call_substitution_exercised`` against the independent oracles.

The engine writes the field from its own events. Here the other side is the capture-phase
oracles (the stand-in model server and the tool body counter): a workload they saw make a
model or tool call must replay with the field true, and one that made none with it false.
A replay refused before its command runs writes no field at all.
"""

from __future__ import annotations

import pytest

from replay.fidelity._harness import SCENARIOS, Corpus, Scenario

#: No model, tool, socket or file: nothing to substitute.
_CALLS_NOTHING = Scenario("S0", "workload that exercises no surface", (), surface="nothing")
#: Refused before the command runs (an unserved Ollama call): nothing to report, so absent.
_REFUSED = "S9"
_SCENARIOS = [f"S{n}" for n in range(1, 14) if f"S{n}" != _REFUSED]


def _oracle_exercised(live: dict[str, int]) -> bool:
    return live["model"] > 0 or live["tool"] > 0


def test_a_workload_that_calls_nothing_exercises_no_substitution(corpus: Corpus) -> None:
    captured = corpus.harness.capture(_CALLS_NOTHING, name="S0-crosscheck")
    score = corpus.harness.replay(captured, name="crosscheck")

    assert _oracle_exercised(score.capture.live) is False, score
    assert score.report["recorded_call_substitution_exercised"] is False, score


@pytest.mark.parametrize("sid", _SCENARIOS)
def test_the_engine_field_agrees_with_the_oracles(corpus: Corpus, sid: str) -> None:
    assert sid in SCENARIOS
    score = corpus.score(sid)

    assert _oracle_exercised(score.capture.live) is True, score
    assert score.report["recorded_call_substitution_exercised"] is True, score


def test_a_refused_replay_writes_no_field(corpus: Corpus) -> None:
    score = corpus.score(_REFUSED)

    assert _oracle_exercised(score.capture.live) is True, score
    assert score.replay.started is False, score
    assert score.report["recorded_call_substitution_exercised"] is None, score
