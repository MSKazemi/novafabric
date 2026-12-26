"""Suite → task → scorer provenance chain (ADR-0154 D4 / NF-230, experimental).

A suite-provenance document (the shape of the planned ``facets.eval_suite_provenance``)
names a suite and version, an ordered list of tasks, and the scorers that score them::

    {"suite_id": "...", "suite_version": "...",
     "tasks":   [{"task_id", "task_digest", "dataset_version_ref", "scorers": [scorer_id, ...],
                  "ref"?}],
     "scorers": [{"scorer_id", "scorer_kind": code|heuristic|judge|human, "scorer_digest",
                  "calibration_card_digest"? (required for judge), "ref"?}]}

:func:`verify_suite_chain` walks it and reports, never certifies:

- **structure** — every scorer a task names is declared; ids are unique; a judge scorer names
  the calibration card it was calibrated under;
- **digests** — with an artifact root, each ``ref`` is read (no link followed, regular files
  only) and its SHA-256 compared with the recorded digest: a mismatch is an *altered* task or
  scorer, an absent file a *missing* one;
- **score binding** — with the capsule's scores, each score is walked to the scorer whose
  ``scorer_id`` is its ``evaluator_id``: the kinds must agree, a judge score's
  ``eval_card_digest`` must be the scorer's calibration card, and the scorer must belong to a
  task, so every score reaches the task and scorer that produced it (the ADR-0087 binding).

A verifier never answers "intact" for what it did not check: a digest that was not re-hashed,
or scores that were not walked, make the verdict ``incomplete``, not ``intact``.

Record-only (ADR-0154 I-0): nothing here runs a task, a scorer or a judge, and nothing is
written. The capsule facet, sealing into the attestation and the per-score task reference
remain future design.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from novafabric._capped_list import CappedList
from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file
from novafabric._decode_error import decode_utf8
from novafabric.eval.scores import Score, ScoreSource, imported_human_note

__all__ = [
    "HONESTY_LINE",
    "MAX_DOCUMENT_BYTES",
    "ChainFinding",
    "ChainVerdict",
    "FindingKind",
    "SuiteChainDocumentError",
    "SuiteChainReport",
    "SuiteProvenance",
    "SuiteScorer",
    "SuiteTask",
    "load_suite_provenance",
    "provenance_of_bytes",
    "provenance_digest",
    "verify_suite_chain",
]

#: The evaluation-integrity honesty line ADR-0154 makes mandatory in every output.
HONESTY_LINE = (
    "Evaluation-integrity evidence only: this checks that the recorded suite -> task -> scorer "
    "chain is consistent and that its digests match. It does not certify the benchmark, the "
    "scorers or the scores, and it runs nothing."
)

#: A suite-provenance document larger than this is refused, not read in part.
MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_TASKS = 10_000
MAX_SCORERS = 1_000
_HASH_CHUNK = 1024 * 1024
_MAX_REPORTED_ERRORS = 5
#: Past this many, errors are counted only: listing them builds one object for each.
_MAX_LISTABLE_ERRORS = 100

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")


def _digest(value: str) -> str:
    if not _SHA256_RE.match(value):
        raise ValueError("must be a 'sha256:<64 lowercase hex>' digest")
    return value


def _ident(value: str) -> str:
    # Printed verbatim by the CLI: no control characters (terminal escapes), no blanks.
    if not value.strip() or not value.isprintable():
        raise ValueError("must be non-blank printable text")
    return value


Digest = Annotated[str, AfterValidator(_digest)]
Ident = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(_ident)]


class SuiteTask(BaseModel):
    """One task of the suite, in suite order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: Ident
    task_digest: Digest
    dataset_version_ref: Ident
    scorers: list[Ident] = Field(min_length=1, max_length=MAX_SCORERS)
    #: Path of the task artifact, relative to the artifact root (``--root``).
    ref: Ident | None = None


