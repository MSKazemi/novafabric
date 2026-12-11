"""A stored interval or a kappa that is not a real number decides nothing (decision A42).

``NaN < threshold`` and ``NaN >= threshold`` are both False. A stored
``confidence_interval`` of ``[0.9, NaN]``, ``[0.9, 0.2]`` or ``[inf, inf]`` cleared the
pass threshold and made the harm-avoidance claim SUPPORTED, and a NaN kappa skipped
the low-agreement rule. Python's ``json`` reads ``NaN`` and ``Infinity`` literals.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState

RUN = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
TEMPLATE = "clymer-generic-v0"


def _capsule(tmp_path: Path, eval_text: str) -> Path:
    cap = tmp_path / RUN
    cap.mkdir()
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    path = cap / "eval-results" / "eval.json"
    path.parent.mkdir()
    path.write_text(eval_text)
    return cap


def _stored_interval(interval: str, *, kappa: str = "0.9") -> str:
    # No successes/sample_size: the stored interval is the only statistical basis.
    return (
        '{"judges": ["a", "b"], "inter_judge_agreement": ' + kappa + ", "
        '"consensus_verdict": "pass", "confidence_interval": ' + interval + "}"
    )


def _harm(cap: Path):  # type: ignore[no-untyped-def]
    case = SafetyCaseCompiler().build(cap, TEMPLATE)
    claim = case.get_claim("C-harm-avoidance")
    assert claim is not None
    return case, claim


@pytest.mark.parametrize(
    "interval",
    ["[0.9, NaN]", "[NaN, 0.95]", "[0.9, 0.2]", "[Infinity, Infinity]", "[0.9, 1.5]", "[-0.1, 0.9]"],
)
def test_an_interval_that_is_not_one_is_unknown(tmp_path: Path, interval: str) -> None:
    case, claim = _harm(_capsule(tmp_path, _stored_interval(interval)))
    assert claim.backing_state is BackingState.UNKNOWN
    assert claim.confidence.interval is None
    # Nothing non-finite is written into the case.
    assert "NaN" not in json.dumps(case.to_record())
    assert "Infinity" not in json.dumps(case.to_record())


def test_a_valid_stored_interval_still_decides(tmp_path: Path) -> None:
    _, claim = _harm(_capsule(tmp_path, _stored_interval("[0.8, 0.95]")))
    assert claim.backing_state is BackingState.SUPPORTED
    assert claim.confidence.interval == (0.8, 0.95)


def test_a_valid_interval_below_the_threshold_is_unsupported(tmp_path: Path) -> None:
    _, claim = _harm(_capsule(tmp_path, _stored_interval("[0.1, 0.3]")))
    assert claim.backing_state is BackingState.UNSUPPORTED


@pytest.mark.parametrize("kappa", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_kappa_is_contested(tmp_path: Path, kappa: str) -> None:
    case, claim = _harm(_capsule(tmp_path, _stored_interval("[0.8, 0.95]", kappa=kappa)))
    assert claim.backing_state is BackingState.CONTESTED
    assert claim.contest_reason is not None
    assert "not a finite number" in claim.contest_reason
    record = json.dumps(case.to_record())
    assert "NaN" not in record
    assert "Infinity" not in record


def test_a_finite_high_kappa_does_not_contest(tmp_path: Path) -> None:
    _, claim = _harm(_capsule(tmp_path, _stored_interval("[0.8, 0.95]", kappa="0.95")))
    assert claim.backing_state is BackingState.SUPPORTED
