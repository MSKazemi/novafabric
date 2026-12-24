"""Update pre-check advice, human decision and observed cluster outcome, kept apart (experimental).

A recorder puts up to three separate sections under manifest ``extensions``
[:data:`EXTENSION_KEY`]; :func:`read_upgrade_precheck` reads them offline. No section is ever
inferred from another: advice is not approval, approval is not execution, and neither is an
outcome. Whatever cannot be established is ``unknown``. No cluster or network is contacted.

The sources, identities and times are claims of whoever wrote the capsule. A valid seal shows
they were not changed afterwards, not that they are true.
"""
from __future__ import annotations

import hashlib
import heapq
import logging
import unicodedata
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

import yaml
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    CapsuleLinkError,
    CapsuleSpecialFileError,
    refuse_capsule_links,
)
from novafabric._capsule_incomplete import capture_incomplete_note, incomplete_capsule_kind
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    CapsuleUnredactedError,
    seal_is_valid_or_refuse,
)

logger = logging.getLogger(__name__)

EXTENSION_KEY = "io.novafabric.upgrade_precheck"
#: The only record format this module reads. A record may name it in ``schema_version``.
SCHEMA_VERSION = "0.1.0"
MAX_OBSERVATIONS = 1000
_OPERATION = "reading upgrade pre-check evidence"
_INCOMPLETE = "the capsule is an incomplete capture"
_MAX_NAMED = 5


def _plain(value: str) -> str:
    """Refuse text that reads as something else: blank, padded, or with invisible characters."""
    if value != value.strip() or not value.isprintable():
        raise ValueError("must be printable text without surrounding spaces")
    return value


Text = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(_plain)]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Condition(_Strict):
    """A reported problem and what it affects, e.g. ``ClusterOperator`` / ``ingress``."""

    kind: Text
    name: Text
    condition: Text


class Advice(_Strict):
    """What a pre-check or planning tool proposed. The plan itself is stored only as a digest."""

    source: Text
    source_version: Text | None = None
    plan_digest: Digest
    assessed_at: AwareDatetime | None = None
    from_version: Text
    target_version: Text
    #: ``None`` when nothing was recorded, which is not the same as "no condition found".
    conditions: Annotated[tuple[Condition, ...], Field(max_length=256)] | None = None


class Proof(_Strict):
    """Where the decision itself is recorded, e.g. a change ticket; not the advising tool."""

    source: Text
    reference: Text


class Decision(_Strict):
    """A human decision about one exact plan."""

    verdict: Literal["approved", "rejected"]
    plan_digest: Digest
    decided_by: Text
    decided_at: AwareDatetime
    proof: Proof


class Observation(_Strict):
    """Cluster version state read after the fact by something other than the advising tool."""

    source: Text
    observed_at: AwareDatetime
    version: Text
    state: Literal["Completed", "Partial", "Failed"]
    resource_version: Text | None = None


class UpgradePrecheckReport(BaseModel):
    """Three separate facts. ``reasons`` says why anything is ``unknown`` or was not recorded."""

    seal: Literal["valid", "absent", "unknown"]
    advice: Literal["recorded", "unknown"] = "unknown"
    decision: Literal["approved", "rejected", "unknown"] = "unknown"
    outcome: Literal["succeeded", "failed", "rolled_back", "unknown"] = "unknown"
    advice_record: Advice | None = None
    decision_record: Decision | None = None
    observations: tuple[Observation, ...] = ()
    reasons: list[str] = Field(default_factory=list)


def plan_digest(plan: bytes) -> str:
    """The digest of a proposed plan, for :class:`Advice` and :class:`Decision`."""
    return "sha256:" + hashlib.sha256(plan).hexdigest()


def read_upgrade_precheck(capsule_dir: Path) -> UpgradePrecheckReport:
    """Evaluate the pre-check evidence of one capsule directory. Reads local files only."""
    if not capsule_dir.is_dir():
        return _unusable("no capsule directory")
    if incomplete_capsule_kind(capsule_dir) is not None:
        return _unusable(_INCOMPLETE)
    try:
        refuse_capsule_links(capsule_dir, operation=_OPERATION, capsule_name=capsule_dir.name)
        sealed = seal_is_valid_or_refuse(capsule_dir)
        manifest = read_capsule_manifest(capsule_dir, operation=_OPERATION)
    except CapsuleUnredactedError:
        return _unusable("the capsule holds unredacted streams")
    except CapsuleSealInvalidError as exc:
        if exc.reason == "seal_config_unusable":
            return _unusable("the capsule seal could not be checked")
        return _unusable("the capsule seal is not valid")
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError) as exc:
        logger.warning("upgrade_precheck_capsule_unreadable", extra={"error": type(exc).__name__})
        return _unusable(_unreadable_reason(exc))
    if manifest is None:
        return _unusable("no capsule manifest")
    # Again on what was read: the check above skips a large manifest and capsule.json.
    if capture_incomplete_note(manifest.data) is not None:
        return _unusable(_INCOMPLETE)
    if not isinstance(manifest.data.get("run_id"), str):
        return _unusable("the capsule manifest names no run")
    extensions = manifest.data.get("extensions")
    record = extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None
    report = UpgradePrecheckReport(seal="valid" if sealed else "absent")
    if not isinstance(record, dict):
        malformed = "the upgrade pre-check record is not a mapping"
        report.reasons.append("no upgrade pre-check record" if record is None else malformed)
        return report
    if record.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        report.reasons.append(f"unsupported schema_version: only {SCHEMA_VERSION} is read")
        return report
    _name_unrecognised(record, report)
    _read_advice(record.get("advice"), report)
    _read_decision(record.get("decision"), report)
    _read_outcome(record.get("observations"), report)
    return report


