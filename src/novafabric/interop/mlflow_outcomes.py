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

Each run with a receipt is labelled with how its trace is tied to it: ``derived`` (the trace
id is the one an export of the run has), ``recorded`` (the capsule's own call records name
the trace) or ``asserted`` (only the receipt says so). The first two show that ids agree,
not that the score is about that execution.

The caller names every run that should have a score. A run for which a pass or a
fail cannot be shown is *unknown*: it is counted, left out of the outcomes, and
stops a ``no-regression`` verdict. A trace that the receipts put under two
capsule runs cannot show a pass for either. Two listed runs that hold the same
recorded responses (a run and its replay, or two replays of one run) cannot
either: scoring one recording again is not another observation.

How the caller chose those runs is stated by the caller (:class:`WindowSelection`)
and is not checked. What can be seen is counted: runs that have a receipt but were
not listed. Not detected: runs chosen after their scores were seen, scores of
outputs that earlier scores selected, and stale context in a scored run.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_member
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._lines import parse_jsonl_text
from novafabric.assure import alarm
from novafabric.assure.canary import SUPPORTED_REPLAY_MODES
from novafabric.interop.mlflow_link import MlflowLinkError, _capsule_identity
from novafabric.interop.mlflow_scores import UNKNOWN, ScoreEntry, ScoreReceipt
from novafabric.otel.genai_emitter import run_span_ids

UnknownReason = Literal[
    "capsule_unusable",
    "replay_mode_unsupported",
    "no_receipt",
    "capsule_changed",
    "old_receipt",
    "trace_reused",
    "recording_reused",
    "no_score",
    "scorer_version_mismatch",
    "scorer_error",
    "not_boolean",
    # Given only by the drift trigger, whose policy states a source and an age.
    "old_score",
    "no_score_time",
    "future_score",
    "source_mismatch",
]
Binding = Literal["derived", "recorded", "asserted"]
#: Why a score cannot count, or ``None``.
ScoreRule = Callable[[ScoreEntry, ScoreReceipt], "UnknownReason | None"]


class RunOutcome(BaseModel):
    """One expected run: ``True`` passed, ``False`` failed, ``None`` unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capsule: str
    run_id: str | None
    outcome: bool | None
    reason: UnknownReason | None = None
    #: How the run's receipts are tied to it; ``None``: it has no receipt.
    binding: Binding | None = None


class WindowSelection(BaseModel):
    """How the runs of a window were chosen, as the caller states it. Not checked."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The rule in the caller's words, for example ``every 10th run of 2026-12-24``.
    rule: str = Field(min_length=1, max_length=500, pattern=r"\S")
    #: Every run the rule was applied to, listed and left out.
    candidates: int = Field(ge=1, strict=True)
    #: How many of them were left out, by reason.
    left_out: dict[str, Annotated[int, Field(ge=1, strict=True)]] = Field(default_factory=dict)


class ScoreWindow(BaseModel):
    """One score over the expected runs, in the order the caller gave them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    scorer_version: str
    runs: tuple[RunOutcome, ...]
    #: None means the caller did not say how the runs were chosen.
    selection: WindowSelection | None = None
    #: Runs that have a receipt with this score but are not in ``runs``.
    scored_not_listed: int = 0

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


def _shared_traces(receipts: Sequence[ScoreReceipt]) -> frozenset[str]:
    """Trace ids that the receipts put under more than one capsule run."""
    runs: dict[str, set[str]] = {}
    for receipt in receipts:
        runs.setdefault(receipt.mlflow_trace_id, set()).add(receipt.capsule_run_id)
    return frozenset(trace for trace, ids in runs.items() if len(ids) > 1)


def _outcome(
    receipts: Sequence[ScoreReceipt],
    digest: str,
    name: str,
    scorer_version: str,
    not_before: datetime | None,
    shared: frozenset[str],
    refuse: ScoreRule | None,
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
        if receipt.mlflow_trace_id in shared:
            gaps.append("trace_reused")  # no ``continue``: its failures still count
        scores = [s for s in receipt.scores if s.name == name and s.valid]
        if not scores:
            gaps.append("no_score")
        for score in scores:
            # A score the rule refuses is a gap, whatever its value says.
            if refuse and (refused := refuse(score, receipt)):
                gaps.append(refused)
            elif score.scorer_version != scorer_version:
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


def _recorded_traces(directory: Path) -> set[str]:
    """The MLflow trace ids the capsule's call records name; none when unreadable."""
    from novafabric.otel.genai_ingest import MLFLOW_EXTENSION_KEY  # noqa: PLC0415

    named: set[str] = set()
    for stream in ("model-calls.jsonl", "tool-calls.jsonl"):
        try:
            text = read_required_capsule_member(directory / stream, operation="score window")
        except (CapsuleRequiredFileError, OSError):
            continue  # nothing is read as a record of the trace
        for _, record in parse_jsonl_text(text or "")[0]:
            extensions = record.get("extensions")
            kept = extensions.get(MLFLOW_EXTENSION_KEY) if isinstance(extensions, dict) else None
            trace = kept.get("trace_id") if isinstance(kept, dict) else None
            if isinstance(trace, str):
                named.add(trace)
    return named


