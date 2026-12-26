"""Offline mapping of an exported Langfuse score file onto :class:`Score`.

Reads a file the user already has. There is no client, credential or network
call here. Only :func:`import_langfuse_scores` writes: it appends mapped records
to the scores of one capsule, through :mod:`novafabric.eval.score_submission`.

A Langfuse score names no subject digest, evaluator identity or eval card, all of
which :class:`Score` requires. They come only from the caller's bindings: a
record without one is reported as unmapped, never filled in. Comments, metadata,
author ids and text scores are not kept; a categorical label is kept only when
the caller declared it, because Langfuse accepts any string there.

The ``score_id`` depends only on the subject and the Langfuse id, so the same
score imported again is the same record.
"""

from __future__ import annotations

import functools
import json
import math
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Mapping

from novafabric._decode_error import without_document
from novafabric.eval.score_config import ScoreConfigViolation
from novafabric.eval.score_submission import (
    IdempotencyConflictError,
    SeenScores,
    SubjectNotFoundError,
    submission_turn,
    submit_request,
)
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType
from novafabric.interop.mlflow_feedback import _ImportedScore, _stable_id
from novafabric.otel.content_bridge import redact_text

MAX_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 10_000

_SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")
# What a report may quote from the file: identifier-shaped, so no prose gets out.
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")

_LANGFUSE_SOURCES = ("ANNOTATION", "API", "EVAL")
# Fields whose content reaches the mapped record; every other one is reported.
_CARRIED = frozenset(
    {"id", "name", "source", "dataType", "value", "stringValue", "timestamp",
     "observationId", "subject"}
)


class LangfuseScoreImportError(ValueError):
    """The file or the caller's bindings cannot be used at all."""


@dataclass(frozen=True)
class EvaluatorBinding:
    """Who produced the scores of one ``(name, Langfuse source)`` pair.

    ``source`` is needed for ``API`` and ``EVAL`` scores, which do not say what
    kind of evaluator ran. ``categories`` lists the labels that may be kept.
    """

    evaluator_id: str
    eval_card_digest: str
    source: ScoreSource | None = None
    categories: frozenset[str] = frozenset()


@dataclass(frozen=True)
class MappedScore:
    """A ``Score`` plus where it came from. ``not_carried`` holds field names only."""

    score: Score
    langfuse_id: str
    target_kind: str
    target_id: str
    not_carried: tuple[str, ...]


@dataclass(frozen=True)
class UnmappedScore:
    """A record that was not mapped. ``reason`` is a fixed code."""

    index: int
    langfuse_id: str | None
    reason: str


@dataclass(frozen=True)
class LangfuseScoreResult:
    mapped: tuple[MappedScore, ...]
    unmapped: tuple[UnmappedScore, ...]
    #: The file is one page of an API listing that says more pages exist.
    more_pages: bool
    #: The one Langfuse project the mapped records may come from: the caller's, else
    #: the one the file names. None when neither names one.
    project_id: str | None = None


ImportStatus = Literal[
    "imported", "already_imported", "conflict", "rejected", "subject_not_in_capsule"
]


@dataclass(frozen=True)
class ImportedScore:
    """What happened to one mapped record. ``score_id`` is None when it was not written."""

    langfuse_id: str
    status: ImportStatus
    score_id: str | None
    #: Importing does not check that the evaluation ran or was right.
    grade: Literal["imported_unverified"] = "imported_unverified"


class _Unmappable(Exception):
    pass


def read_langfuse_scores(
    path: str | Path,
    *,
    subjects: Mapping[tuple[str, str], str],
    evaluators: Mapping[tuple[str, str], EvaluatorBinding],
    project_id: str | None = None,
    max_bytes: int = MAX_BYTES,
) -> LangfuseScoreResult:
    """:func:`map_langfuse_scores` over a regular file of at most *max_bytes*."""
    return map_langfuse_scores(
        _read_file(path, max_bytes),
        subjects=subjects,
        evaluators=evaluators,
        project_id=project_id,
    )