def _unreadable_reason(exc: Exception) -> str:
    """Which refusal it was, without its message: that can hold paths and file content."""
    cause = exc.__cause__ if isinstance(exc, CapsuleManifestError) else exc
    if isinstance(cause, CapsuleLinkError):
        return "the capsule holds a symbolic link"
    if isinstance(cause, CapsuleSpecialFileError):
        return "the capsule manifest is not a regular file"
    if isinstance(cause, CapsuleFileTooLargeError):
        return "the capsule manifest is too large"
    if isinstance(exc, CapsuleManifestError) and not isinstance(cause, OSError):
        return "the capsule manifest is damaged or truncated"
    return "the capsule could not be read"


def _shown(value: object) -> str:
    """A name from the capsule as a reason may repeat it: short, and nothing invisible."""
    return "".join(c if c.isprintable() else "?" for c in str(value)[:64])


def _name_unrecognised(record: dict[Any, Any], report: UpgradePrecheckReport) -> None:
    unknown = {str(key) for key in record} - {
        "schema_version", "advice", "decision", "observations"
    }
    if unknown:
        named = ", ".join(map(_shown, heapq.nsmallest(_MAX_NAMED, unknown)))
        more = f" and {len(unknown) - _MAX_NAMED} more" if len(unknown) > _MAX_NAMED else ""
        report.reasons.append(f"unrecognised sections ignored: {named}{more}")


def _unusable(reason: str) -> UpgradePrecheckReport:
    return UpgradePrecheckReport(seal="unknown", reasons=[reason])


_Section = TypeVar("_Section", bound=BaseModel)


def _parse(
    model: type[_Section], value: Any, name: str, report: UpgradePrecheckReport
) -> _Section | None:
    if value is None:
        report.reasons.append(f"{name}: not recorded")
        return None
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        # Field names only: a rejected value may be something that should not be repeated.
        where = sorted({".".join(map(_shown, e["loc"])) or "record" for e in exc.errors()})
        reason = f"{name}: invalid fields: {', '.join(where)[:200]}"
        if reason not in report.reasons:
            report.reasons.append(reason)
        return None


def _read_advice(value: Any, report: UpgradePrecheckReport) -> None:
    advice = _parse(Advice, value, "advice", report)
    if advice is not None:
        report.advice, report.advice_record = "recorded", advice
        if advice.conditions is None:
            report.reasons.append("advice: conditions not recorded, which is not a clean result")


def _same_source(left: str, right: str) -> bool:
    # NFKC: a full-width or ligature spelling is the same name.
    return unicodedata.normalize("NFKC", left).casefold() == (
        unicodedata.normalize("NFKC", right).casefold()
    )


def _read_decision(value: Any, report: UpgradePrecheckReport) -> None:
    decision = _parse(Decision, value, "decision", report)
    if decision is None:
        return
    report.decision_record = decision
    advice = report.advice_record
    if advice is None:
        report.reasons.append("decision: no advice to bind it to")
    elif decision.plan_digest != advice.plan_digest:
        report.reasons.append("decision: made on a different plan than the one recorded")
    elif _same_source(decision.proof.source, advice.source):
        report.reasons.append("decision: its proof comes from the advising source")
    elif _same_source(decision.decided_by, advice.source):
        report.reasons.append("decision: made by the advising source itself")
    elif advice.assessed_at is None:
        report.reasons.append("decision: the assessment is undated, so the order is not checked")
    elif decision.decided_at < advice.assessed_at:
        report.reasons.append("decision: dated before the assessment")
    else:
        report.decision = decision.verdict


def _read_outcome(value: Any, report: UpgradePrecheckReport) -> None:
    if value is None or value == []:
        report.reasons.append("outcome: no observation recorded")
        return
    if not isinstance(value, list):
        report.reasons.append("outcome: observations are not a list")
        return
    if len(value) > MAX_OBSERVATIONS:
        report.reasons.append(f"outcome: more than {MAX_OBSERVATIONS} observations")
        return
    parsed = [_parse(Observation, item, "outcome", report) for item in value]
    observations = sorted((o for o in parsed if o is not None), key=lambda o: o.observed_at)
    report.observations = tuple(observations)
    advice = report.advice_record
    if len(observations) != len(value):
        # The unreadable one could be the latest, and could say the opposite.
        return
    if advice is None or advice.assessed_at is None:
        report.reasons.append("outcome: no assessed advice, so no target or staleness check")
        return
    if advice.from_version == advice.target_version:
        report.reasons.append("outcome: the advice proposes no version change")
        return
    fresh = [
        o for o in observations
        if o.observed_at > advice.assessed_at and not _same_source(o.source, advice.source)
    ]
    if not fresh:
        report.reasons.append("outcome: only stale observations or the advising source's own")
        return
    latest = fresh[-1]
    if any(
        (o.version, o.state) != (latest.version, latest.state)
        for o in fresh if o.observed_at == latest.observed_at
    ):
        report.reasons.append("outcome: observations at the same time disagree")
    elif latest.version == advice.target_version and latest.state == "Completed":
        report.outcome = "succeeded"
    elif latest.version == advice.target_version and latest.state == "Failed":
        report.outcome = "failed"
    elif (
        latest.version == advice.from_version
        and latest.state == "Completed"
        and any(o.version == advice.target_version for o in fresh)
    ):
        report.outcome = "rolled_back"
    else:
        report.reasons.append("outcome: the latest observation does not settle it")
