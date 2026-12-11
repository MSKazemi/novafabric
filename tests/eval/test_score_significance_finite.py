# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""A score's significance bounds must be finite (the eval-02 rule, one level down).

``Score`` refused a NaN/inf ``value`` but accepted one in ``significance.ci_low`` /
``ci_high``. pydantic serialises those as ``null``, so the appended line failed
every later ``read_scores`` and the capsule refused every later submission.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from novafabric.eval.score_submission import SubmissionInvalidError, submit
from novafabric.eval.scores import SCORES_FILENAME, Score, SignificanceBlock, read_scores

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"

_NON_FINITE = [float("nan"), float("inf"), float("-inf")]


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (cap / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "span_digest": _SPAN}) + "\n"
    )
    return cap


def _submit(capsule: Path, tmp_path: Path, significance: Any) -> Any:
    return submit(
        capsule,
        name="answer_correct",
        value=0.87,
        value_type="numeric",
        evaluator_id="ci://acme/repo#judge@v3",
        subject=_SPAN,
        eval_card_digest=_CARD,
        significance=significance,
        db_path=tmp_path / "registry.db",
    )


def _block(**over: float) -> dict[str, Any]:
    block: dict[str, Any] = {
        "method": "wilson",
        "ci_low": 0.8,
        "ci_high": 0.93,
        "confidence": 0.95,
    }
    block.update(over)
    return block


# ── success ────────────────────────────────────────────────────────────────────


def test_finite_significance_round_trips_through_the_log(
    capsule: Path, tmp_path: Path
) -> None:
    result = _submit(capsule, tmp_path, _block())
    assert result.idempotent_replay is False
    stored = read_scores(capsule / SCORES_FILENAME)
    assert len(stored) == 1
    sig = stored[0].significance
    assert sig is not None
    assert (sig.ci_low, sig.ci_high, sig.confidence) == (0.8, 0.93, 0.95)


# ── failure: refused, nothing written, the log stays readable ──────────────────


@pytest.mark.parametrize("field", ["ci_low", "ci_high", "confidence"])
@pytest.mark.parametrize("bad", _NON_FINITE)
def test_non_finite_bound_is_refused_and_nothing_is_written(
    capsule: Path, tmp_path: Path, field: str, bad: float
) -> None:
    with pytest.raises(SubmissionInvalidError, match="finite"):
        _submit(capsule, tmp_path, _block(**{field: bad}))
    assert not (capsule / SCORES_FILENAME).exists()


def test_a_refused_bound_does_not_block_the_next_submission(
    capsule: Path, tmp_path: Path
) -> None:
    _submit(capsule, tmp_path, _block())
    with pytest.raises(SubmissionInvalidError):
        _submit(capsule, tmp_path, _block(ci_low=float("nan")))
    # Before the fix the NaN line was appended as ``null`` and this raised
    # CapsuleUnusableError: the log no reader accepts.
    _submit(capsule, tmp_path, _block(ci_high=0.99))
    assert len(read_scores(capsule / SCORES_FILENAME)) == 2


# ── edge: the model itself, not only the submission path ───────────────────────


@pytest.mark.parametrize("bad", _NON_FINITE)
def test_significance_block_refuses_a_non_finite_bound_directly(bad: float) -> None:
    with pytest.raises(ValidationError, match="finite"):
        SignificanceBlock(method="sprt", ci_low=bad, ci_high=1.0, confidence=0.9)


def test_a_score_built_in_python_cannot_carry_a_non_finite_bound() -> None:
    with pytest.raises(ValidationError, match="finite"):
        Score(
            subject=_SPAN,
            name="m",
            value=0.5,
            value_type="numeric",
            source="code",
            evaluator_id="e",
            eval_card_digest=_CARD,
            significance=_block(ci_high=float("inf")),
        )


def test_boundary_values_are_still_accepted() -> None:
    block = SignificanceBlock(method="wilson", ci_low=0.0, ci_high=1.0, confidence=1.0)
    assert (block.ci_low, block.ci_high, block.confidence) == (0.0, 1.0, 1.0)
    # Negative bounds are legal (a difference-of-means interval can straddle 0).
    assert SignificanceBlock(
        method="wilson", ci_low=-0.25, ci_high=0.1, confidence=0.5
    ).ci_low == -0.25