def _binding(directory: Path, run_id: str, receipts: Sequence[ScoreReceipt]) -> Binding | None:
    """The weakest way one of the run's traces is tied to it."""
    traces = {receipt.mlflow_trace_id for receipt in receipts}
    if not traces:
        return None
    traces.discard("tr-" + run_span_ids(run_id)[0])
    if not traces:
        return "derived"
    return "recorded" if traces <= _recorded_traces(directory) else "asserted"


def _ran_again(manifest: Mapping[str, Any]) -> bool:
    """False for the capsule of a replay whose mode a canary does not support."""
    mode = manifest.get("replay_mode")
    if mode is None:
        return manifest.get("replay_of_run_id") is None
    return isinstance(mode, str) and mode in SUPPORTED_REPLAY_MODES


def _recording(run_id: str, replay_of: Mapping[str, str]) -> str:
    """The run whose responses *run_id* holds, as far as the listed replays show."""
    seen = {run_id}
    while (source := replay_of.get(run_id)) is not None and source not in seen:
        seen.add(source)
        run_id = source
    return run_id


def _one_pass_per_recording(
    runs: Sequence[RunOutcome], ran: Sequence[str], replay_of: Mapping[str, str]
) -> list[RunOutcome]:
    """Withdraw the passes of a recording that more than one of the *ran* runs holds."""
    held = Counter(_recording(run_id, replay_of) for run_id in ran)
    return [
        run.model_copy(update={"outcome": None, "reason": "recording_reused"})
        if run.outcome and run.run_id and held[_recording(run.run_id, replay_of)] > 1
        else run
        for run in runs
    ]


def _population(window: ScoreWindow) -> dict[str, Any]:
    selection = window.selection
    return {
        "expected": window.expected,
        "unknown": window.unknown,
        "scored_not_listed": window.scored_not_listed,
        "selection": "unknown" if selection is None else selection.model_dump(mode="json"),
    }


def score_window(
    capsule_dirs: Sequence[str | Path],
    receipts: Sequence[ScoreReceipt],
    *,
    name: str,
    scorer_version: str,
    not_before: datetime | None = None,
    selection: WindowSelection | None = None,
) -> ScoreWindow:
    """One pass, fail or unknown per capsule for the boolean score *name*.

    ``capsule_dirs`` are all the runs that should have been scored, oldest first.
    ``scorer_version`` is the version that counts; other or undeclared versions
    are unknown. ``not_before`` makes receipts taken earlier unknown; it is when
    the receipt was taken, not when MLflow scored. Receipts of other capsules give
    no outcome; the runs among them that have this score are counted in
    ``scored_not_listed``. ``selection`` says how the runs were chosen.

    A run whose trace also has a receipt for another run, listed or not, can fail
    but not pass.

    A capsule of a replay that did not run the program again as it was is unknown.
    A mocked replay serves recorded responses, so listed runs that replay one
    another, or one and the same run, can fail but not pass.

    Raises:
        ValueError: no capsules, the same run twice, no scorer version, a
            ``selection`` whose numbers do not add up to the runs listed, or a
            time (``not_before`` or a receipt's) that is unusable or has no
            UTC offset.
    """
    return _window(
        capsule_dirs,
        receipts,
        name=name,
        scorer_version=scorer_version,
        not_before=not_before,
        selection=selection,
        refuse=None,
    )