def _read_file(path: str | Path, max_bytes: int) -> bytes:
    try:
        # O_NONBLOCK so that a FIFO is refused below instead of blocking here.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise LangfuseScoreImportError("score file is not a regular file")
            data = fh.read(max_bytes + 1)
    except OSError as exc:
        raise LangfuseScoreImportError(f"cannot read score file: {exc.strerror}") from exc
    if len(data) > max_bytes:
        raise LangfuseScoreImportError(f"score file is larger than {max_bytes} bytes")
    return data


def map_langfuse_scores(
    data: bytes,
    *,
    subjects: Mapping[tuple[str, str], str],
    evaluators: Mapping[tuple[str, str], EvaluatorBinding],
    project_id: str | None = None,
) -> LangfuseScoreResult:
    """Map the score records in *data*: a JSON array, an API page, or JSON Lines.

    *subjects* maps ``("observation" | "trace", Langfuse id)`` to the ``sha256:``
    digest of the span or capsule the caller says it is. *evaluators* maps
    ``(score name, Langfuse source)`` to an :class:`EvaluatorBinding`.

    Trace and score ids are unique within one Langfuse project only: a run exported
    to two projects has the same trace id in both. With *project_id*, a record of
    another project, or one that names none, is not mapped. Without it, a file that
    names more than one project is refused.

    Raises :class:`LangfuseScoreImportError` when the whole input is unusable.
    """
    _check_bindings(subjects, evaluators)
    records, more_pages = _parse(data)
    stated = _stated_projects(records)
    if project_id is None and len(stated) > 1:
        raise LangfuseScoreImportError(
            "the scores are of more than one Langfuse project; name yours with project_id"
        )

    first: dict[str, dict[str, Any]] = {}
    conflicting: set[str] = set()
    for record in records:
        if project_id is not None and record.get("projectId") != project_id:
            continue  # its score ids are another project's
        key = record.get("id")
        if isinstance(key, str) and first.setdefault(key, record) != record:
            conflicting.add(key)

    mapped: list[MappedScore] = []
    unmapped: list[UnmappedScore] = []
    seen: set[str] = set()
    for index, record in enumerate(records):
        raw_id = record.get("id")
        safe_id = raw_id if _is_token(raw_id) and _is_no_secret(raw_id) else None
        try:
            if project_id is not None and record.get("projectId") != project_id:
                raise _Unmappable(
                    "project_not_stated" if record.get("projectId") is None else "other_project"
                )
            if safe_id is None:
                raise _Unmappable(
                    "id_looks_like_a_secret" if _is_token(raw_id) else "invalid_id"
                )
            if safe_id in conflicting:
                raise _Unmappable("conflicting_duplicate_id")
            if safe_id in seen:
                continue
            seen.add(safe_id)
            mapped.append(_map_one(record, safe_id, subjects, evaluators))
        except _Unmappable as exc:
            unmapped.append(UnmappedScore(index, safe_id, str(exc)))
    # A project id is only compared and hashed above; the file's own is quoted if it is safe to.
    named = project_id or next((p for p in stated if _is_token(p) and _is_no_secret(p)), None)
    return LangfuseScoreResult(tuple(mapped), tuple(unmapped), more_pages, named)


def import_langfuse_scores(
    capsule_dir: str | Path,
    result: LangfuseScoreResult,
    *,
    db_path: Path | None = None,
) -> tuple[ImportedScore, ...]:
    """Append the mapped records to the scores of the capsule; again adds nothing.

    A Langfuse id already imported with another value or evaluator is a
    ``conflict`` and is not written: a file does not say which one is newer. One
    whose subject is not in this capsule is skipped, because a file can hold the
    scores of many. *db_path* is the registry with the score configs; a value they
    do not allow is ``rejected``. A score missing from the file changes nothing.

    Writers of one capsule's scores take turns, so that two imports of the same file do not
    add a score twice; see :func:`~novafabric.eval.score_store.score_turn` for where not.

    Raises ``novafabric.scores.ScoreSubmissionError`` when the capsule cannot take
    a score. Records before it are kept, and importing again skips them.
    """
    items: list[ImportedScore] = []
    with submission_turn(capsule_dir):
        seen = SeenScores(capsule_dir)
        for item in result.mapped:
            request = _ImportedScore(**item.score.model_dump())
            status: ImportStatus
            try:
                submitted = submit_request(capsule_dir, request, db_path=db_path, seen=seen)
            except IdempotencyConflictError:
                status = "conflict"
            except ScoreConfigViolation:
                status = "rejected"
            except SubjectNotFoundError:
                status = "subject_not_in_capsule"
            else:
                status = "already_imported" if submitted.idempotent_replay else "imported"
            written = status in ("imported", "already_imported")
            items.append(
                ImportedScore(item.langfuse_id, status, item.score.score_id if written else None)
            )
    return tuple(items)