class SuiteScorer(BaseModel):
    """One scorer. A judge scorer names the calibration card it was calibrated under."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scorer_id: Ident
    scorer_kind: ScoreSource
    scorer_digest: Digest
    calibration_card_digest: Digest | None = None
    ref: Ident | None = None


class SuiteProvenance(BaseModel):
    """A suite-provenance document (the planned ``facets.eval_suite_provenance``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suite_id: Ident
    suite_version: Ident
    tasks: list[SuiteTask] = Field(min_length=1, max_length=MAX_TASKS)
    scorers: list[SuiteScorer] = Field(min_length=1, max_length=MAX_SCORERS)


class ChainVerdict(str, Enum):
    INTACT = "intact"  # every link checked, none broken
    BROKEN = "broken"  # at least one link is missing, altered or refused
    INCOMPLETE = "incomplete"  # nothing broken, but not everything was checked


class FindingKind(str, Enum):
    DUPLICATE_ID = "duplicate_id"
    MISSING_SCORER = "missing_scorer"  # a task names a scorer the suite does not declare
    JUDGE_WITHOUT_CALIBRATION = "judge_without_calibration"
    ALTERED_TASK = "altered_task"
    ALTERED_SCORER = "altered_scorer"
    MISSING_ARTIFACT = "missing_artifact"
    ARTIFACT_REFUSED = "artifact_refused"  # a link, a special file, or a path outside the root
    UNBOUND_SCORE = "unbound_score"  # a score whose evaluator is not a declared scorer
    SCORE_KIND_MISMATCH = "score_kind_mismatch"
    CALIBRATION_MISMATCH = "calibration_mismatch"
    UNWALKABLE_SCORE = "unwalkable_score"  # its scorer belongs to no task


class ChainFinding(BaseModel):
    """A broken link. *subject* is a task id, scorer id or score id, never a value."""

    model_config = ConfigDict(frozen=True)

    kind: FindingKind
    subject: str
    detail: str


class SuiteChainReport(BaseModel):
    suite_id: str
    suite_version: str
    provenance_digest: str
    verdict: ChainVerdict
    tasks: int
    scorers: int
    digests_rehashed: int
    scores_walked: int
    findings: list[ChainFinding]
    unchecked: list[str]
    notes: list[str]
    honesty_line: str = HONESTY_LINE


class SuiteChainDocumentError(Exception):
    """The suite-provenance document cannot be read or is not a valid document."""


def _refuse_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            # Two values for one key: whichever a reader keeps, the other is hidden.
            raise SuiteChainDocumentError(f"duplicate key {key!r} in the document")
        seen[key] = value
    return seen


def _read_document_bytes(path: Path) -> bytes:
    try:
        # O_NONBLOCK: a FIFO named as the document must not hang the open.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise SuiteChainDocumentError(
            f"cannot open {path}: {exc.strerror or type(exc).__name__}"
        ) from None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SuiteChainDocumentError(f"{path} is not a regular file")
        os.set_blocking(fd, True)
        data = handle.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise SuiteChainDocumentError(f"{path} is larger than {MAX_DOCUMENT_BYTES} bytes")
    return data


def _summarise(exc: ValidationError) -> str:
    # Locations and messages only: the offending input values are not echoed.
    if exc.error_count() > _MAX_LISTABLE_ERRORS:
        return f"{exc.error_count()} errors, too many to list"
    parts = [
        f"{'.'.join(str(p) for p in err['loc']) or '<document>'}: {err['msg']}"
        for err in exc.errors()[:_MAX_REPORTED_ERRORS]
    ]
    more = exc.error_count() - len(parts)
    return "; ".join(parts) + (f"; and {more} more" if more > 0 else "")


def load_suite_provenance(path: Path) -> SuiteProvenance:
    """Read and validate a suite-provenance JSON document.

    Raises:
        SuiteChainDocumentError: not a readable regular file, over
            :data:`MAX_DOCUMENT_BYTES`, not UTF-8 JSON, a duplicate key, or not
            a valid document (unknown field, bad digest, missing field, ...).
    """
    return provenance_of_bytes(_read_document_bytes(path), str(path))


def provenance_of_bytes(data: bytes, path: str) -> SuiteProvenance:
    """:func:`load_suite_provenance` of a document already read; *path* names it in errors."""
    try:
        raw = json.loads(decode_utf8(data), object_pairs_hook=_refuse_duplicate_keys)
    except UnicodeDecodeError:
        raise SuiteChainDocumentError(f"{path} is not UTF-8") from None
    except json.JSONDecodeError as exc:
        raise SuiteChainDocumentError(
            f"{path} is not JSON (line {exc.lineno}, column {exc.colno})"
        ) from None
    except RecursionError:
        # A few thousand nested brackets fit well inside the size cap; uncaught, this
        # was a traceback whose exit code 1 read as "broken" instead of input error 2.
        raise SuiteChainDocumentError(f"{path} is nested too deeply to read") from None
    if not isinstance(raw, dict):
        raise SuiteChainDocumentError(f"{path} is not a JSON object")
    try:
        return SuiteProvenance.model_validate(raw)
    except ValidationError as exc:
        raise SuiteChainDocumentError(
            f"{path} is not a valid suite-provenance document: {_summarise(exc)}"
        ) from None


