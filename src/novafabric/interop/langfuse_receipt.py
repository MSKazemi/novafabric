"""A detached, offline-checkable receipt of the Langfuse scores of one capsule (experimental).

:func:`build_langfuse_receipt` maps an exported score file as
:mod:`novafabric.interop.langfuse_scores` does and states, for each mapped score, how the
capsule's score log holds it, with the digest of that record. The receipt also names the
capsule digest and the digest of the file. :func:`check_langfuse_receipt` compares it with the
capsule again, with no Langfuse.

The receipt is not a second score store: each entry holds a ``score-v1`` record. It is
returned, never written, so nothing is added to a capsule. It is unsigned, so it is as
trustworthy as the place it is kept. It shows what was imported and whether that changed,
not that an evaluation ran or was right: hence the grade ``imported_unverified``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, field_serializer

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.score_store import broken_seal_message, capsule_scores
from novafabric.eval.score_submission import _body_key
from novafabric.eval.scores import Score
from novafabric.interop.langfuse_scores import (
    MAX_BYTES,
    EvaluatorBinding,
    _read_file,
    map_langfuse_scores,
)

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"

#: recorded: the log holds this record and nothing corrects it. differs: the log holds another
#: record under this id. missing: the log has no record of it. superseded: a later record
#: corrects or withdraws it. ambiguous: the log holds different records under this id.
ScoreStatus = Literal["recorded", "differs", "missing", "superseded", "ambiguous"]


class LangfuseReceiptError(ValueError):
    """The capsule or its score log cannot be read, or its seal does not verify."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReceiptScore(_Frozen):
    """One mapped score. ``score`` is the log's record when the log holds it as mapped."""

    status: ScoreStatus
    score_digest: str
    score: Score

    @field_serializer("score")
    def _score_v1(self, score: Score) -> dict[str, object]:
        return score.model_dump(mode="json", exclude_none=True)  # as a log line writes it


class ReceiptUnmapped(_Frozen):
    """A record of the file that is no score here. ``reason`` is a fixed code."""

    index: int
    langfuse_id: str | None
    reason: str


class LangfuseEvalReceipt(_Frozen):
    """See ``schemas/langfuse-eval-receipt-v0.schema.json``."""

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    grade: Literal["imported_unverified"] = "imported_unverified"
    capsule_run_id: str
    capsule_digest: str
    source_digest: str
    project_id: str | None
    more_pages: bool
    scores: tuple[ReceiptScore, ...]
    unmapped: tuple[ReceiptUnmapped, ...]


@dataclass(frozen=True)
class LangfuseReceiptCheck:
    """``changed`` holds the score ids whose record or status is not what the receipt states.

    ``all_recorded`` is true when the receipt states at least one score and every one is
    ``recorded``. Unchanged alone is not enough for ``ok``: a receipt made before the
    import stays unchanged, and nothing in it was ever recorded.
    """

    capsule_matches: bool
    source_matches: bool | None  # None: no file was given
    changed: tuple[str, ...]
    all_recorded: bool

    @property
    def ok(self) -> bool:
        return (
            self.capsule_matches
            and self.source_matches is not False
            and not self.changed
            and self.all_recorded
        )


def score_digest(score: Score) -> str:
    """``sha256:`` over the record as JSON with sorted keys, no spaces and no null fields."""
    body = score.model_dump(mode="json", exclude_none=True)
    return _sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _capsule(capsule_dir: Path) -> tuple[str, str, list[Score]]:
    """``(run id, digest, score log)`` of a capsule whose seal, if any, verifies."""
    if broken := broken_seal_message(capsule_dir):
        raise LangfuseReceiptError(broken)
    try:
        manifest = read_capsule_manifest(capsule_dir, operation="langfuse-receipt")
        if manifest is None:
            raise LangfuseReceiptError(f"{capsule_dir} is not a capsule: no manifest")
        digest = annotation_subject_digest(capsule_dir)
        log = capsule_scores(capsule_dir)
    except LangfuseReceiptError:
        raise
    # ValueError: a bad manifest, or a score log that is linked or holds a bad line.
    except (OSError, CapsuleEntryError, ValueError) as exc:
        raise LangfuseReceiptError(f"cannot read capsule {capsule_dir}: {exc}") from exc
    return str(manifest.data.get("run_id")), digest, log


def _status(score: Score, log: list[Score]) -> ScoreStatus:
    held = {score_digest(s) for s in log if s.score_id == score.score_id}
    if not held:
        return "missing"
    if len(held) > 1:
        return "ambiguous"
    if held != {score_digest(score)}:
        return "differs"
    if any(s.supersedes == score.score_id for s in log):
        return "superseded"
    return "recorded"


def build_langfuse_receipt(
    capsule_dir: str | Path,
    path: str | Path,
    *,
    subjects: Mapping[tuple[str, str], str],
    evaluators: Mapping[tuple[str, str], EvaluatorBinding],
    project_id: str | None = None,
) -> LangfuseEvalReceipt:
    """The receipt of the score file at *path* against *capsule_dir*. Writes nothing.

    The arguments are those of :func:`~novafabric.interop.langfuse_scores.read_langfuse_scores`.
    Import first: a score that is not in the log is ``missing``.

    Raises :class:`LangfuseReceiptError` for the capsule and
    ``LangfuseScoreImportError`` for the file.
    """
    data = _read_file(path, MAX_BYTES)
    result = map_langfuse_scores(
        data, subjects=subjects, evaluators=evaluators, project_id=project_id
    )
    run_id, digest, log = _capsule(Path(capsule_dir))
    entries = []
    for item in result.mapped:
        score = item.score
        held = next((s for s in log if s.score_id == score.score_id), None)
        # The log's own record where it says the same: an import again keeps the first time.
        if held is not None and _body_key(held) == _body_key(score):
            score = held
        entries.append(
            ReceiptScore(
                status=_status(score, log), score_digest=score_digest(score), score=score
            )
        )
    return LangfuseEvalReceipt(
        capsule_run_id=run_id,
        capsule_digest=digest,
        source_digest=_sha256(data),
        project_id=result.project_id,
        more_pages=result.more_pages,
        scores=tuple(entries),
        unmapped=tuple(
            ReceiptUnmapped(index=u.index, langfuse_id=u.langfuse_id, reason=u.reason)
            for u in result.unmapped
        ),
    )


def check_langfuse_receipt(
    receipt: LangfuseEvalReceipt,
    capsule_dir: str | Path,
    path: str | Path | None = None,
) -> LangfuseReceiptCheck:
    """Compare *receipt* with the capsule and, if *path* is given, with the score file.

    The receipt is unsigned: a score left out of it is not noticed here.

    Raises :class:`LangfuseReceiptError` for the capsule and
    ``LangfuseScoreImportError`` for the file.
    """
    run_id, digest, log = _capsule(Path(capsule_dir))
    return LangfuseReceiptCheck(
        capsule_matches=(run_id, digest) == (receipt.capsule_run_id, receipt.capsule_digest),
        source_matches=None
        if path is None
        else _sha256(_read_file(path, MAX_BYTES)) == receipt.source_digest,
        changed=tuple(
            entry.score.score_id
            for entry in receipt.scores
            if entry.score_digest != score_digest(entry.score)
            or _status(entry.score, log) != entry.status
        ),
        all_recorded=bool(receipt.scores)
        and all(entry.status == "recorded" for entry in receipt.scores),
    )