def _check_bindings(
    subjects: Mapping[tuple[str, str], str],
    evaluators: Mapping[tuple[str, str], EvaluatorBinding],
) -> None:
    for (kind, _), digest in subjects.items():
        if kind not in ("observation", "trace") or not _SHA256_RE.fullmatch(digest):
            raise LangfuseScoreImportError("a subject binding is not observation/trace -> sha256")
    for (name, source), binding in evaluators.items():
        if (
            not name
            or source not in _LANGFUSE_SOURCES
            or not binding.evaluator_id
            or not _SHA256_RE.fullmatch(binding.eval_card_digest)
        ):
            raise LangfuseScoreImportError("an evaluator binding is incomplete or malformed")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _refuse_constant(_: str) -> None:
    raise ValueError("non-finite number")


def _loads(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_refuse_constant)


def _parse(data: bytes) -> tuple[list[dict[str, Any]], bool]:
    if len(data) > MAX_BYTES:
        raise LangfuseScoreImportError(f"score input is larger than {MAX_BYTES} bytes")
    more_pages = False
    try:
        text = data.decode("utf-8-sig")
        try:
            document = _loads(text)
        except json.JSONDecodeError:
            # JSON Lines. Split on "\n" only: U+2028 may appear inside a string.
            document = [_loads(line) for line in text.split("\n") if line.strip()]
        if isinstance(document, dict) and isinstance(document.get("data"), list):
            more_pages = _says_more(document.get("meta"))
            document = document["data"]
        elif isinstance(document, dict):
            document = [document]
    except (ValueError, RecursionError) as exc:
        # Not the decoder's message: it can quote the file.
        raise LangfuseScoreImportError(
            "score input is not usable JSON or JSON Lines"
        ) from without_document(exc)
    if not isinstance(document, list) or not all(isinstance(r, dict) for r in document):
        raise LangfuseScoreImportError("score input is not a list of score objects")
    if len(document) > MAX_RECORDS:
        raise LangfuseScoreImportError(f"score input has more than {MAX_RECORDS} records")
    return document, more_pages


def _says_more(meta: Any) -> bool:
    if not isinstance(meta, dict):
        return False
    if meta.get("cursor"):  # v3 listing
        return True
    page, total = meta.get("page"), meta.get("totalPages")  # v2 listing
    return isinstance(page, int) and isinstance(total, int) and page < total


def _is_token(value: Any) -> bool:
    return isinstance(value, str) and _TOKEN_RE.fullmatch(value) is not None


@functools.lru_cache(maxsize=256)  # the field names are the same in every record
def _is_no_secret(token: str) -> bool:
    """A key is identifier-shaped too, and whoever creates a score chooses its id."""
    return redact_text(token) == token


def _stated_projects(records: list[dict[str, Any]]) -> list[Any]:
    """The distinct ``projectId`` values; not a set, since a value may be any JSON."""
    stated: list[Any] = []
    for record in records:
        value = record.get("projectId")
        if value is not None and value not in stated:
            stated.append(value)
            if len(stated) > 1:
                break
    return stated


def _target(record: dict[str, Any]) -> tuple[str, str]:
    """The one trace or observation the record names; anything else is refused."""
    flat = {
        k: record[k]
        for k in ("traceId", "observationId", "sessionId", "datasetRunId")
        if record.get(k) is not None
    }
    subject = record.get("subject")
    if subject is not None:
        if flat or not isinstance(subject, dict):
            raise _Unmappable("ambiguous_target")
        kind, target = subject.get("kind"), subject.get("id")
        if kind not in ("observation", "trace"):
            raise _Unmappable("unsupported_target")
    elif "sessionId" in flat or "datasetRunId" in flat:
        raise _Unmappable("unsupported_target")
    elif "observationId" in flat:
        kind, target = "observation", flat["observationId"]
    else:
        kind, target = "trace", flat.get("traceId")
    if not isinstance(target, str) or not target:
        raise _Unmappable("no_target")
    return kind, target


