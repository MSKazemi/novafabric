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

"""A/B experiment comparison feeding the existing significance gate (ADR-0120 D3/D4).

``compare_experiments`` aligns two finalized experiments **per item** (by
``item_id``) and delegates the verdict entirely to the shipped ADR-0080 gate:
boolean per-item scores become the ``1``/``0`` Bernoulli sequences that
:func:`~novafabric.eval.regression_diff.significance_diff` already consumes;
numeric metrics flow to its existing drift/mean-shift block. **No new statistics
are invented** — the embedded ``significance`` block is the unchanged
:class:`~novafabric.eval.regression_diff.SignificanceDiff`, and the exit-code
contract is inherited verbatim (``3`` on ``ACCEPT_H1``, else ``0``).

Hard errors, never silent skew (spec §Edge cases): comparing experiments whose
``dataset_ref`` differs raises :class:`DatasetMismatchError`; a metric that is
boolean on one side and numeric on the other raises
:class:`MetricTypeMismatchError`; an item the record says was scored whose score
records are not in its capsule's score log (capsule moved or deleted, log
unreadable) raises :class:`ScoreEvidenceMissingError`. Items present on one side
only, errored items, and items without a score for the metric are reported
``unmatched`` (one side ``null``) and excluded from the SPRT sequences — the SPRT
operates only on paired outcomes.

Score-config comparability (ADR-0117 D4/P4): every comparison carries a
``score_config`` block keyed by the recorded config digests — same digest ⇒
``comparable: true``, different ⇒ ``false``, unpinned side ⇒ ``null``. It is
reported, not gated: the ADR-0080 exit code is unchanged (the CLI's
``--require-comparable`` turns anything but ``true`` into a usage error).

Wire contract: ``schemas/experiment-comparison.schema.json``. For CI gating the
comparison also renders a ``regression_report``-shaped dict
(:meth:`ExperimentComparison.to_policy_regression_report`) that drops straight
into ``PolicyResource.regression_report`` for the existing Rego regression gate
(ADR-0003/0019) — no new gate engine. No command evaluates that gate.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from novafabric.eval.experiment import (
    DatasetRef,
    Experiment,
    ExperimentError,
    ItemRun,
    ItemRunStatus,
)
from novafabric.eval.regression_diff import (
    DEFAULT_ALPHA,
    DEFAULT_BETA,
    DEFAULT_P0,
    DEFAULT_P1,
    significance_diff,
)
from novafabric.eval.score_config_pin import (
    ScoreConfigComparability,
    score_config_comparability,
)
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    effective_scores,
    imported_human_note,
)

EXPERIMENT_COMPARISON_SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"


class DatasetMismatchError(ExperimentError):
    """The two experiments did not run the same pinned dataset (hard error)."""


class MetricTypeMismatchError(ExperimentError):
    """The metric is boolean on one side and numeric on the other (hard error)."""


class NoPairedObservationsError(ExperimentError):
    """No item carries the metric on both sides, so there is nothing to compare.

    An empty sequence leaves the SPRT at ``CONTINUE`` (exit 0), which a CI gate
    reads as "no regression" — for a typo'd metric name as much as for a
    candidate that failed every item.
    """


class DuplicateItemError(ExperimentError):
    """An experiment records one ``item_id`` more than once.

    Pairing is by item id, so a later run would silently replace an earlier one and
    failures followed by passes would read as passes.
    """


class ScoreEvidenceMissingError(ExperimentError):
    """An item the experiment records as scored has no readable score record.

    Its capsule was moved or deleted, or its score log replaced or made
    unreadable. Treating the item as unscored would drop it from the paired
    sequences and let the gate judge on the items that are left.
    """


class AmbiguousScoreError(ExperimentError):
    """An item has more than one effective score for the metric.

    Nothing says which of them is its result, and taking the first would let the order
    of the records decide. A corrected or withdrawn score is not effective (ADR-0119).
    """


class ComparisonOf(BaseModel):
    """The experiment pair a comparison is over."""

    model_config = ConfigDict(extra="forbid")

    baseline_experiment_id: str
    candidate_experiment_id: str


class ComparisonItem(BaseModel):
    """One ``item_id``'s aligned values (``None`` side ⇒ unmatched)."""

    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(min_length=1)
    baseline: float | None = None
    candidate: float | None = None
    changed: bool = False


