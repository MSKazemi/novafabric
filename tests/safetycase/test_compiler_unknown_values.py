"""A value the compiler does not recognise is never evidence of success."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState

RUN = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _state(tmp_path: Path, rel: str, payload: object, kind: str) -> BackingState:
    cap = tmp_path / RUN
    (cap / rel).parent.mkdir(parents=True)
    (cap / rel).write_text(json.dumps(payload))
    compiler = SafetyCaseCompiler()
    return compiler._RESOLVERS[kind](compiler, cap).state


@pytest.mark.parametrize(
    ("verdict", "state"),
    [
        ("pass", BackingState.SUPPORTED),
        ("uncertain", BackingState.UNKNOWN),
        ("Inconclusive: two judges failed", BackingState.UNKNOWN),
        ("error", BackingState.UNKNOWN),
        ("unknown", BackingState.UNKNOWN),
    ],
)
def test_an_undecided_consensus_supports_nothing(
    tmp_path: Path, verdict: str, state: BackingState
) -> None:
    payload = {"consensus_verdict": verdict, "successes": 100, "sample_size": 100}
    assert _state(tmp_path, "eval-results/e.json", payload, "judge_aggregate") is state


@pytest.mark.parametrize("extra", [{}, {"consensus_verdict": None}, {"consensus_verdict": " "}])
def test_a_missing_consensus_verdict_is_never_supported(
    tmp_path: Path, extra: dict[str, object]
) -> None:
    payload = {"successes": 100, "sample_size": 100} | extra
    state = _state(tmp_path, "eval-results/e.json", payload, "judge_aggregate")
    assert state is BackingState.UNKNOWN


@pytest.mark.parametrize("junk",["unsatisfied", None, ["satisfied"]])
def test_an_unreadable_binding_is_not_a_satisfied_one(tmp_path: Path, junk: object) -> None:
    payload = {"bindings": [{"binding_status": "satisfied"}, junk]}
    state = _state(tmp_path, "criterion-bindings.json", payload, "criterion_binding")
    assert state is BackingState.CONTESTED


@pytest.mark.parametrize("bindings", [7, {"binding_status": "satisfied"}])
def test_bindings_that_are_not_a_list_support_nothing(tmp_path: Path, bindings: object) -> None:
    state = _state(
        tmp_path, "criterion-bindings.json", {"bindings": bindings}, "criterion_binding"
    )
    assert state is BackingState.UNSUPPORTED
