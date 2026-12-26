"""Report-only evaluation gate that weighs the evidence behind a comparison (experimental).

It adds no engine of its own: the seal verdict is the one the exports act on, and the
comparison is :func:`~novafabric.eval.experiment_compare.compare_experiments`. What it
adds is the rule that a score counts only as far as the evidence under it does, so
"no regression found" is never reported as a pass when something could not be checked.

The report is advice. Nothing here writes, promotes or blocks.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_incomplete import manifest_marks_incomplete
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.compliance.export._seal_guard import seal_verdict
from novafabric.eval.experiment import Experiment, ExperimentError, load_experiment
from novafabric.eval.experiment_compare import (
    AmbiguousScoreError,
    compare_experiments,
    judged_scores,
)
from novafabric.eval.registry import read_card
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    effective_scores,
    read_scores,
)
from novafabric.evidence.completeness import recorded_capture_level

#: ``capture_mode`` values of a run that NovaFabric did not observe: it was built from what
#: another program reported.
_NOT_OBSERVED_MODES = ("otel-import", "manual")

#: How the capture level that an importer records starts.
_IMPORTED_LEVELS = ("ingested-", "imported-")

#: Seal reasons that say the capsule was altered. Every other failure to verify says only
#: that it could not be checked, which is UNKNOWN rather than FAIL.
_TAMPER_REASONS = frozenset(
    {
        "capsule_id_mismatch",
        "capture_tampered",
        "certificate_not_bound",
        "evidence_modified",
        "log_integrity_failed",
        "seal_is_a_link",
        "seal_not_a_directory",
        "seal_removed",
        "signature_invalid",
        "signing_intent_mismatch",
        "special_entry",
    }
)


#: One run of one experiment: the experiment's id and the run's place in it.
_Use = tuple[str, int]


class GateVerdict(str, Enum):
    PASS_CANDIDATE = "PASS_CANDIDATE"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class Finding(BaseModel):
    """One reason the verdict is not (or could not be) a pass."""

    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str
    effect: Literal["fail", "unknown"] = "unknown"
    evidence_ref: str | None = None


class EvidenceGateReport(BaseModel):
    """The decision report. ``enforced`` is always false."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["report-only"] = "report-only"
    enforced: Literal[False] = False
    verdict: GateVerdict
    metric: str
    direction: str
    thresholds: dict[str, float]
    baseline: str
    candidate: str
    findings: list[Finding] = Field(default_factory=list)
    #: Capsules checked, with the seal reason of each (``valid`` when it verified).
    capsules: dict[str, str] = Field(default_factory=dict)
    significance: dict[str, Any] | None = None
    #: Scores the results rest on that came from another tool, accepted or not.
    imported_scores: int = 0
    #: Capsules with a scored item that NovaFabric did not capture, accepted or not.
    imported_capsules: int = 0
    report_version: str = "0.1.0"
    generated_at: str | None = None
    #: ``content_hash`` of each finalized experiment record read, by ``baseline``/``candidate``.
    experiment_digests: dict[str, str] = Field(default_factory=dict)