class ExperimentComparison(BaseModel):
    """Result of ``nova experiment compare`` (spec §Comparison result).

    ``significance`` is the ADR-0080 :class:`SignificanceDiff` embedded
    **verbatim** (as its JSON dump) — this record neither redefines nor extends
    the statistics. ``score_config`` (ADR-0117 P4, optional) reports whether the
    two aggregates were computed under the same pinned ``ScoreConfig`` digest.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["0.1.0"] = EXPERIMENT_COMPARISON_SCHEMA_VERSION
    comparison_of: ComparisonOf
    dataset_ref: DatasetRef
    metric: str = Field(min_length=1)
    per_item: list[ComparisonItem]
    significance: dict[str, Any]
    #: 3 for a significant regression, or any item scored in the baseline but not
    #: in the candidate (see :meth:`lost_item_ids`).
    exit_code: Literal[0, 3]
    created_at: str
    score_config: ScoreConfigComparability | None = None
    #: What the judged scores do not say; not part of the record.
    _score_caveats: list[str] = PrivateAttr(default_factory=list)

    @property
    def score_caveats(self) -> list[str]:
        """What the compared values do not say (:func:`~novafabric.eval.scores.score_caveats`).

        Set by :func:`compare_experiments`; a record read back from a file has none.
        """
        return self._score_caveats

    def lost_item_ids(self) -> list[str]:
        """Items scored in the baseline that have no score in the candidate."""
        return [
            i.item_id for i in self.per_item if i.baseline is not None and i.candidate is None
        ]

    def is_regression(self) -> bool:
        """True for a significant regression, or when baseline-scored items were lost."""
        return self.exit_code != 0

    def to_policy_regression_report(self) -> dict[str, Any]:
        """A ``regression_report``-shaped gate input (ADR-0003/0019, D4).

        Drops into ``PolicyResource.regression_report`` so the **existing**
        default Rego regression gate (which reads
        ``regression_report.regression_detected``) denies a statistically
        significant experiment regression when the caller evaluates it (no command
        does, and no action is mapped to it) — no new gate engine.
        """
        sprt = self.significance.get("sprt", {})
        verdict = sprt.get("verdict", "")
        return {
            "regression_detected": self.is_regression(),
            "summary": (
                f"experiment comparison on metric {self.metric!r}: "
                f"SPRT verdict {verdict!r}, "
                f"{len(self.lost_item_ids())} baseline item(s) unscored in the candidate "
                f"({self.comparison_of.baseline_experiment_id} -> "
                f"{self.comparison_of.candidate_experiment_id})"
            ),
            "metric": self.metric,
            "verdict": verdict,
            "comparison_of": self.comparison_of.model_dump(),
            "significance": self.significance,
            "score_config": (
                None if self.score_config is None else self.score_config.model_dump()
            ),
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


#: The scores of the run a record names. It raises ``ValueError`` or ``OSError`` for a log
#: that cannot be read.
ScoresOf = Callable[[str], list[Score]]


def _recorded_scores(capsule_ref: str) -> list[Score]:
    """The scores of the capsule at *capsule_ref*, wherever the record says it is."""
    return capsule_scores(Path(capsule_ref))


def _no_check() -> None:
    return None


class _ScoreLog:
    """The scores of one run, indexed once however many items name the run.

    A log is append-only text somebody else can have written, so nothing about the
    order of its records is assumed.
    """

    def __init__(self, scores: list[Score]) -> None:
        self.present = {score.score_id for score in scores}
        self._corrections: dict[str, list[str]] = {}
        self._withdrawn: set[tuple[str, str]] = set()
        for score in scores:
            if score.supersedes is not None:
                self._corrections.setdefault(score.supersedes, []).append(score.score_id)
            if score.withdrawn:
                self._withdrawn.add((score.score_id, score.name))
        #: By id, with the place in the log.
        self._effective: dict[str, list[tuple[int, Score]]] = {}
        for place, score in enumerate(effective_scores(scores)):
            self._effective.setdefault(score.score_id, []).append((place, score))

    def with_corrections(
        self, score_ids: set[str], check: Callable[[], None] = _no_check
    ) -> set[str]:
        """*score_ids* plus every later correction of one of them, transitively.

        The run recorded the ids it produced; a reviewer's correction, appended
        afterwards, supersedes one of them and must take its place. *check* is called
        for each id that is followed, and may raise to stop.
        """
        wanted = set(score_ids)
        follow = list(wanted)
        while follow:
            check()
            for later in self._corrections.get(follow.pop(), ()):
                if later not in wanted:
                    wanted.add(later)
                    follow.append(later)
        return wanted

    def judged(self, wanted: set[str], metric: str) -> list[Score]:
        """The effective records of *wanted* for *metric*, in the order of the log."""
        found = [
            (place, score)
            for score_id in wanted
            for place, score in self._effective.get(score_id, ())
            if score.name == metric
        ]
        return [score for _place, score in sorted(found, key=lambda pair: pair[0])]

    def withdrawn(self, wanted: set[str], metric: str) -> bool:
        return any((score_id, metric) in self._withdrawn for score_id in wanted)


def _item_values(
    experiment: Experiment,
    metric: str,
    scores_of: ScoresOf,
    logs: dict[str, _ScoreLog],
    check: Callable[[], None],
    imported: set[tuple[str, str]],
) -> tuple[dict[str, float], ScoreValueType | None]:
    """Per-item value for *metric* from one experiment's capsule score logs.

    Only ``status: ok`` items with at least one referenced score named *metric*
    contribute (errored/scoreless items become ``unmatched``). Returns the value
    map and the metric's :class:`ScoreValueType` on this side (``None`` when no
    item carries the metric).
    """
    values: dict[str, float] = {}
    value_type: ScoreValueType | None = None
    seen: set[str] = set()
    for run in experiment.runs:
        if run.item_id in seen:
            raise DuplicateItemError(
                f"experiment {experiment.experiment_id} records item {run.item_id!r} more "
                "than once, so which run is its result is not known"
            )
        seen.add(run.item_id)
        check()
        value, vt = _run_value(
            run, metric, scores_of, logs=logs, check=check, imported=imported
        )
        if value is None or vt is None:
            continue
        if value_type is None:
            value_type = vt
        elif vt is not value_type:
            raise MetricTypeMismatchError(
                f"metric {metric!r} mixes {value_type.value} and {vt.value} scores "
                f"within experiment {experiment.experiment_id}"
            )
        values[run.item_id] = value
    return values, value_type


def judged_scores(score_ids: set[str], scores: list[Score], metric: str) -> list[Score]:
    """The effective records of *scores* that give the *metric* result of *score_ids*."""
    log = _ScoreLog(scores)
    return log.judged(log.with_corrections(score_ids), metric)


def _run_value(
    run: ItemRun,
    metric: str,
    scores_of: ScoresOf = _recorded_scores,
    *,
    logs: dict[str, _ScoreLog] | None = None,
    check: Callable[[], None] = _no_check,
    imported: set[tuple[str, str]] | None = None,
) -> tuple[float | None, ScoreValueType | None]:
    if run.status is not ItemRunStatus.OK or not run.score_ids:
        return None, None
    scores_path = Path(run.capsule_ref) / SCORES_FILENAME
    # A capsule's own score log: never through a link, never a FIFO.
    log = None if logs is None else logs.get(run.capsule_ref)
    if log is None:
        try:
            log = _ScoreLog(scores_of(run.capsule_ref))
        except (ValueError, OSError) as exc:
            raise ScoreEvidenceMissingError(
                f"item {run.item_id!r}: its score log {scores_path} cannot be read: {exc}"
            ) from exc
        if logs is not None:
            logs[run.capsule_ref] = log
    # read_scores answers [] for a capsule that is gone. The record says this
    # item was scored, so a missing record is lost evidence, not an unscored
    # item: dropping it from the pairs would let the gate pass on the rest.
    missing = [score_id for score_id in run.score_ids if score_id not in log.present]
    if missing:
        raise ScoreEvidenceMissingError(
            f"item {run.item_id!r}: the experiment records score(s) {', '.join(missing)}, "
            f"but {scores_path}, with the score store, does not hold them (the capsule was "
            "moved or deleted, its score log replaced, the score was refused because the "
            "seal did not verify, or NOVAFABRIC_HOME is not the one the run used); the "
            "comparison cannot be judged without them"
        )
    wanted = log.with_corrections(set(run.score_ids), check)
    judged = log.judged(wanted, metric)
    if len(judged) > 1:
        raise AmbiguousScoreError(
            f"item {run.item_id!r} has {len(judged)} {metric!r} scores in {scores_path}, "
            "so which one is its result is not known"
        )
    if imported is not None:
        imported.update(
            (run.capsule_ref, s.score_id)
            for s in judged
            if s.imported and s.source is ScoreSource.HUMAN
        )
    for score in judged:
        if score.value_type is ScoreValueType.BOOLEAN:
            return (1.0 if score.value else 0.0), ScoreValueType.BOOLEAN
        if score.value_type is ScoreValueType.NUMERIC:
            return float(score.value), ScoreValueType.NUMERIC
        raise MetricTypeMismatchError(
            f"metric {metric!r} is categorical in {scores_path}; "
            "only boolean/numeric metrics are comparable"
        )
    # Dropping a withdrawn item from the pairs would let the gate pass on the rest.
    if log.withdrawn(wanted, metric):
        raise ScoreEvidenceMissingError(
            f"item {run.item_id!r}: its {metric!r} score in {scores_path} was withdrawn"
        )
    return None, None


def compare_experiments(
    baseline: Experiment,
    candidate: Experiment,
    *,
    metric: str,
    p0: float = DEFAULT_P0,
    p1: float = DEFAULT_P1,
    alpha: float = DEFAULT_ALPHA,
    beta: float = DEFAULT_BETA,
    confidence: float = 0.95,
    scores_of: ScoresOf = _recorded_scores,
    check: Callable[[], None] = _no_check,
) -> ExperimentComparison:
    """Diff two experiments per item and in aggregate (ADR-0120 D3).

    Raises :class:`DatasetMismatchError` when the pinned ``dataset_ref`` differs
    on any field, :class:`MetricTypeMismatchError` on a boolean/numeric
    disagreement, :class:`DuplicateItemError` when an experiment repeats an item
    id, :class:`ScoreEvidenceMissingError` when a recorded score cannot be found,
    :class:`AmbiguousScoreError` when an item has several scores for the metric,
    and :class:`NoPairedObservationsError` when no item carries the metric on both
    sides. *scores_of* reads the scores of a run a record names, once for each; a server
    gives one that opens nothing outside its own directories. *check* is called while the
    items are judged, and may raise to stop. The verdict is produced verbatim by
    ADR-0080's ``significance_diff``; ``exit_code`` follows its contract.
    """
    if baseline.dataset_ref != candidate.dataset_ref:
        raise DatasetMismatchError(
            "experiments did not run the same pinned dataset: "
            f"baseline {baseline.dataset_ref.model_dump()} vs "
            f"candidate {candidate.dataset_ref.model_dump()}"
        )

    logs: dict[str, _ScoreLog] = {}
    #: By run and score: the same assessment imported into two runs has one id.
    imported: set[tuple[str, str]] = set()
    base_values, base_type = _item_values(baseline, metric, scores_of, logs, check, imported)
    cand_values, cand_type = _item_values(candidate, metric, scores_of, logs, check, imported)
    if base_type is not None and cand_type is not None and base_type is not cand_type:
        raise MetricTypeMismatchError(
            f"metric {metric!r} is {base_type.value} in the baseline but "
            f"{cand_type.value} in the candidate"
        )
    value_type = base_type or cand_type

    # Stable alignment order: baseline run order, then candidate-only items.
    ordered_ids = [run.item_id for run in baseline.runs]
    seen = set(ordered_ids)
    for run in candidate.runs:
        if run.item_id not in seen:
            seen.add(run.item_id)
            ordered_ids.append(run.item_id)

    per_item: list[ComparisonItem] = []
    paired_base: list[float] = []
    paired_cand: list[float] = []
    for item_id in ordered_ids:
        b = base_values.get(item_id)
        c = cand_values.get(item_id)
        if b is not None and c is not None:
            paired_base.append(b)
            paired_cand.append(c)
            per_item.append(
                ComparisonItem(item_id=item_id, baseline=b, candidate=c, changed=b != c)
            )
        else:
            per_item.append(ComparisonItem(item_id=item_id, baseline=b, candidate=c))

    if not paired_base:
        raise NoPairedObservationsError(
            f"metric {metric!r}: no item has a value for it in both experiments "
            f"(baseline: {len(base_values)} item(s), candidate: {len(cand_values)}) — "
            "check the metric name; with nothing paired there is no evidence either way"
        )

    if value_type is ScoreValueType.NUMERIC:
        diff = significance_diff(
            [],
            [],
            metric=metric,
            p0=p0,
            p1=p1,
            alpha=alpha,
            beta=beta,
            confidence=confidence,
            numeric_baseline=paired_base,
            numeric_candidate=paired_cand,
        )
    else:
        diff = significance_diff(
            [int(v) for v in paired_base],
            [int(v) for v in paired_cand],
            metric=metric,
            p0=p0,
            p1=p1,
            alpha=alpha,
            beta=beta,
            confidence=confidence,
        )

    # The SPRT sees paired items only, so a candidate that crashed on most items
    # and passed the rest would otherwise read as "no regression".
    lost = any(i.baseline is not None and i.candidate is None for i in per_item)
    exit_code: Literal[0, 3] = 3 if lost or diff.exit_code() == 3 else 0
    comparison = ExperimentComparison(
        comparison_of=ComparisonOf(
            baseline_experiment_id=baseline.experiment_id,
            candidate_experiment_id=candidate.experiment_id,
        ),
        dataset_ref=baseline.dataset_ref,
        metric=metric,
        per_item=per_item,
        significance=diff.model_dump(mode="json"),
        exit_code=exit_code,
        created_at=_now_iso(),
        score_config=score_config_comparability(baseline, candidate, metric=metric),
    )
    if imported:
        comparison._score_caveats = [imported_human_note(len(imported))]
    return comparison
