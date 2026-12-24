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

"""Feed saved score receipts into the standing regression alarm (experimental).

:func:`score_window` reads receipts made by
:func:`novafabric.interop.mlflow_scores.score_receipt` next to the local capsules
they name; :func:`window_alarm` passes the result to
:func:`novafabric.assure.alarm.evaluate`. Neither contacts MLflow or writes
anything, and ``mlflow`` is not imported.

The caller names every run that should have a score. A run for which a pass or a
fail cannot be shown is *unknown*: it is counted, left out of the outcomes, and
stops a ``no-regression`` verdict.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric.assure import alarm
from novafabric.interop.mlflow_link import MlflowLinkError, _capsule_identity
from novafabric.interop.mlflow_scores import UNKNOWN, ScoreReceipt

UnknownReason = Literal[
    "capsule_unusable",
    "no_receipt",
    "capsule_changed",
    "old_receipt",
    "no_score",
    "scorer_version_mismatch",
    "scorer_error",
    "not_boolean",
]


class RunOutcome(BaseModel):
    """One expected run: ``True`` passed, ``False`` failed, ``None`` unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capsule: str
    run_id: str | None
    outcome: bool | None
    reason: UnknownReason | None = None


class ScoreWindow(BaseModel):
    """One score over the expected runs, in the order the caller gave them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    scorer_version: str
    runs: tuple[RunOutcome, ...]

    @property
    def expected(self) -> int:
        return len(self.runs)

    @property
    def unknown(self) -> int:
        return sum(run.outcome is None for run in self.runs)

    @property
    def outcomes(self) -> tuple[int, ...]:
        """``1``/``0`` for the runs that have an outcome. Says nothing about the rest."""
        return tuple(int(run.outcome) for run in self.runs if run.outcome is not None)


def _taken_at(receipt: ScoreReceipt) -> datetime:
    moment = datetime.fromisoformat(receipt.created_at)
    if moment.tzinfo is None:
        raise ValueError(f"receipt created_at has no UTC offset: {receipt.created_at[:40]!r}")
    return moment


def _latest_per_trace(receipts: Sequence[ScoreReceipt]) -> list[ScoreReceipt]:
    """The newest receipt of each trace; receipts taken at the same instant all stay."""
    newest: dict[str, datetime] = {}
    for receipt in receipts:
        moment = _taken_at(receipt)
        trace = receipt.mlflow_trace_id
        newest[trace] = max(moment, newest.get(trace, moment))
    return [r for r in receipts if _taken_at(r) == newest[r.mlflow_trace_id]]


def _outcome(
    receipts: Sequence[ScoreReceipt],
    digest: str,
    name: str,
    scorer_version: str,
    not_before: datetime | None,
) -> tuple[bool | None, UnknownReason | None]:
    """A recorded failure wins; otherwise any gap makes the run unknown."""
    if not receipts:
        return None, "no_receipt"
    gaps: list[UnknownReason] = []
    failed = False
    for receipt in _latest_per_trace(receipts):
        if receipt.capsule_digest != digest:
            gaps.append("capsule_changed")
            continue
        if not_before is not None and _taken_at(receipt) < not_before:
            gaps.append("old_receipt")
            continue
        scores = [s for s in receipt.scores if s.name == name and s.valid]
        if not scores:
            gaps.append("no_score")
        for score in scores:
            if score.scorer_version != scorer_version:
                gaps.append("scorer_version_mismatch")
            elif score.error:
                gaps.append("scorer_error")
            elif not isinstance(score.value, bool):
                gaps.append("not_boolean")
            elif not score.value:
                failed = True
    if failed:
        return False, None
    if gaps:
        return None, gaps[0]
    return True, None


def score_window(
    capsule_dirs: Sequence[str | Path],
    receipts: Sequence[ScoreReceipt],
    *,
    name: str,
    scorer_version: str,
    not_before: datetime | None = None,
) -> ScoreWindow:
    """One pass, fail or unknown per capsule for the boolean score *name*.

    ``capsule_dirs`` are all the runs that should have been scored, oldest first.
    ``scorer_version`` is the version that counts; other or undeclared versions
    are unknown. ``not_before`` makes receipts taken earlier unknown; it is when
    the receipt was taken, not when MLflow scored. Receipts of other capsules are
    ignored.

    Raises:
        ValueError: no capsules, the same run twice, no scorer version, or a
            time (``not_before`` or a receipt's) that is unusable or has no
            UTC offset.
    """
    if not capsule_dirs:
        raise ValueError("no capsule given: there is no population to report on")
    if not scorer_version.strip() or scorer_version == UNKNOWN:
        raise ValueError("scorer_version must name the version that counts")
    if not_before is not None and not_before.tzinfo is None:
        raise ValueError("not_before needs a UTC offset")
    by_run: dict[str, list[ScoreReceipt]] = {}
    for receipt in receipts:
        by_run.setdefault(receipt.capsule_run_id, []).append(receipt)

    runs: list[RunOutcome] = []
    seen: set[str] = set()
    for raw in capsule_dirs:
        directory = Path(raw)
        try:
            run_id, digest, _, _ = _capsule_identity(directory)
            usable = incomplete_capsule_kind(directory) is None
        except (MlflowLinkError, OSError):
            runs.append(
                RunOutcome(
                    capsule=directory.name, run_id=None, outcome=None, reason="capsule_unusable"
                )
            )
            continue
        if run_id in seen:
            raise ValueError(f"run {run_id} is listed twice")
        seen.add(run_id)
        outcome, reason = (
            _outcome(by_run.get(run_id, []), digest, name, scorer_version, not_before)
            if usable
            else (None, "capsule_unusable")
        )
        runs.append(
            RunOutcome(capsule=directory.name, run_id=run_id, outcome=outcome, reason=reason)
        )
    return ScoreWindow(name=name, scorer_version=scorer_version, runs=tuple(runs))


def window_alarm(
    window: ScoreWindow, baseline_outcomes: Sequence[int], **sprt_kwargs: Any
) -> alarm.RegressionAlarm:
    """The standing regression alarm over *window*.

    Observed failures can fire it. With any unknown run the verdict is never
    ``no-regression``, and with no outcome at all it is ``inconclusive``.

    Raises:
        novafabric.assure.alarm.AlarmError: as :func:`novafabric.assure.alarm.evaluate`.
    """
    if not window.outcomes:
        baseline = alarm._validate(baseline_outcomes, field="baseline_outcomes")
        return alarm.RegressionAlarm(
            metric=window.name,
            verdict=alarm.AlarmVerdict.inconclusive,
            fired=False,
            baseline_n=len(baseline),
            window_n=0,
            baseline_successes=sum(baseline),
            window_successes=0,
        )
    result = alarm.evaluate(
        baseline_outcomes, window.outcomes, metric=window.name, **sprt_kwargs
    )
    if window.unknown and result.verdict is alarm.AlarmVerdict.no_regression:
        return result.model_copy(update={"verdict": alarm.AlarmVerdict.inconclusive})
    return result