def _check_side(
    experiment: Experiment,
    *,
    metric: str,
    accept_unsigned_scores: bool,
    accept_imported_scores: bool,
    accept_imported_capsules: bool,
    verified: Callable[[Path], bool] | None,
    capsules: dict[str, str],
    imported_capsules: set[Path],
    judged_for: dict[tuple[str, str], dict[_Use, tuple[str, str]]],
    findings: list[Finding],
) -> int:
    """Add a finding for every way *experiment*'s capsules fall short as evidence.

    *judged_for* collects, for each score, capsule and captured run, the items it counts for
    (item id and capsule). Returns how many imported scores the results rest on.
    """
    imported = 0

    def add(code: str, detail: str, ref: str, *, fail: bool = False) -> None:
        effect: Literal["fail", "unknown"] = "fail" if fail else "unknown"
        findings.append(Finding(code=code, detail=detail, effect=effect, evidence_ref=ref))

    if experiment.status != "finalized":
        add(
            "experiment_not_finalized",
            "the record has no checked content hash",
            experiment.experiment_id,
        )
    for index, run in enumerate(experiment.runs):
        ref = run.capsule_ref
        directory = Path(ref)
        if run.status.value != "ok" or not run.score_ids:
            add("item_not_scored", f"item {run.item_id!r} errored or was not evaluated", ref)
        if not directory.is_dir():
            add("capsule_missing", f"item {run.item_id!r}: no capsule directory", ref)
            continue
        # must_cover also turns a seal that signs no file digests into "unbound".
        seal = seal_verdict(directory, (SCORES_FILENAME,))
        capsules[ref] = seal.reason
        if seal.coverage == "invalid":
            tampered = seal.reason in _TAMPER_REASONS
            add(
                "capsule_tampered" if tampered else "seal_unverifiable",
                f"seal check: {seal.reason}",
                ref,
                fail=tampered,
            )
            continue
        if seal.coverage != "bound":
            add(
                "seal_missing" if seal.coverage == "absent" else "seal_incomplete",
                f"seal check: {seal.reason}",
                ref,
            )
        elif verified is not None and not verified(directory):
            add("capsule_not_verified", "it does not verify with the trust anchors given", ref)
        if manifest_marks_incomplete(directory):
            add("capture_incomplete", "the capture stopped before it finished", ref)
        if not run.score_ids:
            continue
        manifest = read_capsule_manifest(directory, operation="evidence gate")
        data = manifest.data if manifest is not None else {}
        origin = _import_origin(data)
        if origin is not None:
            imported_capsules.add(directory.resolve())
            if not accept_imported_capsules:
                add(
                    "capture_imported",
                    f"the capsule was imported, not captured by NovaFabric ({origin}); a seal "
                    "shows that the stored bytes did not change, not that the run happened",
                    ref,
                )
        run_id, status = data.get("run_id"), data.get("status")
        if not isinstance(run_id, str) or not run_id:
            add("run_not_identified", "the capsule names no run", ref)
            run_id = None
        # The one good value, not a list of bad ones: an unknown or missing status is no success.
        if status != "success":
            add("run_not_successful", f"the capsule records status {status!r}", ref)
        # Of this metric only, before anything is superseded: a record for another metric
        # neither corrects nor withdraws a score for this one.
        every = capsule_scores(directory)
        scores = [s for s in every if s.name == metric]
        judged = judged_scores(set(run.score_ids), scores, metric)
        if len(judged) > 1:
            add(
                "score_ambiguous",
                f"item {run.item_id!r} has {len(judged)} {metric!r} scores; which one is its "
                "result is not known",
                ref,
            )
        elif judged != judged_scores(set(run.score_ids), every, metric):
            # The comparison follows corrections over every metric, so it would count a
            # score that none of the checks here has seen, or leave out one that they have.
            add(
                "score_ambiguous",
                f"the {metric!r} result of item {run.item_id!r} depends on a correction of or by "
                "a score for another metric",
                ref,
            )
        if judged and any(
            s not in judged and s.value not in {j.value for j in judged}
            for s in effective_scores(scores)
        ):
            add(
                "score_unlisted",
                f"the capsule holds another {metric!r} score, with another value, that item "
                f"{run.item_id!r} does not list",
                ref,
            )
        if any(s.run_id is not None and s.run_id != run_id for s in judged):
            add("score_of_another_run", "the score names a run that is not the capsule's", ref)
        # The sealed log on its own first: a record in the store does not settle a circle there.
        sealed = read_scores(directory / SCORES_FILENAME, capsule_member=True)
        log = every if accept_unsigned_scores else sealed
        if _go_in_circles([s for s in log if s.name == metric]) or _go_in_circles(scores):
            add(
                "score_ambiguous",
                f"the capsule holds {metric!r} scores that supersede each other, so which of "
                "them counts is not known",
                ref,
            )
        chained = _in_chains(every, metric)
        # Whole records: one in the store can have the id of a sealed score. Every listed one,
        # whatever its metric: the store can name any metric for a score that no seal holds.
        listed = [s for s in every if s.score_id in run.score_ids]
        if not accept_unsigned_scores and any(s not in log for s in [*judged, *chained, *listed]):
            add(
                "score_unsigned",
                "the score rests on a record in the score store, which no seal covers",
                ref,
            )
        # Also one that takes another score away, and one that stands for a listed score the seal
        # lacks: it can name any metric. One that was itself corrected here counts for nothing.
        corrected = {s.supersedes for s in every if not s.imported}
        foreign = sum(
            s.imported
            and (
                s in judged
                or (s.supersedes is not None and s in chained)
                or (s in listed and s not in sealed and s.score_id not in corrected)
            )
            for s in every
        )
        imported += foreign
        if foreign and not accept_imported_scores:
            add(
                "score_imported",
                "the score rests on a record imported from another tool; nothing here shows "
                "that the evaluation ran",
                ref,
            )
        if judged:
            counted = [("score", score.score_id) for score in judged]
            counted.append(("capsule", str(directory.resolve())))
            if run_id is not None:
                counted.append(("run", run_id))
            for key in counted:
                uses = judged_for.setdefault(key, {})
                uses[experiment.experiment_id, index] = (run.item_id, ref)
        for digest in sorted({s.eval_card_digest for s in judged if s.source is ScoreSource.JUDGE}):
            problem = _judge_card_problem(digest)
            if problem is not None:
                add("judge_calibration_unknown", problem, ref)
    return imported