def _window(
    capsule_dirs: Sequence[str | Path],
    receipts: Sequence[ScoreReceipt],
    *,
    name: str,
    scorer_version: str,
    not_before: datetime | None,
    selection: WindowSelection | None,
    refuse: ScoreRule | None,
) -> ScoreWindow:
    """:func:`score_window`, with a rule that can refuse single scores."""
    if not capsule_dirs:
        raise ValueError("no capsule given: there is no population to report on")
    if not scorer_version.strip() or scorer_version == UNKNOWN:
        raise ValueError("scorer_version must name the version that counts")
    if not_before is not None and not_before.tzinfo is None:
        raise ValueError("not_before needs a UTC offset")
    if selection is not None:
        left_out = sum(selection.left_out.values())
        if selection.candidates != len(capsule_dirs) + left_out:
            raise ValueError(
                f"selection does not add up: {selection.candidates} candidates, but "
                f"{len(capsule_dirs)} listed and {left_out} left out"
            )
    by_run: dict[str, list[ScoreReceipt]] = {}
    for receipt in receipts:
        by_run.setdefault(receipt.capsule_run_id, []).append(receipt)

    shared = _shared_traces(receipts)
    runs: list[RunOutcome] = []
    seen: set[str] = set()
    unreadable: set[str] = set()
    replay_of: dict[str, str] = {}
    ran: list[str] = []
    for raw in capsule_dirs:
        directory = Path(raw)
        try:
            run_id, digest, _, manifest = _capsule_identity(directory)
            usable = incomplete_capsule_kind(directory) is None
        except (MlflowLinkError, OSError):
            # A capture names the folder after the run, so its receipt is not "not listed".
            unreadable.add(directory.name)
            runs.append(
                RunOutcome(
                    capsule=directory.name, run_id=None, outcome=None, reason="capsule_unusable"
                )
            )
            continue
        if run_id in seen:
            raise ValueError(f"run {run_id} is listed twice")
        seen.add(run_id)
        if isinstance(source := manifest.get("replay_of_run_id"), str):
            replay_of[run_id] = source
        outcome: bool | None = None
        reason: UnknownReason | None
        if not usable:
            reason = "capsule_unusable"
        elif not _ran_again(manifest):
            reason = "replay_mode_unsupported"
        else:
            ran.append(run_id)
            outcome, reason = _outcome(
                by_run.get(run_id, []), digest, name, scorer_version, not_before, shared, refuse
            )
        runs.append(
            RunOutcome(
                capsule=directory.name,
                run_id=run_id,
                outcome=outcome,
                reason=reason,
                binding=_binding(directory, run_id, by_run.get(run_id, [])),
            )
        )
    scored = {r.capsule_run_id for r in receipts if any(s.name == name for s in r.scores)}
    return ScoreWindow(
        name=name,
        scorer_version=scorer_version,
        runs=tuple(_one_pass_per_recording(runs, ran, replay_of)),
        selection=selection,
        scored_not_listed=len(scored - seen - unreadable),
    )


def window_alarm(
    window: ScoreWindow, baseline_outcomes: Sequence[int], **sprt_kwargs: Any
) -> alarm.RegressionAlarm:
    """The standing regression alarm over *window*.

    Observed failures can fire it. With any unknown run the verdict is never
    ``no-regression``, and with no outcome at all it is ``inconclusive``. The
    alarm's ``population`` says how many runs were expected, unknown or scored but
    not listed, and how they were chosen (``unknown`` when not stated).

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
            population=_population(window),
        )
    result = alarm.evaluate(
        baseline_outcomes, window.outcomes, metric=window.name, **sprt_kwargs
    )
    update: dict[str, Any] = {"population": _population(window)}
    if window.unknown and result.verdict is alarm.AlarmVerdict.no_regression:
        update["verdict"] = alarm.AlarmVerdict.inconclusive
    return result.model_copy(update=update)
