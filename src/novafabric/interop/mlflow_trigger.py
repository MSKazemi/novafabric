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

"""Say from saved score receipts whether the offline assurance checks should run (experimental).

:func:`evaluate_trigger` reads receipts made by
:func:`novafabric.interop.mlflow_scores.score_receipt`, the listed capsules, a baseline pin
and a written :class:`TriggerPolicy`, and returns a :class:`TriggerReport`. It runs once,
when called. It opens no connection, starts no process, calls no judge and writes to no
capsule, and ``mlflow`` is not imported.

The state is ``triggered`` (the regression alarm fired), ``quiet`` (no regression shown in
the listed runs, every one of them evaluated) or ``insufficient_evidence`` (anything else).
None means passed or healthy. ``triggered`` prints the checks the user may run and runs
none of them.

The receipts are unsigned and everything MLflow said, values and times included, is a claim
of whoever can write to the server. A forged receipt can start a check or hide one.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from novafabric.assure.alarm import AlarmVerdict, RegressionAlarm
from novafabric.assure.baseline import BaselineError, BaselinePin, verify_pin
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.interop.mlflow_outcomes import (
    Binding,
    RunOutcome,
    ScoreWindow,
    UnknownReason,
    WindowSelection,
    _latest_per_trace,
    _taken_at,
    _window,
    window_alarm,
)
from novafabric.interop.mlflow_scores import UNKNOWN, ScoreEntry, ScoreReceipt

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
MAX_RUNS = 10_000
MAX_RECEIPTS = 10_000
MAX_SCORES = 100_000
MAX_RECEIPT_BYTES = 64 * 1024 * 1024
_MAX_BASELINE = 100_000
_DIGEST = r"^sha256:[0-9a-f]{64}$"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

State = Literal["triggered", "insufficient_evidence", "quiet"]
Reason = Literal[
    "unknown_runs",
    "too_few_evaluated",
    "selection_not_stated",
    "scored_runs_not_listed",
    "alarm_inconclusive",
    "no_new_evidence",
    "previous_policy_differs",
]
Checked = Literal[
    "baseline_pin",
    "capsule_digest_against_receipt",
    "trace_reuse_between_runs",
    "score_age",
    "score_source_and_declared_version",
    "alarm_over_evaluated_runs",
]
NotChecked = Literal[
    "mlflow_not_read",
    "receipt_authenticity",
    "score_correctness",
    "scorer_version_is_declared",
    "trace_is_this_execution",
    "selection_rule",
    "runs_without_a_capsule",
    "offline_checks_not_run",
    "model_drift",
    "older_failures_the_alarm_did_not_weigh",
    "false_alarms_over_repeated_windows",
    "score_age",
    "no_receipt_to_check",
    "no_score_to_check",
    "no_run_evaluated",
]
#: What no evaluation here looks at, whatever the input holds.
_NEVER_CHECKED: tuple[NotChecked, ...] = (
    "mlflow_not_read",
    "receipt_authenticity",
    "score_correctness",
    "scorer_version_is_declared",
    "trace_is_this_execution",
    "selection_rule",
    "runs_without_a_capsule",
    "offline_checks_not_run",
    "model_drift",
    "older_failures_the_alarm_did_not_weigh",
    "false_alarms_over_repeated_windows",
)


class TriggerError(ValueError):
    """No report was made, or it could not be written."""


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TriggerPolicy(_Closed):
    """What the user decided before looking. Every field is digested into the report."""

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    score_name: str = Field(min_length=1, max_length=128)
    scorer_version: str = Field(min_length=1, max_length=128)
    #: ``CODE``, ``LLM_JUDGE`` or ``HUMAN``, as the receipts say it.
    source_type: str = Field(min_length=1, max_length=128)
    scorer: str = Field(min_length=1, max_length=256)
    #: Counted from the time the score was created to ``as_of``.
    max_score_age_seconds: int = Field(ge=1, strict=True)
    #: Given by the caller, never read from the clock: the same input gives the same answer.
    as_of: AwareDatetime
    baseline_id: str = Field(min_length=1, max_length=256)
    #: ``1`` passed, ``0`` failed.
    baseline_outcomes: tuple[Literal[0, 1], ...] = Field(min_length=1, max_length=_MAX_BASELINE)
    min_evaluated: int = Field(ge=1, strict=True)
    p0: float | None = None
    p1: float | None = None

    @field_validator("scorer_version", "source_type", "scorer")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value.strip() or value == UNKNOWN:
            raise ValueError("an unknown source or version cannot be required")
        return value


class Coverage(_Closed):
    expected: int
    evaluated: int
    passed: int
    failed: int
    unknown: int
    unknown_by_reason: dict[UnknownReason, int]
    #: Runs with a receipt for this score that were not listed.
    scored_not_listed: int
    #: As the caller states it, not checked; ``unknown`` when not stated.
    selection: WindowSelection | Literal["unknown"]
    #: Among evaluated runs only; ``None`` when there is none.
    pass_rate_among_evaluated_runs: float | None
    #: Runs that left no capsule cannot be counted from here.
    runs_without_a_capsule: None = None


class Freshness(_Closed):
    as_of: str
    max_score_age_seconds: int
    oldest_score_time: str | None
    newest_score_time: str | None
    oldest_receipt_time: str | None
    newest_receipt_time: str | None
    #: The newest score time seen, here or in the previous report.
    watermark: str | None


class ReceiptRef(_Closed):
    digest: str = Field(pattern=_DIGEST)
    mlflow_trace_id: str
    capsule_run_id: str
    capsule_digest: str
    #: The scores of this name in the receipt, and what each said when it was read.
    assessment_ids: tuple[str, ...]
    fingerprints: tuple[str | None, ...]


class ReportRun(_Closed):
    run_id: str | None
    capsule: str
    outcome: bool | None
    reason: UnknownReason | None
    binding: Binding | None


class PlanEntry(_Closed):
    check: Literal[
        "drift_statistics", "silent_failure", "baseline_pin", "canary", "model_change"
    ]
    command: str | None
    status: Literal["planned", "not_checked", "not_supported"]
    note: str | None = None


_PLAN = (
    PlanEntry(
        check="drift_statistics",
        command="nova drift collect, then nova drift detect",
        status="planned",
    ),
    PlanEntry(check="silent_failure", command="nova drift silent-failure", status="planned"),
    PlanEntry(check="baseline_pin", command="nova assure-baseline verify", status="planned"),
    PlanEntry(
        check="canary",
        command="nova assure-canary record",
        status="planned",
        note="A mocked replay detects program changes only. It counts as checked only with "
        "replay_mode mocked and same_stack true.",
    ),
    PlanEntry(
        check="model_change",
        command=None,
        status="not_supported",
        note="A changed model needs a new recorded run.",
    ),
)


class TriggerReport(_Closed):
    """One evaluation. Unsigned; ids, digests, names and counts only."""

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    #: The same policy (without ``as_of``) over the same evidence gives the same id.
    trigger_id: str = Field(pattern=_DIGEST)
    #: Of the policy without ``as_of``.
    policy_digest: str = Field(pattern=_DIGEST)
    state: State
    reasons: tuple[Reason, ...]
    authenticity: Literal["unauthenticated"] = "unauthenticated"
    scorer_version_basis: Literal["declared"] = "declared"
    coverage: Coverage
    freshness: Freshness
    receipts: tuple[ReceiptRef, ...]
    runs: tuple[ReportRun, ...]
    #: The alarm's verdict and parameters; see :mod:`novafabric.assure.alarm`.
    alarm: RegressionAlarm
    #: What the user may run after ``triggered``. Nothing here was run.
    plan: tuple[PlanEntry, ...]
    checked: tuple[Checked, ...]
    not_checked: tuple[NotChecked, ...]


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(text.encode("ascii")).hexdigest()


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _iso(milliseconds: int) -> str:
    return (_EPOCH + timedelta(milliseconds=milliseconds)).isoformat()


def _check_bounds(capsule_dirs: Sequence[str | Path], receipts: Sequence[ScoreReceipt]) -> None:
    if len(capsule_dirs) > MAX_RUNS:
        raise TriggerError(f"too many runs: at most {MAX_RUNS}")
    if len(receipts) > MAX_RECEIPTS:
        raise TriggerError(f"too many receipts: at most {MAX_RECEIPTS}")
    if sum(len(receipt.scores) for receipt in receipts) > MAX_SCORES:
        raise TriggerError(f"too many scores: at most {MAX_SCORES}")


def _verify_baseline(
    policy: TriggerPolicy, pin: BaselinePin, capsules: Mapping[str, str | Path]
) -> None:
    if pin.baseline_id != policy.baseline_id:
        raise TriggerError("the baseline pin is not the one the policy names")
    try:
        results = verify_pin(pin, {run: Path(path) for run, path in capsules.items()})
    except BaselineError as exc:
        raise TriggerError(f"the baseline pin does not verify: {exc}") from exc
    verified = {result.run_id for result in results if result.matches}
    if verified != {run.run_id for run in pin.runs}:
        raise TriggerError(
            "the baseline pin does not verify: every pinned run needs its unchanged capsule"
        )


def _references(
    receipts: Sequence[ScoreReceipt], run_ids: set[str], score_name: str
) -> tuple[list[ReceiptRef], list[ScoreEntry], list[ScoreReceipt]]:
    """The newest receipt of each trace of a listed run, and the scores they hold."""
    by_run: dict[str, list[ScoreReceipt]] = {}
    for receipt in receipts:
        if receipt.capsule_run_id in run_ids:
            by_run.setdefault(receipt.capsule_run_id, []).append(receipt)
    listed = [r for run in sorted(by_run) for r in _latest_per_trace(by_run[run])]
    refs: list[ReceiptRef] = []
    scores: list[ScoreEntry] = []
    size = 0
    for receipt in listed:
        document = receipt.model_dump(mode="json")
        size += len(json.dumps(document))
        if size > MAX_RECEIPT_BYTES:
            raise TriggerError(f"receipts too large: at most {MAX_RECEIPT_BYTES} bytes")
        named = sorted(
            (s for s in receipt.scores if s.name == score_name and s.valid),
            key=lambda s: s.assessment_id,
        )
        scores += named
        refs.append(
            ReceiptRef(
                digest=_digest(document),
                mlflow_trace_id=receipt.mlflow_trace_id,
                capsule_run_id=receipt.capsule_run_id,
                capsule_digest=receipt.capsule_digest,
                assessment_ids=tuple(s.assessment_id for s in named),
                fingerprints=tuple(s.fingerprint for s in named),
            )
        )
    refs.sort(key=lambda r: (r.capsule_run_id, r.mlflow_trace_id, r.assessment_ids, r.digest))
    return refs, scores, listed


def _evidence(refs: Sequence[ReceiptRef]) -> set[tuple[str, str, str, str, str]]:
    return {
        (ref.capsule_run_id, ref.capsule_digest, ref.mlflow_trace_id, assessment, print_ or "")
        for ref in refs
        for assessment, print_ in zip(ref.assessment_ids, ref.fingerprints, strict=False)
    }


def _outcomes(runs: Sequence[RunOutcome | ReportRun]) -> set[tuple[str | None, bool]]:
    """The runs that have an outcome: what an evaluation did with its evidence."""
    return {(run.run_id, run.outcome) for run in runs if run.outcome is not None}


def _coverage(window: ScoreWindow) -> Coverage:
    outcomes = window.outcomes
    selection = window.selection
    if selection is not None:
        left_out: Counter[str] = Counter()  # two reasons can redact to one text
        for why, count in selection.left_out.items():
            left_out[redact_secrets_in_text(why)] += count
        selection = WindowSelection(
            rule=redact_secrets_in_text(selection.rule)[:500],
            candidates=selection.candidates,
            left_out=dict(left_out),
        )
    return Coverage(
        expected=window.expected,
        evaluated=len(outcomes),
        passed=sum(outcomes),
        failed=len(outcomes) - sum(outcomes),
        unknown=window.unknown,
        unknown_by_reason=dict(
            sorted(Counter(run.reason for run in window.runs if run.reason).items())
        ),
        scored_not_listed=window.scored_not_listed,
        selection="unknown" if selection is None else selection,
        pass_rate_among_evaluated_runs=sum(outcomes) / len(outcomes) if outcomes else None,
    )


def evaluate_trigger(
    capsule_dirs: Sequence[str | Path],
    receipts: Sequence[ScoreReceipt],
    policy: TriggerPolicy,
    *,
    baseline_pin: BaselinePin,
    baseline_capsules: Mapping[str, str | Path],
    selection: WindowSelection | None = None,
    previous: TriggerReport | None = None,
) -> TriggerReport:
    """One report over the listed runs; see the module docstring.

    ``capsule_dirs``, ``receipts`` and ``selection`` are as for
    :func:`novafabric.interop.mlflow_outcomes.score_window`. ``baseline_capsules`` maps
    each run id of ``baseline_pin`` to its capsule. A score counts only from the policy's
    ``source_type`` and ``scorer``, with a creation time no older than
    ``max_score_age_seconds`` at ``as_of``, and not later than ``as_of`` or its receipt.

    With ``previous``, the report of an earlier call with the same policy, evidence that
    report already evaluated is ``insufficient_evidence`` (``no_new_evidence``). A score it
    did not hold, or one that says something else now, is new whatever its time, and so
    is a run that has an outcome now and did not have it there.

    Raises:
        TriggerError: no runs, the same run twice, numbers that do not add up, input over a
            bound, unusable alarm parameters, or a baseline pin that does not verify.
    """
    _check_bounds(capsule_dirs, receipts)
    _verify_baseline(policy, baseline_pin, baseline_capsules)
    as_of = _ms(policy.as_of)

    def refuse(score: ScoreEntry, receipt: ScoreReceipt) -> UnknownReason | None:
        if score.source_type != policy.source_type or score.scorer != policy.scorer:
            return "source_mismatch"
        made = score.create_time_ms
        if made is None:
            return "no_score_time"
        if made > as_of or made > _ms(_taken_at(receipt)):
            return "future_score"
        if as_of - made > policy.max_score_age_seconds * 1000:
            return "old_score"
        return None

    given = {k: v for k, v in (("p0", policy.p0), ("p1", policy.p1)) if v is not None}
    try:
        window = _window(
            capsule_dirs,
            receipts,
            name=policy.score_name,
            scorer_version=policy.scorer_version,
            not_before=None,
            selection=selection,
            refuse=refuse,
        )
        result = window_alarm(window, policy.baseline_outcomes, **given)
        run_ids = {run.run_id for run in window.runs if run.run_id}
        refs, scores, listed = _references(receipts, run_ids, policy.score_name)
        made = [s.create_time_ms for s in scores if s.create_time_ms is not None]
        newest = _iso(max(made)) if made else None
        seen = [newest, previous.freshness.watermark if previous else None]
        watermark = max((t for t in seen if t), key=datetime.fromisoformat, default=None)
    except TriggerError:
        raise
    except (TypeError, ValueError) as exc:  # the window and the alarm name what is unusable
        raise TriggerError(str(exc)) from exc

    taken = sorted(_taken_at(receipt).astimezone(timezone.utc) for receipt in listed)

    stable = policy.model_dump(mode="json", exclude={"as_of"})
    policy_digest = _digest(stable)
    evidence = _evidence(refs)
    coverage = _coverage(window)

    reasons: list[Reason] = []
    if coverage.unknown:
        reasons.append("unknown_runs")
    if coverage.evaluated < policy.min_evaluated:
        reasons.append("too_few_evaluated")
    if selection is None:
        reasons.append("selection_not_stated")
    if coverage.scored_not_listed:
        reasons.append("scored_runs_not_listed")
    if not reasons and result.verdict is not AlarmVerdict.no_regression:
        reasons.append("alarm_inconclusive")
    state: State = "insufficient_evidence" if reasons else "quiet"
    if result.fired:
        state, reasons = "triggered", []
    if previous is not None:
        if previous.policy_digest != policy_digest:
            reasons.append("previous_policy_differs")
        elif not evidence - _evidence(previous.receipts) and not (
            # Fingerprints leave out score times and whether a score counted.
            _outcomes(window.runs) - _outcomes(previous.runs)
        ):
            state, reasons = "insufficient_evidence", ["no_new_evidence"]

    checked: list[Checked] = ["baseline_pin"]
    not_checked: list[NotChecked] = list(_NEVER_CHECKED)
    if refs:
        checked += ["capsule_digest_against_receipt", "trace_reuse_between_runs"]
    else:
        not_checked.append("no_receipt_to_check")
    if scores:
        checked.append("score_source_and_declared_version")
    else:
        not_checked.append("no_score_to_check")
    # The age of a score from another source is never looked at.
    if any(
        s.source_type == policy.source_type and s.scorer == policy.scorer for s in scores
    ):
        checked.append("score_age")
    else:
        not_checked.append("score_age")
    if coverage.evaluated:
        checked.append("alarm_over_evaluated_runs")
    else:
        not_checked.append("no_run_evaluated")

    return TriggerReport(
        trigger_id=_digest({"policy": stable, "evidence": sorted(evidence)}),
        policy_digest=policy_digest,
        state=state,
        reasons=tuple(reasons),
        coverage=coverage,
        freshness=Freshness(
            as_of=policy.as_of.astimezone(timezone.utc).isoformat(),
            max_score_age_seconds=policy.max_score_age_seconds,
            oldest_score_time=_iso(min(made)) if made else None,
            newest_score_time=newest,
            oldest_receipt_time=taken[0].isoformat() if taken else None,
            newest_receipt_time=taken[-1].isoformat() if taken else None,
            watermark=watermark,
        ),
        receipts=tuple(refs),
        runs=tuple(
            sorted(
                (
                    ReportRun(
                        run_id=run.run_id,
                        capsule=redact_secrets_in_text(run.capsule),
                        outcome=run.outcome,
                        reason=run.reason,
                        binding=run.binding,
                    )
                    for run in window.runs
                ),
                key=lambda r: (r.run_id or "", r.capsule),
            )
        ),
        alarm=result,
        plan=_PLAN if state == "triggered" else (),
        checked=tuple(checked),
        not_checked=tuple(not_checked),
    )


def write_trigger_report(report: TriggerReport, path: str | Path) -> Path:
    """Write *report* as JSON to a new file that only its owner can read.

    Raises:
        TriggerError: the file is there, cannot be made, or would be inside a capsule.
    """
    target = Path(path)
    try:
        folder = target.parent.resolve()
        if any((above / "capsule.yaml").exists() for above in (folder, *folder.parents)):
            raise TriggerError("a report is not written inside a capsule")
        text = json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
        # O_EXCL: never over a file, never through a link planted at the name.
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
    except OSError as exc:
        raise TriggerError(f"cannot write the report: {type(exc).__name__}") from exc
    return target


__all__ = [
    "Coverage",
    "Freshness",
    "PlanEntry",
    "ReceiptRef",
    "ReportRun",
    "TriggerError",
    "TriggerPolicy",
    "TriggerReport",
    "evaluate_trigger",
    "write_trigger_report",
]