def _value(
    record: dict[str, Any], binding: EvaluatorBinding
) -> tuple[bool | float | str, ScoreValueType]:
    data_type, value = record.get("dataType"), record.get("value")
    label = record.get("stringValue")
    if data_type == "NUMERIC":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                number = float(value)
            except OverflowError:
                raise _Unmappable("invalid_value") from None
            if math.isfinite(number):
                return number, ScoreValueType.NUMERIC
    elif data_type == "BOOLEAN":
        # v3 writes a JSON boolean; v2 writes 1/0 with "True"/"False".
        if isinstance(value, (bool, int, float)) and value in (0, 1):
            if label is None or label == str(bool(value)):
                return bool(value), ScoreValueType.BOOLEAN
    elif data_type == "CATEGORICAL":
        # v3 writes the label as the value; v2 writes it as stringValue.
        category = value if isinstance(value, str) else label
        if isinstance(category, str):
            if category not in binding.categories:
                raise _Unmappable("category_not_declared")
            return category, ScoreValueType.CATEGORICAL
    elif data_type in ("TEXT", "CORRECTION"):
        raise _Unmappable("free_text_data_type")
    else:
        raise _Unmappable("unknown_data_type")
    raise _Unmappable("invalid_value")


def _created_at(value: Any) -> str:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
        else:
            if parsed.tzinfo is not None:
                return parsed.isoformat()
    raise _Unmappable("invalid_timestamp")


def _map_one(
    record: dict[str, Any],
    langfuse_id: str,
    subjects: Mapping[tuple[str, str], str],
    evaluators: Mapping[tuple[str, str], EvaluatorBinding],
) -> MappedScore:
    kind, target = _target(record)
    name, source = record.get("name"), record.get("source")
    if source not in _LANGFUSE_SOURCES:
        raise _Unmappable("unknown_source")
    if not isinstance(name, str) or (binding := evaluators.get((name, source))) is None:
        raise _Unmappable("evaluator_not_bound")
    subject = subjects.get((kind, target))
    if subject is None:
        # No fall back from an observation to its trace: that is another subject.
        raise _Unmappable("subject_not_bound")

    score_source = binding.source
    if source == "ANNOTATION":
        if score_source not in (None, ScoreSource.HUMAN):
            raise _Unmappable("source_conflict")
        score_source = ScoreSource.HUMAN
    elif score_source is None:
        raise _Unmappable("source_not_declared")
    elif source == "EVAL" and score_source is ScoreSource.HUMAN:
        raise _Unmappable("source_conflict")

    value, value_type = _value(record, binding)
    score = Score(
        # Hashed, never quoted: score ids are unique within one project only.
        score_id=_stable_id(
            "langfuse", json.dumps(record.get("projectId")), subject, langfuse_id
        ),
        external_ref=f"langfuse:{langfuse_id}",
        subject=subject,
        subject_kind="span" if kind == "observation" else "capsule",
        name=name,
        value=value,
        value_type=value_type,
        source=score_source,
        evaluator_id=binding.evaluator_id,
        eval_card_digest=binding.eval_card_digest,
        created_at=_created_at(record.get("timestamp")),
    )
    carried = _CARRIED | ({"traceId"} if kind == "trace" else set())
    not_carried = {
        key if _is_token(key) and _is_no_secret(key) else "<unreportable>"
        for key, item in record.items()
        if key not in carried and item is not None
    }
    # v2 writes a category's number beside its label; a Score holds one value.
    if value_type is ScoreValueType.CATEGORICAL and not isinstance(record.get("value"), str):
        if record.get("value") is not None:
            not_carried.add("value")
    return MappedScore(score, langfuse_id, kind, target, tuple(sorted(not_carried)))
