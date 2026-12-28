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
"""Compliance audit engine: maps capsule evidence to regulatory controls."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ulid import ULID

from novafabric._capsule_fs import (
    CapsuleEntryError,
    list_capsule_dir_names,
    open_capsule_file,
    open_capsule_member_or_none,
)
from novafabric._capsule_incomplete import CAPTURE_INCOMPLETE_REASON, incomplete_capsule_kind
from novafabric.capture.record_roles import (
    classify_model_calls,
    counts_whatever_else,
    role_projection,
)
from novafabric.compliance.capture_coverage import evidence_is_uncaptured, not_captured_note
from novafabric.trust.novaseal.capsule_verify import PRE_DIGEST_SEAL_NOTE
from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED

if TYPE_CHECKING:
    from novafabric.trust.novaseal.capsule_verify import SealCoverage, SealVerdict

from novafabric._safe_path import is_reserved_store_name

from .models import (
    AuditFinding,
    AuditReport,
    Control,
    ControlCoverage,
    ControlProfile,
    EvidenceRequirement,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Evidence-type → file presence check mapping
# ---------------------------------------------------------------------------

# Each evidence type maps to a callable that takes the capsule dir and returns
# True if evidence of that type is present.
_EvidenceChecker = Callable[..., bool]


class AuditRecordTooLargeError(Exception):
    """A record, or the PII manifest, is over the reader's ``max_record_bytes``."""

    def __init__(self, name: str, limit: int) -> None:
        super().__init__(f"a record of {name} is over {limit} bytes")
        self.name = name
        self.limit = limit


def _records(
    capsule_dir: Path, name: str, max_record_bytes: int | None = None
) -> Iterator[dict[str, Any]]:
    """The non-empty JSON objects of a capsule stream. A link is never followed.

    A file's size says nothing: torn or garbage lines are not evidence. The file is
    read a line at a time, so only one record is held.

    Raises:
        AuditRecordTooLargeError: a line is over *max_record_bytes*.
    """
    handle = open_capsule_member_or_none(capsule_dir / name, operation="compliance export")
    if handle is None:
        return
    with handle:
        most = -1 if max_record_bytes is None else max_record_bytes + 1
        while line := handle.readline(most):
            if len(line) == most and not line.endswith(b"\n"):
                raise AuditRecordTooLargeError(name, most - 1)
            try:
                record = json.loads(line.decode("utf-8", errors="replace"))
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record:
                yield record


def _has_record(capsule_dir: Path, name: str, max_record_bytes: int | None = None) -> bool:
    return next(_records(capsule_dir, name, max_record_bytes), None) is not None