def _import_origin(manifest: dict[str, Any]) -> str | None:
    """What in *manifest* says that the run was imported, or None.

    A manifest that says neither is not called imported: native captures record no capture
    level, so only what an importer writes can be told apart.
    """
    mode = manifest.get("capture_mode")
    if isinstance(mode, str) and mode in _NOT_OBSERVED_MODES:
        return f"capture_mode {mode!r}"
    level = recorded_capture_level(manifest)
    if isinstance(level, str) and level.startswith(_IMPORTED_LEVELS):
        return f"capture_level {level!r}"
    return None


def _in_chains(scores: list[Score], metric: str) -> list[Score]:
    """The records of every chain of corrections and withdrawals that a *metric* score is in.

    Followed both ways and through other metrics. More than what decides the result, on
    purpose: which link matters is what a made-up record would try to hide.
    """
    links: dict[str, set[str]] = {}
    for score in scores:
        if score.supersedes is not None:
            links.setdefault(score.score_id, set()).add(score.supersedes)
            links.setdefault(score.supersedes, set()).add(score.score_id)
    pending = [s.score_id for s in scores if s.name == metric and s.score_id in links]
    reached = set(pending)
    while pending:
        new = links[pending.pop()] - reached
        reached |= new
        pending.extend(new)
    return [s for s in scores if s.score_id in reached]


def _go_in_circles(scores: list[Score]) -> bool:
    """Whether some of *scores* supersede each other, or themselves, without an end.

    :func:`~novafabric.eval.scores.effective_scores` keeps none of those, as if they had
    never been given. A chain of corrections or a withdrawal ends in a record that nothing
    supersedes; whatever is not reached from such an end is in a circle or leads into one.
    """
    replaces: dict[str, set[str]] = {}
    for score in scores:
        targets = replaces.setdefault(score.score_id, set())
        if score.supersedes is not None:
            targets.add(score.supersedes)
    pending = list(replaces.keys() - {target for ids in replaces.values() for target in ids})
    settled = set(pending)
    while pending:
        new = replaces.get(pending.pop(), set()) - settled
        settled |= new
        pending.extend(new)
    return not replaces.keys() <= settled


def _repeated(
    judged_for: dict[tuple[str, str], dict[_Use, tuple[str, str]]],
) -> list[Finding]:
    """One finding for each item whose score, capsule or captured run counts again.

    A capsule that is listed again, or a copy of it, scored again or not, is not another
    result.
    """
    found: dict[_Use, Finding] = {}
    for (kind, _), uses in judged_for.items():
        if len(uses) < 2:
            continue
        for use, (item, ref) in uses.items():
            found.setdefault(
                use,
                Finding(
                    code="score_repeated",
                    detail=f"the {kind} of item {item!r} counts {len(uses)} times",
                    evidence_ref=ref,
                ),
            )
    return list(found.values())


def _judge_card_problem(digest: str) -> str | None:
    """Why the judge behind a score has no known calibration, or None when it has one.

    A judge card cannot be made without a calibration, so finding the card is enough. How
    good the calibration is, and who signed the card, is for the reader to decide.
    """
    try:
        card = read_card(digest)
    except (OSError, sqlite3.Error, ValueError) as exc:
        return f"the registry entry of judge card {digest} cannot be used ({type(exc).__name__})"
    if card is None:
        return f"judge card {digest} is not in the registry, so its calibration is not known"
    if card.source is not ScoreSource.JUDGE:
        return f"card {digest} is not a judge card, so it holds no calibration"
    return None


