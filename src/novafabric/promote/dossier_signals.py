"""Release signals a promotion dossier joins to one candidate capsule (experimental).

Each function reads records that already exist and says how far they reach: the signed
statement about a registry model version, the report-only evaluation gate, and the human
scores of the capsule. Nothing here writes, contacts a registry or decides anything.
A signal that is absent, unreadable or about another capsule is never a good result.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric.eval.evidence_gate import (
    EvidenceGateReport,
    GateVerdict,
    evaluate_evidence_gate,
)
from novafabric.eval.experiment import (
    Experiment,
    ExperimentError,
    ItemRunStatus,
    load_experiment,
)
from novafabric.eval.experiment_compare import _run_value
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import (
    ScoreSource,
    ScoreValueType,
    effective_scores,
    imported_human_note,
)
from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry_attest import verify_model_version_attestation
from novafabric.promote.dossier_records import SignalCounts


@dataclass(frozen=True)
class ModelVersionQuery:
    """The model version asked about, and the signed statement that should name it."""

    name: str
    version: str
    #: From ``attest_model_version``. ``None``: there is no statement.
    envelope: Mapping[str, Any] | None = None
    #: The signer's public key, which the caller already trusts.
    public_pem: bytes | None = None
    #: The registry the statement must have been read from, written as statements record
    #: it: no user or password, no trailing slash. ``None``: not checked, which is a gap.
    registry_source: str | None = None
    #: Its workspace, ``None`` for the default one. Compared when either field is given.
    registry_workspace: str | None = None


@dataclass(frozen=True)
class EvaluationQuery:
    """The two experiments to compare, as ``nova eval evidence-gate`` takes them."""

    baseline: str
    candidate: str
    metric: str
    direction: str
    experiments_dir: Path | None = None
    accept_unsigned_scores: bool = False
    accept_imported_scores: bool = False


@dataclass(frozen=True)
class ModelVersionEvidence:
    #: ``signed_claim`` (a trusted signer paired this version with the capsule; nothing
    #: identifies the weights or shows that the model ran), ``failed`` or ``not_checked``.
    status: str
    name: str | None = None
    version: str | None = None
    #: When the registry was read. It can have changed since.
    observed_at: str | None = None
    message: str = ""
    #: The registry and workspace the signed statement was read from.
    registry: str | None = None
    workspace: str | None = None


@dataclass(frozen=True)
class EvaluationEvidence:
    #: The gate's ``PASS_CANDIDATE``, ``FAIL`` or ``UNKNOWN``, or ``not_checked``.
    status: str
    metric: str | None = None
    #: Items of the candidate experiment. The candidate capsule is one of them.
    items: int = 0
    #: Codes of the gate's findings: ``nova eval evidence-gate`` shows the detail.
    findings: tuple[str, ...] = ()
    message: str = ""
    #: Items of the candidate experiment by outcome. ``missing`` includes items that only
    #: the baseline ran, so the sum can exceed ``items``.
    counts: SignalCounts | None = None


@dataclass(frozen=True)
class HumanReviewEvidence:
    #: ``recorded``, ``imported``, ``none`` or ``unreadable``. ``recorded`` does not mean
    #: favourable. ``imported``: only another tool says that a person gave these scores.
    status: str
    #: Metric, value, reviewer as recorded, and ``imported``. A text value is left out (``None``).
    scores: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    message: str = ""


def model_version_signal(
    candidate: Path, query: ModelVersionQuery | None, gaps: list[str]
) -> ModelVersionEvidence:
    if query is None:
        return ModelVersionEvidence("not_checked", message="no model version was given")

    def outcome(status: str, message: str) -> ModelVersionEvidence:
        gaps.append(f"model version: {message}")
        return ModelVersionEvidence(status, query.name, query.version, message=message)

    if query.envelope is None or query.public_pem is None:
        return outcome("not_checked", "no signed statement with a trusted public key was given")
    try:
        predicate = verify_model_version_attestation(
            dict(query.envelope), candidate, query.public_pem
        )
        named = (predicate["model"]["name"], predicate["model"]["version"])
        observed_at = predicate.get("observedAt")
        destination = predicate["registry"]["destination"]
        workspace = predicate["registry"].get("workspace")
    except MlflowLinkError as exc:
        return outcome("failed", str(exc))
    except Exception as exc:  # noqa: BLE001 - unverifiable is a gap, never a pass
        return outcome("failed", f"the statement could not be checked ({type(exc).__name__})")
    if named != (query.name, query.version):
        return outcome("failed", "the signed statement names another model version")
    expected, expected_workspace = query.registry_source, query.registry_workspace
    if (expected is not None and destination != expected) or (
        (expected is not None or expected_workspace is not None)
        and workspace != expected_workspace
    ):
        message = "the signed statement was read from another registry or workspace"
        gaps.append(f"model version: {message}")
        return ModelVersionEvidence(
            "failed", query.name, query.version, message=message,
            registry=destination, workspace=workspace,
        )
    gaps.append(
        "model version: the signer paired it with the capsule; the weights are not identified"
    )
    if expected is None:
        gaps.append(
            "model version: no expected registry was given, so the statement's registry "
            "was not checked"
        )
    elif not destination.startswith(("http://", "https://")):
        gaps.append(
            "model version: the statement's registry address names no single registry, "
            "so it was not checked"
        )
    return ModelVersionEvidence(
        "signed_claim",
        query.name,
        query.version,
        observed_at if isinstance(observed_at, str) else None,
        registry=destination,
        workspace=workspace,
    )


def _holds(experiment: Experiment, capsule: Path) -> bool:
    wanted = capsule.resolve()
    return any(Path(run.capsule_ref).resolve() == wanted for run in experiment.runs)


def _item_counts(
    experiment: Experiment,
    query: EvaluationQuery,
    report: EvidenceGateReport,
) -> SignalCounts:
    """Outcome of each candidate item. A score counts only if its capsule bears it out."""
    doubted = {finding.evidence_ref for finding in report.findings}
    tally: Counter[str] = Counter()
    for run in experiment.runs:
        capsule = Path(run.capsule_ref)
        if run.status is ItemRunStatus.SKIPPED or not capsule.is_dir():
            tally["missing"] += 1
            continue
        if run.status is not ItemRunStatus.OK:
            tally["unevaluable"] += 1
            continue
        try:
            value, value_type = _run_value(run, query.metric)
        except ExperimentError:
            tally["unevaluable"] += 1
            continue
        if value is None:
            tally["missing"] += 1
        elif (
            value_type is not ScoreValueType.BOOLEAN
            or query.direction != "higher-better"
            or run.capsule_ref in doubted
        ):
            tally["unevaluable"] += 1
        else:
            tally["passed" if value else "failed"] += 1
    try:
        baseline = load_experiment(query.baseline, query.experiments_dir)
    except ExperimentError:
        baseline = None  # the gate already reported it
    if baseline is not None:
        ran = {run.item_id for run in experiment.runs}
        tally["missing"] += len({run.item_id for run in baseline.runs} - ran)
    return SignalCounts(**tally)


def evaluation_signal(
    candidate: Path,
    baseline: Path | None,
    query: EvaluationQuery | None,
    *,
    verified: Callable[[Path], bool],
    gaps: list[str],
) -> EvaluationEvidence:
    """*verified* holds every capsule of the experiments to the caller's trust anchors."""
    if query is None:
        return EvaluationEvidence("not_checked", message="no evaluation was given")

    def unchecked(message: str) -> EvaluationEvidence:
        gaps.append(f"evaluation: not checked: {message}")
        return EvaluationEvidence("not_checked", query.metric, message=message)

    try:
        experiment = load_experiment(query.candidate, query.experiments_dir)
        if not _holds(experiment, candidate):
            # Good scores of another run say nothing about this one.
            return unchecked("the candidate experiment does not include the candidate capsule")
        report = evaluate_evidence_gate(
            query.baseline,
            query.candidate,
            metric=query.metric,
            direction=query.direction,
            experiments_dir=query.experiments_dir,
            accept_unsigned_scores=query.accept_unsigned_scores,
            accept_imported_scores=query.accept_imported_scores,
            verified=verified,
        )
        counts = _item_counts(experiment, query, report)
    except Exception as exc:  # noqa: BLE001 - cannot evaluate is a gap, never a pass
        return unchecked(f"the experiment could not be evaluated ({type(exc).__name__})")

    verdict = report.verdict
    codes = tuple(dict.fromkeys(finding.code for finding in report.findings))
    message = ""
    if verdict is not GateVerdict.PASS_CANDIDATE:
        message = "the evidence gate did not support a pass"
        gaps.append(f"evaluation: {verdict.value}: {', '.join(codes)}")
    if query.accept_unsigned_scores:
        gaps.append("evaluation: scores that no seal covers were accepted")
    if query.accept_imported_scores and report.imported_scores:
        gaps.append(f"evaluation: {report.imported_scores} imported score(s) were accepted")
    if baseline is not None:
        try:
            same = _holds(load_experiment(query.baseline, query.experiments_dir), baseline)
        except Exception:  # noqa: BLE001 - the gate already reported it as unavailable
            same = False
        if not same:
            gaps.append("evaluation: its baseline does not include the baseline capsule")
    return EvaluationEvidence(
        verdict.value, query.metric, len(experiment.runs), codes, message, counts
    )


def human_review_signal(
    candidate: Path, data_dir: Path | None, gaps: list[str]
) -> HumanReviewEvidence:
    try:
        human = [
            score
            for score in effective_scores(capsule_scores(candidate, data_dir))
            if score.source is ScoreSource.HUMAN
        ]
    except Exception as exc:  # noqa: BLE001 - an unreadable log is not an empty one
        message = f"the scores could not be read ({type(exc).__name__})"
        gaps.append(f"human review: {message}")
        return HumanReviewEvidence("unreadable", message=message)
    if not human:
        return HumanReviewEvidence("none", message="no human score is recorded")
    gaps.append("human review: the reviewer names are as recorded; no signature was checked")
    imported = sum(score.imported for score in human)
    message = imported_human_note(imported) if imported else ""
    if imported:
        gaps.append(f"human review: {message}")
    return HumanReviewEvidence(
        "imported" if imported == len(human) else "recorded",
        tuple(
            {
                "metric": score.name,
                # Free text can hold prompt or customer content.
                "value": None if isinstance(score.value, str) else score.value,
                "reviewer": score.evaluator_id,
                "created_at": score.created_at,
                "imported": score.imported,
            }
            for score in human
        ),
        message,
    )