def provenance_digest(provenance: SuiteProvenance) -> str:
    """``sha256:`` over the document's canonical JSON (sorted keys, no whitespace)."""
    canonical = json.dumps(
        provenance.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _hash_artifact(root: Path, ref: str) -> str:
    """``sha256:`` of artifact *ref* under *root*; raises what :func:`open_capsule_file` raises."""
    sha = hashlib.sha256()
    with open_capsule_file(root, ref, operation="suite-chain verify") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            sha.update(chunk)
    return "sha256:" + sha.hexdigest()


def _check_artifact(
    root: Path,
    *,
    what: str,
    subject: str,
    ref: str,
    recorded: str,
    altered: FindingKind,
    findings: list[ChainFinding],
    unchecked: list[str],
) -> bool:
    """Re-hash one artifact. True when it was read and hashed (matching or not)."""
    try:
        actual = _hash_artifact(root, ref)
    except FileNotFoundError:
        findings.append(ChainFinding(
            kind=FindingKind.MISSING_ARTIFACT, subject=subject,
            detail=f"{what} {subject}: {ref} does not exist under the artifact root",
        ))
        return False
    except (ValueError, CapsuleEntryError, NotADirectoryError) as exc:
        reason = (
            "is not a relative path inside the artifact root" if isinstance(exc, ValueError)
            else "is a link, a special file, or goes through one"
        )
        findings.append(ChainFinding(
            kind=FindingKind.ARTIFACT_REFUSED, subject=subject,
            detail=f"{what} {subject}: {ref} {reason}; it cannot be bound to its digest",
        ))
        return False
    except OSError as exc:
        unchecked.append(
            f"{what} {subject}: {ref} could not be read "
            f"({exc.strerror or type(exc).__name__}); its digest was not checked"
        )
        return False
    if actual != recorded:
        findings.append(ChainFinding(
            kind=altered, subject=subject,
            detail=f"{what} {subject}: {ref} hashes to {actual}, the suite records {recorded}",
        ))
    return True


def _check_structure(
    provenance: SuiteProvenance,
    findings: list[ChainFinding],
    notes: list[str],
    check: Callable[[], None],
) -> dict[str, SuiteScorer]:
    for label, ids in (
        ("task", [t.task_id for t in provenance.tasks]),
        ("scorer", [s.scorer_id for s in provenance.scorers]),
    ):
        for dup, count in sorted(Counter(ids).items()):
            if count > 1:
                findings.append(ChainFinding(
                    kind=FindingKind.DUPLICATE_ID, subject=dup,
                    detail=f"{label} id {dup} is declared {count} times",
                ))
    by_id: dict[str, SuiteScorer] = {}
    for scorer in provenance.scorers:
        by_id.setdefault(scorer.scorer_id, scorer)
        if scorer.scorer_kind is ScoreSource.JUDGE and scorer.calibration_card_digest is None:
            findings.append(ChainFinding(
                kind=FindingKind.JUDGE_WITHOUT_CALIBRATION, subject=scorer.scorer_id,
                detail=f"judge scorer {scorer.scorer_id} names no calibration_card_digest",
            ))
    used: set[str] = set()
    for task in provenance.tasks:
        for scorer_id in task.scorers:
            check()
            used.add(scorer_id)
            if scorer_id not in by_id:
                findings.append(ChainFinding(
                    kind=FindingKind.MISSING_SCORER, subject=task.task_id,
                    detail=f"task {task.task_id} names scorer {scorer_id}, "
                    "which the suite does not declare",
                ))
    for scorer_id in sorted(set(by_id) - used):
        notes.append(f"scorer {scorer_id} is declared but no task uses it")
    return by_id


def _walk_scores(
    scores: list[Score],
    by_id: dict[str, SuiteScorer],
    used_by_tasks: set[str],
    findings: list[ChainFinding],
    check: Callable[[], None],
) -> None:
    for score in scores:
        check()
        scorer = by_id.get(score.evaluator_id)
        sid = score.score_id
        if scorer is None:
            # The evaluator id is not printed: for a human score it is a person.
            findings.append(ChainFinding(
                kind=FindingKind.UNBOUND_SCORE, subject=sid,
                detail=f"score {sid} ({score.source.value}) names an evaluator "
                "the suite does not declare as a scorer",
            ))
            continue
        if score.source is not scorer.scorer_kind:
            findings.append(ChainFinding(
                kind=FindingKind.SCORE_KIND_MISMATCH, subject=sid,
                detail=f"score {sid} is source={score.source.value} but scorer "
                f"{scorer.scorer_id} is declared {scorer.scorer_kind.value}",
            ))
        elif (
            scorer.scorer_kind is ScoreSource.JUDGE
            and scorer.calibration_card_digest is not None
            and score.eval_card_digest != scorer.calibration_card_digest
        ):
            findings.append(ChainFinding(
                kind=FindingKind.CALIBRATION_MISMATCH, subject=sid,
                detail=f"judge score {sid} was made under eval card {score.eval_card_digest}, "
                f"scorer {scorer.scorer_id} records calibration card "
                f"{scorer.calibration_card_digest}",
            ))
        if scorer.scorer_id not in used_by_tasks:
            findings.append(ChainFinding(
                kind=FindingKind.UNWALKABLE_SCORE, subject=sid,
                detail=f"score {sid} comes from scorer {scorer.scorer_id}, which no task uses",
            ))


def verify_suite_chain(
    provenance: SuiteProvenance,
    *,
    root: Path | None = None,
    scores: list[Score] | None = None,
    check: Callable[[], None] | None = None,
    max_findings: int | None = None,
) -> SuiteChainReport:
    """Walk suite → tasks → scorers (and scores → scorers when *scores* is given).

    *root* is the directory every ``ref`` is relative to; ``None`` leaves the
    digests un-rehashed. *scores* are the capsule's score records; ``None``
    leaves the score binding unwalked. Either makes an otherwise clean chain
    ``incomplete``. Reads only; raises nothing for a broken chain.

    At most *max_findings* (at least 1) are kept. *check* is called for each scorer a
    task names and each score, and may raise to stop.
    """
    look = check or (lambda: None)
    findings: CappedList[ChainFinding] = CappedList(max_findings)
    unchecked: list[str] = []
    notes: list[str] = []
    by_id = _check_structure(provenance, findings, notes, look)
    used_by_tasks = {sid for task in provenance.tasks for sid in task.scorers}

    rehashed = 0
    entries: list[tuple[str, str, str | None, str, FindingKind]] = [
        ("task", t.task_id, t.ref, t.task_digest, FindingKind.ALTERED_TASK)
        for t in provenance.tasks
    ] + [
        ("scorer", s.scorer_id, s.ref, s.scorer_digest, FindingKind.ALTERED_SCORER)
        for s in provenance.scorers
    ]
    if root is None:
        unchecked.append(
            f"no artifact root: none of the {len(entries)} task and scorer digests was re-hashed"
        )
    else:
        for what, subject, ref, recorded, altered in entries:
            if ref is None:
                unchecked.append(f"{what} {subject} has no ref; its digest was not re-hashed")
                continue
            if _check_artifact(
                root, what=what, subject=subject, ref=ref, recorded=recorded,
                altered=altered, findings=findings, unchecked=unchecked,
            ):
                rehashed += 1

    if scores is None:
        unchecked.append("no capsule: no score was walked to its scorer and task")
    elif not scores:
        unchecked.append("the capsule has no scores, so no score was walked to a scorer")
    else:
        _walk_scores(scores, by_id, used_by_tasks, findings, look)
        imported = sum(s.imported for s in scores if s.source is ScoreSource.HUMAN)
        if imported:
            notes.append(imported_human_note(imported))

    if findings:
        verdict = ChainVerdict.BROKEN
    elif unchecked:
        verdict = ChainVerdict.INCOMPLETE
    else:
        verdict = ChainVerdict.INTACT
    return SuiteChainReport(
        suite_id=provenance.suite_id,
        suite_version=provenance.suite_version,
        provenance_digest=provenance_digest(provenance),
        verdict=verdict,
        tasks=len(provenance.tasks),
        scorers=len(provenance.scorers),
        digests_rehashed=rehashed,
        scores_walked=0 if scores is None else len(scores),
        findings=findings,
        unchecked=unchecked,
        notes=notes,
    )