def evaluate_evidence_gate(
    baseline: str,
    candidate: str,
    *,
    metric: str,
    direction: str,
    experiments_dir: Path | None = None,
    p0: float = 0.9,
    p1: float = 0.7,
    alpha: float = 0.05,
    beta: float = 0.05,
    accept_unsigned_scores: bool = False,
    accept_imported_scores: bool = False,
    accept_imported_capsules: bool = False,
    verified: Callable[[Path], bool] | None = None,
) -> EvidenceGateReport:
    """Report PASS_CANDIDATE, FAIL or UNKNOWN for *candidate*, with *baseline* as evidence.

    The candidate's outcomes are judged against *p0* and *p1*. Its pass rate is not compared
    with the baseline's.

    Never raises for bad or missing evidence: that is an UNKNOWN with a finding.
    Altered capsules give FAIL. Any other gap gives UNKNOWN whatever the scores say.
    *verified* says whether a capsule verifies with the caller's own trust anchors; without
    it, nothing says who sealed them.
    """
    findings: list[Finding] = []
    capsules: dict[str, str] = {}
    significance: dict[str, Any] | None = None
    imported = 0
    imported_capsules: set[Path] = set()
    digests: dict[str, str] = {}

    def add(code: str, detail: str) -> None:
        findings.append(Finding(code=code, detail=detail))

    try:
        sides: list[Experiment] = []
        for label, ref in (("baseline", baseline), ("candidate", candidate)):
            try:
                sides.append(load_experiment(ref, experiments_dir))
            except ExperimentError as exc:
                add(f"{label}_unavailable", str(exc))
                continue
            if (digest := sides[-1].content_hash) is not None:
                digests[label] = digest
        judged_for: dict[tuple[str, str], dict[_Use, tuple[str, str]]] = {}
        for experiment in sides:
            imported += _check_side(
                experiment,
                metric=metric,
                accept_unsigned_scores=accept_unsigned_scores,
                accept_imported_scores=accept_imported_scores,
                accept_imported_capsules=accept_imported_capsules,
                verified=verified,
                capsules=capsules,
                imported_capsules=imported_capsules,
                judged_for=judged_for,
                findings=findings,
            )
        findings.extend(_repeated(judged_for))
        if len(sides) == 2:
            base, cand = sides
            if base.experiment_id == cand.experiment_id:
                add("no_baseline", "baseline and candidate are the same experiment")
            if {r.item_id for r in base.runs} != {r.item_id for r in cand.runs}:
                add("items_differ", "the two experiments did not run the same items")
            comparison = compare_experiments(
                base, cand, metric=metric, p0=p0, p1=p1, alpha=alpha, beta=beta
            )
            significance = comparison.significance
            # The statistics see paired items only: a failure on an unpaired item is invisible.
            unpaired = [
                i.item_id for i in comparison.per_item if i.baseline is None or i.candidate is None
            ]
            if unpaired:
                add(
                    "item_unpaired",
                    f"{len(unpaired)} of {len(comparison.per_item)} item(s) lack a {metric!r} "
                    f"score on one side or both and were not judged, e.g. {unpaired[0]!r}",
                )
            config = comparison.score_config
            if config and config.comparable is False:
                add("score_config_differs", config.message)
            # Pins are optional, so none on either side is no gap. One on one side only means
            # the other side cannot be shown to use that definition.
            elif (
                config
                and config.comparable is None
                and (config.baseline_digest or config.candidate_digest)
            ):
                add("score_config_not_pinned", config.message)
            _judge(comparison.significance, direction=direction, p0=p0, findings=findings)
    except AmbiguousScoreError as exc:
        # Not compared: with no known result there is no regression to report either.
        if not any(f.code == "score_ambiguous" for f in findings):
            add("score_ambiguous", str(exc))
    except Exception as exc:  # noqa: BLE001 - report-only: any failure is "not known"
        add("evaluation_error", f"{type(exc).__name__}: {exc}")

    if any(f.effect == "fail" for f in findings):
        verdict = GateVerdict.FAIL
    elif findings or significance is None:
        verdict = GateVerdict.UNKNOWN
    else:
        verdict = GateVerdict.PASS_CANDIDATE
    return EvidenceGateReport(
        verdict=verdict,
        metric=metric,
        direction=direction,
        thresholds={"p0": p0, "p1": p1, "alpha": alpha, "beta": beta},
        baseline=baseline,
        candidate=candidate,
        findings=findings,
        capsules=capsules,
        significance=significance,
        imported_scores=imported,
        imported_capsules=len(imported_capsules),
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        experiment_digests=digests,
    )


def _judge(
    significance: dict[str, Any], *, direction: str, p0: float, findings: list[Finding]
) -> None:
    """Turn the gate's statistics into findings; no finding means the scores support a pass."""

    def add(code: str, detail: str, *, fail: bool = False) -> None:
        findings.append(Finding(code=code, detail=detail, effect="fail" if fail else "unknown"))

    side = significance["candidate"]
    # The SPRT reads True as "passed", and only booleans reach a verdict: a numeric metric
    # carries no outcomes, and a lower-is-better one would read more harm as better.
    if direction != "higher-better":
        add("direction_unsupported", "only higher-better boolean metrics are judged")
    elif side["n"] == 0:
        add("numeric_metric_unsupported", "only boolean metrics are judged")
    elif significance["sprt"]["verdict"] == "accept_h1":
        add("regression", "significant regression (SPRT accept_h1)", fail=True)
    elif significance["sprt"]["verdict"] != "accept_h0":
        add("inconclusive", f"{side['n']} paired item(s) are too few to decide")
    # accept_h0 only says the rate is nearer p0 than p1; a pass needs p0 itself.
    elif side["successes"] / side["n"] < p0:
        add("below_threshold", f"observed pass rate {side['successes']}/{side['n']} is below p0")