def _check_model_calls(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    return _has_record(capsule_dir, "model-calls.jsonl", max_record_bytes)


#: ``status`` values of a model-call record that got no usable reply.
_FAILED_CALL_STATUSES = frozenset({"error", "timeout", "denied"})


def _call_answered(record: dict[str, Any]) -> bool:
    return str(record.get("status")) not in _FAILED_CALL_STATUSES and not record.get("error")


def _check_answered_model_calls(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """At least one model call that did not fail.

    One SDK call leaves its own record and one per HTTP attempt. Only the record that
    counts as the call decides: an HTTP 200 under a call whose stream then broke is
    not an answer. The stream is read up to the first record that settles it.
    """
    answered_any = failed_any = False
    for record in _records(capsule_dir, "model-calls.jsonl", max_record_bytes):
        if not _call_answered(record):
            failed_any = True
        elif counts_whatever_else(record):
            return True
        else:
            answered_any = True
    if not (answered_any and failed_any):
        return answered_any
    # Answered records that may be attempts of a failed call: every record decides.
    roles_read: list[dict[str, Any]] = []
    answered: list[bool] = []
    for record in _records(capsule_dir, "model-calls.jsonl", max_record_bytes):
        roles_read.append(role_projection(record))
        answered.append(_call_answered(record))
    roles = classify_model_calls(roles_read)
    return any(ok and role.counts for ok, role in zip(answered, roles, strict=True))


def _has_score(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """A score in the capsule's own ``scores.jsonl`` that no record there withdraws or replaces.

    The score store is not read: it is outside the seal.
    """
    from novafabric.eval.scores import SCORES_FILENAME, Score  # noqa: PLC0415

    live: set[str] = set()
    replaced: set[str] = set()
    for record in _records(capsule_dir, SCORES_FILENAME, max_record_bytes):
        try:
            score = Score.model_validate(record)
        except ValueError:  # pydantic's ValidationError is one
            continue
        if score.supersedes is not None:
            replaced.add(score.supersedes)
        if not score.withdrawn:
            live.add(score.score_id)
    return bool(live - replaced)


def _is_eval_result(capsule_dir: Path, rel: str, max_record_bytes: int | None) -> bool:
    """A non-empty JSON object at *rel*. A link is never followed."""
    try:
        with open_capsule_file(capsule_dir, rel, operation="compliance export") as handle:
            data = handle.read(-1 if max_record_bytes is None else max_record_bytes + 1)
    except (CapsuleEntryError, OSError, ValueError):
        return False
    if max_record_bytes is not None and len(data) > max_record_bytes:
        raise AuditRecordTooLargeError(rel, max_record_bytes)
    try:
        document = json.loads(data.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return False
    return isinstance(document, dict) and bool(document)


def evaluation_record_files(
    capsule_dir: Path, max_record_bytes: int | None = None
) -> list[str]:
    """The capsule files that hold evaluation evidence: scores and eval results."""
    from novafabric.eval.scores import SCORES_FILENAME  # noqa: PLC0415

    found = [SCORES_FILENAME] if _has_score(capsule_dir, max_record_bytes) else []
    try:
        names = list_capsule_dir_names(
            capsule_dir, "eval-results", operation="compliance export"
        )
    except (CapsuleEntryError, OSError):
        names = []
    for name in names:
        rel = f"eval-results/{name}"
        if name.endswith(".json") and _is_eval_result(capsule_dir, rel, max_record_bytes):
            found.append(rel)
    return found


def _check_tool_permissions(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    return _has_record(capsule_dir, "tool-permission-events.jsonl", max_record_bytes)


def _check_pii_scan(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """The ``--pii-subject`` stage's ``redaction_manifest.json``, parsed (compliance-privacy-04).

    Every capture writes ``redaction-proof.json`` — the *secret* scanner's proof — so
    accepting it scored GDPR Art.17 erasure "covered" for runs no PII scan ever saw.
    Neither is any file under ``compliance/pii/`` (nothing writes one there) evidence.
    """
    from novafabric.compliance.pii.manifest import RedactionManifest  # noqa: PLC0415

    name = "redaction_manifest.json"
    handle = open_capsule_member_or_none(capsule_dir / name, operation="compliance export")
    if handle is None:
        return False
    with handle:
        data = handle.read(-1 if max_record_bytes is None else max_record_bytes + 1)
    if max_record_bytes is not None and len(data) > max_record_bytes:
        raise AuditRecordTooLargeError(name, max_record_bytes)
    try:
        RedactionManifest.model_validate_json(data.decode("utf-8", errors="replace"))
    except ValueError:
        return False
    return True


def _check_policy_events(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """Policy events: a deny decision or a policy record in tool-permission-events.jsonl."""
    return any(
        record.get("decision") in ("deny", "denied", "block", "blocked")
        or record.get("event_type") in ("policy_decision", "policy_event")
        for record in _records(capsule_dir, "tool-permission-events.jsonl", max_record_bytes)
    )


def _check_seal_signature(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """A NovaSeal seal that verifies — never the existence of a file (review cli-a-03)."""
    from novafabric.trust.novaseal.capsule_verify import capsule_seal_verifies  # noqa: PLC0415

    return capsule_seal_verifies(capsule_dir)


#: Why a file that is present does not count: no seal that verifies covers it.
INTEGRITY_NOTE = "integrity not established (no seal that verifies covers the file)"

INTEGRITY_NOT_ESTABLISHED_MESSAGE = (
    "the capsule has no .seal, so the integrity of its files is not established: nothing "
    "shows whether they were edited, or whether a seal was removed. With sealing configured "
    "(or --require-seal) they are not scored"
)

SEAL_INVALID_MESSAGE = (
    "the capsule carries a .seal that failed seal verification (for example a member or "
    "the manifest edited after sealing, a damaged or substituted seal, or a .seal that is "
    "not a plain directory); its seal is not evidence — run `nova verify <capsule>` for "
    "the reasons. A seal that verifies but does not name the evidence streams (made before "
    "evidence digests, or a stream added after sealing) cannot show edits to them and is "
    "reported separately as a non-blocking seal_unbound finding, so the absence of "
    "seal_invalid is not proof that nothing was edited."
)

SEAL_REMOVED_MESSAGE = (
    "the capsule's .seal was removed and no record explains it, so none of its files is "
    "seal evidence — run `nova verify <capsule>` for the reasons."
)

SEAL_UNBOUND_MESSAGE = (
    "the capsule's .seal verifies, but it does not name some or all of the capsule's "
    "evidence streams (it was made before evidence digests, or a stream was added after "
    "sealing), so an edit to those streams would not be detected by the seal. This does "
    "not say the capsule was edited; run `nova verify <capsule>` to see what the seal "
    "covers."
)


def seal_verdict_of_evidence(capsule_dir: Path) -> SealVerdict:
    """:func:`seal_coverage_of_evidence` with the reason (``SealVerdict.reason``).

    The exports' verdict, so a removed seal is ``invalid``, not ``absent``.
    """
    from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415
    from novafabric.kg.capsule_ingest import capsule_event_files  # noqa: PLC0415

    return seal_verdict_for_reading(capsule_dir, capsule_event_files(capsule_dir))


def seal_coverage_of_evidence(capsule_dir: Path) -> SealCoverage:
    """One verification of *capsule_dir*'s seal against the capsule's evidence streams.

    The streams are the ones knowledge-graph ingest reads
    (:func:`~novafabric.kg.capsule_ingest.capsule_event_files`), so the audit and the
    ingest agree on what a seal must name. ``"invalid"`` is a seal that fails
    verification, ``"unbound"`` one that verifies but does not name those streams. The
    capsule is verified **once** (:func:`capsule_seal_coverage`): asking twice, bare and
    then with the streams, would let a capsule edited in between flip the answer.
    """
    from novafabric.kg.capsule_ingest import capsule_event_files  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import capsule_seal_coverage  # noqa: PLC0415

    return capsule_seal_coverage(capsule_dir, must_cover=capsule_event_files(capsule_dir))


def _seal_findings(capsule_dirs: Sequence[Path]) -> list[AuditFinding]:
    """``seal_invalid`` / ``seal_unbound`` findings, one capsule verified once each.

    ``_check_seal_signature`` answers False both for a capsule that was never sealed and
    for one whose ``.seal`` exists and fails, which is right for scoring (only a verifying
    seal is evidence) and says nothing about tampering. A capsule with no ``.seal``, or one
    whose seal verifies and names its evidence streams, is not a finding.
    """
    return _findings_from_verdicts([(cd, seal_verdict_of_evidence(cd)) for cd in capsule_dirs])


def _note_removed_seals_not_checked(unsealed: Sequence[Path]) -> None:
    """Say once, on the CLI, that a removed seal could not be looked for."""
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        note_removed_seal_not_checked,
    )
    from novafabric.trust.novaseal.removed_seal import ConfiguredLog  # noqa: PLC0415

    log = ConfiguredLog()
    for capsule_dir in unsealed:
        note_removed_seal_not_checked(capsule_dir, log)


def _findings_from_verdicts(verdicts: Sequence[tuple[Path, SealVerdict]]) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    for cd, verdict in verdicts:
        if verdict.coverage == "invalid":
            findings.append(
                AuditFinding(
                    code="seal_invalid",
                    capsule_id=cd.name,
                    message=(
                        verdict.detail
                        if verdict.detail == CANNOT_TELL_SEALED
                        else SEAL_REMOVED_MESSAGE
                        if verdict.reason == "seal_removed"
                        else SEAL_INVALID_MESSAGE
                    ),
                    reason=verdict.reason,
                )
            )
        elif verdict.coverage == "unbound":
            findings.append(
                AuditFinding(
                    code="seal_unbound",
                    capsule_id=cd.name,
                    message=SEAL_UNBOUND_MESSAGE,
                    reason=verdict.reason,
                )
            )
    return findings


def sealing_configured() -> bool:
    """True when this host is set up to seal capsules, even if the set-up is broken.

    A ``novaseal.yaml`` that does not load was still meant to seal, so it counts.
    """
    from novafabric.trust.novaseal.config import load_signing_profile  # noqa: PLC0415

    try:
        return load_signing_profile() is not None
    except Exception:  # noqa: BLE001 — unreadable set-up must not relax the audit
        log.warning("NovaSeal configuration does not load; requiring seals", exc_info=True)
        return True


def _check_tool_calls(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    """At least one recorded tool call (capture creates the file empty for every run)."""
    return _has_record(capsule_dir, "tool-calls.jsonl", max_record_bytes)


def _check_lineage(capsule_dir: Path, max_record_bytes: int | None = None) -> bool:
    return _has_record(capsule_dir, "lineage.jsonl", max_record_bytes)


_EVIDENCE_CHECKERS: dict[str, _EvidenceChecker] = {
    "model_calls": _check_model_calls,
    "answered_model_calls": _check_answered_model_calls,
    "tool_permissions": _check_tool_permissions,
    "pii_scan": _check_pii_scan,
    "policy_events": _check_policy_events,
    "seal_signature": _check_seal_signature,
    "lineage": _check_lineage,
    "tool_calls": _check_tool_calls,
}

#: Every ``evidence_type`` token a profile may use (one checker each).
#: ``answered_model_calls`` is how ``model_calls`` is read for an evaluation control.
KNOWN_EVIDENCE_TYPES: frozenset[str] = frozenset(_EVIDENCE_CHECKERS) - {"answered_model_calls"}

#: The most a control marked ``asks_about`` scores without what it asks for.
_OUTCOME_NOT_SHOWN_SCORE = 0.5

EVALUATION_FOUND = "Evaluation records in the capsule (scores.jsonl or eval-results/)"
EVALUATION_MISSING = (
    "Evaluation results: no score or eval result in a capsule is counted (scores added "
    "after sealing are not); a model call record does not show an evaluation"
)
DATA_OUTCOME_MISSING = (
    "Outcome: no record shows that what this control asks was achieved; a redaction "
    "manifest or a model call record is supporting evidence only"
)
ALL_CALLS_FAILED = "every recorded model call failed"


def _requirements(control: Control) -> list[EvidenceRequirement]:
    """*control*'s requirements, as they are checked: a failed call evaluates nothing."""
    if control.asks_about != "evaluation":
        return control.evidence_requirements
    return [
        req.model_copy(update={"evidence_type": "answered_model_calls"})
        if req.evidence_type == "model_calls"
        else req
        for req in control.evidence_requirements
    ]


#: The capsule file each checker reads (``seal_signature`` reads the seal itself).
_EVIDENCE_SOURCES: dict[str, str] = {
    "model_calls": "model-calls.jsonl",
    "answered_model_calls": "model-calls.jsonl",
    "tool_permissions": "tool-permission-events.jsonl",
    "policy_events": "tool-permission-events.jsonl",
    "pii_scan": "redaction_manifest.json",
    "lineage": "lineage.jsonl",
    "tool_calls": "tool-calls.jsonl",
}


def _has_evidence(
    capsule_dir: Path, evidence_type: str, max_record_bytes: int | None = None
) -> bool:
    """Return True if *capsule_dir* contains evidence of *evidence_type*."""
    checker = _EVIDENCE_CHECKERS.get(evidence_type)
    if checker is None:
        log.warning("Unknown evidence type %r — treating as absent", evidence_type)
        return False
    try:
        return checker(capsule_dir, max_record_bytes)
    except AuditRecordTooLargeError:
        raise  # "absent" would be a score of a record nobody read
    except Exception:
        log.debug(
            "Evidence check failed for %r in %s", evidence_type, capsule_dir, exc_info=True
        )
        return False


# ---------------------------------------------------------------------------
# AuditEngine
# ---------------------------------------------------------------------------


class AuditEngine:
    """Scans capsules in *data_dir* and maps evidence to controls in *profile*.

    Args:
        data_dir: Root data directory (contains a ``capsules/`` sub-directory).
        profile: :class:`ControlProfile` loaded from a YAML file.
        capsules_dir: Where the capsules are, when not ``<data_dir>/capsules``
            (e.g. ``$NOVAFABRIC_CAPSULE_DIR``). Optional; additive.
        capsule_paths: Scan exactly these capsule directories instead of every
            sub-directory of *capsules_dir* — a single-capsule audit. Optional;
            additive.
        require_seal: Score only files that a verifying seal covers, as is always done
            when sealing is configured on this host (:func:`sealing_configured`).
            Otherwise the files of an unsealed capsule are scored and reported as
            integrity not established. Optional; additive.
        max_record_bytes: Refuse, with :class:`AuditRecordTooLargeError`, a record
            over this many bytes rather than hold it. Optional; additive.
    """

    def __init__(
        self,
        data_dir: Path,
        profile: ControlProfile,
        capsules_dir: Path | None = None,
        *,
        capsule_paths: Sequence[Path] | None = None,
        require_seal: bool = False,
        max_record_bytes: int | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._profile = profile
        self._capsules_dir = capsules_dir if capsules_dir is not None else data_dir / "capsules"
        self._capsule_paths = list(capsule_paths) if capsule_paths is not None else None
        #: Files each scanned capsule's seal does not cover; filled by :meth:`scan`.
        self._uncovered: dict[Path, frozenset[str]] = {}
        #: Scanned capsules whose seal predates per-file digests; filled by :meth:`scan`.
        self._undigested: frozenset[Path] = frozenset()
        self._require_seal = require_seal
        self._max_record_bytes = max_record_bytes
        #: Scanned capsules with no ``.seal`` / a broken one; filled by :meth:`scan`.
        self._unsealed: frozenset[Path] = frozenset()
        #: Scanned capsules whose capture stopped part way; filled by :meth:`scan`.
        self._incomplete: frozenset[Path] = frozenset()
        self._broken: frozenset[Path] = frozenset()
        #: What :meth:`scan` has read so far: each capsule's evidence is read once per
        #: scan, however many controls ask for it. Emptied when the next scan starts.
        self._held: dict[tuple[Path, str], bool] = {}
        self._evaluations: dict[Path, list[str]] = {}
        #: Whether only sealed files are scored; decided by :meth:`scan`.
        self._seal_required = require_seal

    @property
    def capsules_dir(self) -> Path:
        """The directory whose sub-directories are scanned as capsules."""
        return self._capsules_dir

    @property
    def incomplete_capsule_ids(self) -> list[str]:
        """Capsules :meth:`scan` took no evidence from: their capture did not finish."""
        return sorted(cd.name for cd in self._incomplete)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def scan(self) -> AuditReport:
        """Scan capsules and produce a full :class:`AuditReport`."""
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            seal_predates_file_digests,
            uncovered_files,
        )

        capsule_dirs = self._find_capsules()
        self._held = {}
        self._evaluations = {}
        # What a stopped capture left out is unknown, so what it holds meets no control.
        self._incomplete = frozenset(
            cd for cd in capsule_dirs if incomplete_capsule_kind(cd) is not None
        )
        # Added or edited after sealing: nothing shows the run produced it.
        self._uncovered = {cd: frozenset(uncovered_files(cd)) for cd in capsule_dirs}
        # A seal made before per-file digests names no file: its files are unverifiable.
        self._undigested = frozenset(cd for cd in capsule_dirs if seal_predates_file_digests(cd))
        # One verification per capsule serves the scores, the findings and the count.
        verdicts = [(cd, seal_verdict_of_evidence(cd)) for cd in capsule_dirs]
        self._unsealed = frozenset(cd for cd, v in verdicts if v.coverage == "absent")
        self._broken = frozenset(cd for cd, v in verdicts if v.coverage == "invalid")
        _note_removed_seals_not_checked(sorted(self._unsealed))
        # Where seals are expected, a capsule without one cannot be told from a capsule
        # whose seal was removed, so deleting a seal must not leave its files scored.
        self._seal_required = self._require_seal or sealing_configured()
        coverages: list[ControlCoverage] = []

        for control in self._profile.controls:
            cov = self._score_control(control, capsule_dirs)
            coverages.append(cov)

        # Aggregate counters
        total = len(coverages)
        covered = sum(1 for c in coverages if c.status == "covered")
        partial = sum(1 for c in coverages if c.status == "partial")
        missing = sum(1 for c in coverages if c.status == "missing")
        not_captured = sum(1 for c in coverages if c.status == "not_applicable")

        # Weighted overall score — controls not captured by this version are
        # excluded rather than counted as zero (L18).
        scored = [
            (cov, ctrl)
            for cov, ctrl in zip(coverages, self._profile.controls, strict=True)
            if cov.status != "not_applicable"
        ]
        total_weight = sum(ctrl.weight for _, ctrl in scored)
        if total_weight > 0:
            weighted_score = sum(cov.coverage_score * ctrl.weight for cov, ctrl in scored)
            overall_score = weighted_score / total_weight
        else:
            overall_score = 0.0

        seal_verified = any(self._holds(cd, "seal_signature") for cd in capsule_dirs)
        # Only a "bound" seal is counted: an "unbound" one verifies but cannot show
        # edits to some evidence stream, and is never reported as verified.
        findings = _findings_from_verdicts(verdicts)
        resting_on_unsealed = {
            i for c in coverages for i in c.integrity_not_established_capsule_ids
        }
        findings += [
            AuditFinding(
                code="integrity_not_established",
                capsule_id=cd.name,
                message=INTEGRITY_NOT_ESTABLISHED_MESSAGE,
                reason=None,
            )
            for cd in capsule_dirs
            if cd in self._unsealed and cd.name in resting_on_unsealed
        ]
        findings += self._incomplete_findings(capsule_dirs)
        sealed_count = sum(1 for _, v in verdicts if v.coverage == "bound")

        return AuditReport(
            report_id=str(ULID()),
            generated_at=datetime.now(timezone.utc),
            profile_id=self._profile.id,
            profile_name=self._profile.name,
            framework=self._profile.framework,
            data_dir=str(self._data_dir.resolve()),
            capsule_count=len(capsule_dirs),
            total_controls=total,
            covered_controls=covered,
            partial_controls=partial,
            missing_controls=missing,
            not_captured_controls=not_captured,
            overall_score=round(overall_score, 4),
            coverages=coverages,
            evidence_seal_verified=seal_verified,
            sealed_capsule_count=sealed_count,
            findings=findings,
            seal_required=self._seal_required,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _find_capsules(self) -> list[Path]:
        """Return sorted list of capsule directories under :attr:`capsules_dir`."""
        if self._capsule_paths is not None:
            # A scan never lists a linked entry, named or not.
            return sorted(p for p in self._capsule_paths if p.is_dir() and not p.is_symlink())
        capsules_root = self._capsules_dir
        if not capsules_root.is_dir():
            return []
        dirs = sorted(
            p for p in capsules_root.iterdir()
            if p.is_dir() and not p.is_symlink()  # a scan never lists a linked entry
            and not is_reserved_store_name(p.name)
        )
        return dirs

    def _holds(self, capsule_dir: Path, evidence_type: str) -> bool:
        """:func:`_has_evidence`, asked of the files once per scan."""
        key = (capsule_dir, evidence_type)
        if key not in self._held:
            self._held[key] = _has_evidence(capsule_dir, evidence_type, self._max_record_bytes)
        return self._held[key]

    def _check_evidence(self, capsule_dir: Path, req: EvidenceRequirement) -> bool:
        """Check whether *capsule_dir* satisfies *req*.

        Nothing of an incomplete capsule counts. A file under a broken seal never counts,
        nor one a seal leaves uncovered. A file of an unsealed capsule counts only when
        seals are not required. ``seal_signature`` reads the seal itself.
        """
        if capsule_dir in self._incomplete:
            return False
        source = _EVIDENCE_SOURCES.get(req.evidence_type)
        if source is not None and (
            capsule_dir in self._broken
            or (self._seal_required and capsule_dir in self._unsealed)
            or capsule_dir in self._undigested
            or source in self._uncovered.get(capsule_dir, frozenset())
        ):
            return False
        return self._holds(capsule_dir, req.evidence_type)

    def _sealed_evidence(self, capsule_dir: Path, req: EvidenceRequirement) -> bool:
        """*req* is met by a file that a verifying seal covers."""
        return capsule_dir not in self._unsealed and self._check_evidence(capsule_dir, req)

    def _without_cover(
        self, req: EvidenceRequirement, capsule_dirs: list[Path]
    ) -> list[Path]:
        """Capsules that hold *req*'s file with no verifying seal covering it."""
        if req.evidence_type not in _EVIDENCE_SOURCES:
            return []
        return [
            cd
            for cd in capsule_dirs
            if cd not in self._incomplete
            and self._holds(cd, req.evidence_type)
            and not self._sealed_evidence(cd, req)
        ]

    def _held_by_incomplete(self, req: EvidenceRequirement, capsule_dirs: list[Path]) -> bool:
        """An incomplete capsule holds *req*'s evidence, which is therefore not counted."""
        return any(
            self._holds(cd, req.evidence_type)
            for cd in capsule_dirs
            if cd in self._incomplete
        )

    def _evaluation_files(self, capsule_dir: Path) -> list[str]:
        if capsule_dir not in self._evaluations:
            self._evaluations[capsule_dir] = evaluation_record_files(
                capsule_dir, self._max_record_bytes
            )
        return self._evaluations[capsule_dir]

    def _counts_evaluation(self, capsule_dir: Path) -> bool:
        """The rules of :meth:`_check_evidence`, for the capsule's evaluation files."""
        if (
            capsule_dir in self._incomplete
            or capsule_dir in self._broken
            or capsule_dir in self._undigested
            or (self._seal_required and capsule_dir in self._unsealed)
        ):
            return False
        uncovered = self._uncovered.get(capsule_dir, frozenset())
        return any(name not in uncovered for name in self._evaluation_files(capsule_dir))

    def _evaluation_not_counted(self, capsule_dirs: list[Path]) -> str:
        """:data:`EVALUATION_MISSING`, saying why an evaluation that is there does not count."""
        holders = [cd for cd in capsule_dirs if self._evaluation_files(cd)]
        if not holders:
            return EVALUATION_MISSING
        if all(cd in self._incomplete for cd in holders):
            return f"{EVALUATION_MISSING} — {CAPTURE_INCOMPLETE_REASON}"
        if any(cd in self._undigested for cd in holders):
            return f"{EVALUATION_MISSING} — {PRE_DIGEST_SEAL_NOTE}"
        return f"{EVALUATION_MISSING} — {INTEGRITY_NOTE}"

    def _incomplete_findings(self, capsule_dirs: list[Path]) -> list[AuditFinding]:
        """One ``capture_incomplete`` notice per skipped capsule, naming its controls.

        A control another capsule covers says nothing about the skipped one, so the
        notice does not depend on any control's status.
        """
        findings: list[AuditFinding] = []
        for cd in capsule_dirs:
            if cd not in self._incomplete:
                continue
            held: dict[str, bool] = {}
            for control in self._profile.controls:
                for req in _requirements(control):
                    if req.evidence_type in held:
                        continue
                    try:
                        held[req.evidence_type] = self._holds(cd, req.evidence_type)
                    except AuditRecordTooLargeError:
                        # A notice must not fail a scan; the unread record may be evidence.
                        held[req.evidence_type] = True
            evaluated = False
            if any(c.asks_about == "evaluation" for c in self._profile.controls):
                try:
                    evaluated = bool(self._evaluation_files(cd))
                except AuditRecordTooLargeError:
                    evaluated = True  # as above: the unread file may be evidence
            control_ids = [
                c.id
                for c in self._profile.controls
                if any(held[r.evidence_type] for r in _requirements(c))
                or (evaluated and c.asks_about == "evaluation")
            ]
            scope = (
                f"not counted for {', '.join(control_ids)}"
                if control_ids
                else "not counted (it holds no evidence for a control of this profile)"
            )
            findings.append(
                AuditFinding(
                    code="capture_incomplete",
                    capsule_id=cd.name,
                    message=f"the capture stopped before it finished; {scope}",
                    reason=None,
                    control_ids=control_ids,
                )
            )
        return findings

    def _missing_description(
        self, req: EvidenceRequirement, capsule_dirs: list[Path]
    ) -> str:
        """*req*'s description, saying why evidence that is there does not meet it."""
        uncounted = [
            cd for cd in self._without_cover(req, capsule_dirs)
            if not self._check_evidence(cd, req)
        ]
        if not uncounted:
            if self._held_by_incomplete(req, capsule_dirs):
                return f"{req.description} — {CAPTURE_INCOMPLETE_REASON}"
            if req.evidence_type == "answered_model_calls":
                recorded = req.model_copy(update={"evidence_type": "model_calls"})
                if any(self._check_evidence(cd, recorded) for cd in capsule_dirs):
                    return f"{req.description} — {ALL_CALLS_FAILED}"
            return req.description
        if any(cd in self._undigested for cd in uncounted):
            return f"{req.description} — {PRE_DIGEST_SEAL_NOTE}"
        return f"{req.description} — {INTEGRITY_NOTE}"

    def _score_control(
        self, control: Control, capsule_dirs: list[Path]
    ) -> ControlCoverage:
        """Compute :class:`ControlCoverage` for *control* across all capsules."""
        if not capsule_dirs:
            return ControlCoverage(
                control_id=control.id,
                control_title=control.title,
                status="missing",
                coverage_score=0.0,
                evidence_found=[],
                evidence_missing=[
                    req.description
                    for req in control.evidence_requirements
                    if req.required
                ],
                capsule_ids=[],
            )

        # For each requirement, check whether *any* capsule satisfies it.
        requirements = _requirements(control)
        found_descs: list[str] = []
        missing_descs: list[str] = []
        contributing_capsule_ids: list[str] = []

        # L18: evidence this version never captures, absent from every scanned
        # capsule, is reported as not captured — never scored as a failure.
        uncaptured = [
            r for r in requirements
            if evidence_is_uncaptured(
                r.evidence_type,
                [
                    cd
                    for cd in capsule_dirs
                    if _EVIDENCE_SOURCES.get(r.evidence_type) not in self._uncovered.get(cd, ())
                ],
            )
        ]
        not_captured_descs = [not_captured_note(r.description) for r in uncaptured]
        uncaptured_required = any(r.required for r in uncaptured)
        scored_reqs = [r for r in requirements if r not in uncaptured]
        if uncaptured and not scored_reqs:
            return ControlCoverage(
                control_id=control.id,
                control_title=control.title,
                status="not_applicable",
                coverage_score=0.0,
                evidence_not_captured=not_captured_descs,
            )

        required_reqs = [r for r in scored_reqs if r.required]
        optional_reqs = [r for r in scored_reqs if not r.required]

        required_satisfied = 0
        optional_satisfied = 0

        for req in required_reqs:
            satisfied_by: list[str] = []
            for cd in capsule_dirs:
                if self._check_evidence(cd, req):
                    satisfied_by.append(cd.name)
            if satisfied_by:
                required_satisfied += 1
                found_descs.append(req.description)
                for cid in satisfied_by:
                    if cid not in contributing_capsule_ids:
                        contributing_capsule_ids.append(cid)
            else:
                missing_descs.append(self._missing_description(req, capsule_dirs))

        for req in optional_reqs:
            satisfied_by = []
            for cd in capsule_dirs:
                if self._check_evidence(cd, req):
                    satisfied_by.append(cd.name)
            if satisfied_by:
                optional_satisfied += 1
                found_descs.append(req.description)
                for cid in satisfied_by:
                    if cid not in contributing_capsule_ids:
                        contributing_capsule_ids.append(cid)
            elif self._held_by_incomplete(req, capsule_dirs):
                missing_descs.append(f"{req.description} — {CAPTURE_INCOMPLETE_REASON}")

        unestablished_descs: list[str] = []
        unestablished_ids: list[str] = []
        for req in scored_reqs:
            uncovered = self._without_cover(req, capsule_dirs)
            if uncovered and not any(self._sealed_evidence(cd, req) for cd in capsule_dirs):
                unestablished_descs.append(req.description)
            unestablished_ids += [c.name for c in uncovered if c.name not in unestablished_ids]

        total_required = len(required_reqs)
        total_optional = len(optional_reqs)
        total_reqs = total_required + total_optional

        # Score: required carry full weight; optional carry half weight
        if total_reqs == 0 or (total_required == 0 and optional_satisfied == 0):
            # Nothing required and nothing found: no evidence bears on the control,
            # so it is missing. "Every required requirement met" holds vacuously
            # here and must not be read as covered. (When a required requirement
            # was set aside as not captured, the not-captured note says why.)
            coverage_score = 0.0
            status: str = "missing"
        else:
            required_score = (required_satisfied / total_required) if total_required > 0 else 1.0
            optional_score = (optional_satisfied / total_optional) if total_optional > 0 else 1.0

            # Blend: required requirements dominate (75% weight)
            if total_required > 0 and total_optional > 0:
                coverage_score = 0.75 * required_score + 0.25 * optional_score
            elif total_required > 0:
                coverage_score = required_score
            else:
                coverage_score = optional_score

            # Determine status from required satisfaction
            if required_satisfied == total_required and (
                optional_satisfied == total_optional or total_optional == 0
            ):
                status = "covered"
            elif required_satisfied == total_required:
                # All required met but some optional missing → covered
                status = "covered"
            elif required_satisfied > 0:
                status = "partial"
            else:
                status = "missing"

        if status == "covered" and uncaptured_required:
            # What this version captures is all present, but a required part of
            # the control is not captured at all: never claim full coverage.
            status = "partial"

        if control.asks_about == "evaluation":
            evaluated = [cd for cd in capsule_dirs if self._counts_evaluation(cd)]
            uncovered = [
                cd
                for cd in capsule_dirs
                if cd not in self._incomplete
                and self._evaluation_files(cd)
                and not (cd not in self._unsealed and self._counts_evaluation(cd))
            ]
            if uncovered and not any(cd not in self._unsealed for cd in evaluated):
                unestablished_descs.append(EVALUATION_FOUND)
            unestablished_ids += [c.name for c in uncovered if c.name not in unestablished_ids]
            if evaluated:
                found_descs.append(EVALUATION_FOUND)
                contributing_capsule_ids += [
                    c.name for c in evaluated if c.name not in contributing_capsule_ids
                ]
                if status == "missing":
                    status, coverage_score = "partial", _OUTCOME_NOT_SHOWN_SCORE
            else:
                missing_descs.append(self._evaluation_not_counted(capsule_dirs))
                if status == "covered":
                    status = "partial"
                coverage_score = min(coverage_score, _OUTCOME_NOT_SHOWN_SCORE)
        elif control.asks_about == "data_outcome" and status != "missing":
            missing_descs.append(DATA_OUTCOME_MISSING)
            status = "partial"
            coverage_score = min(coverage_score, _OUTCOME_NOT_SHOWN_SCORE)

        return ControlCoverage(
            control_id=control.id,
            control_title=control.title,
            status=status,  # type: ignore[arg-type]
            coverage_score=round(coverage_score, 4),
            evidence_found=found_descs,
            evidence_missing=missing_descs,
            evidence_not_captured=not_captured_descs,
            evidence_integrity_not_established=unestablished_descs,
            integrity_not_established_capsule_ids=unestablished_ids,
            capsule_ids=contributing_capsule_ids,
        )
