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

"""Import MLflow human feedback on one trace as capsule scores (experimental).

:func:`import_feedback` reads the trace's assessments and submits each human
feedback through :mod:`novafabric.eval.score_submission`. Nothing is sent to
MLflow beyond that read.

A feedback that was imported before and is now deleted or invalid in MLflow gets a
withdrawal record; one that is valid again is recorded anew. No line is changed.

A reviewer's identity and role, a text value and the rationale are content: by default only
keyed digests of them are kept, and at a payload capture level the text, with
secrets redacted. A score has no rationale field, so the rationale appears only in
the returned receipt.

As in :mod:`novafabric.interop.mlflow_link`, ``MLFLOW_TRACKING_URI`` is not
consulted and ``mlflow`` is an optional import. MLflow does not say that a trace
and a capsule describe the same execution; the caller asserts it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.score_config import ScoreConfigViolation
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.score_submission import (
    CapsuleUnusableError,
    IdempotencyConflictError,
    submit_request,
)
from novafabric.eval.score_submission import ScoreSubmissionRequest as Request
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType
from novafabric.interop.mlflow_link import (
    _ID_RE,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
)
from novafabric.replay._result_content import ResultContent, resolve_result_content

_log = logging.getLogger(__name__)

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
_MAX_NAME_CHARS = 128
_MAX_TEXT_CHARS = 4000
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

ItemStatus = Literal[
    "imported",
    "already_imported",
    "conflict",
    "rejected",
    "digest_unavailable",
    "skipped_not_human",
    "skipped_unsupported_value",
    "skipped_overridden",
    "skipped_no_id",
    "withdrawn",
    "reinstated",
]


class TraceClient(Protocol):
    """The ``mlflow.tracking.MlflowClient`` method used here."""

    def get_trace(self, trace_id: str) -> Any: ...


class FeedbackItem(BaseModel):
    """What happened to one assessment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ItemStatus
    assessment_id: str | None = None
    score_id: str | None = None
    #: The redacted text, only at a payload capture level.
    rationale: str | None = None
    #: ``hmac-sha256:<key id>:<digest>``, only when the text is withheld.
    rationale_digest: str | None = None


class FeedbackImportReceipt(BaseModel):
    """The result of one import."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    mlflow_trace_id: str
    #: The score subject: the capsule's digest without its score and comment logs.
    subject: str
    items: tuple[FeedbackItem, ...]


class _ImportedScore(Request):
    """The request with the fields only an importer sets; not part of the public API."""

    reviewer_role: str | None = None
    external_ref: str | None = None
    withdrawn: Literal[True] | None = None


def _content(policy: ResultContent, text: str, field: str) -> str | None:
    """*text* redacted, or its keyed digest; None when no digest can be made."""
    if policy.keep:
        return redact_secrets_in_text(text)[:_MAX_TEXT_CHARS]
    block, _ = policy.digest(text, f"interop.mlflow_feedback.{field}.v1")
    if block is None:
        return None
    return f"{block['alg']}:{block['key_id']}:{block['digest']}"


def _stable_id(*parts: str) -> str:
    """A stable ULID-shaped id, so importing the same thing again adds nothing."""
    seed = json.dumps(parts).encode()
    number = int.from_bytes(hashlib.sha256(seed).digest()[:16], "big")
    return "".join(_CROCKFORD[(number >> shift) & 31] for shift in range(125, -1, -5))


def _latest(log: list[Score], score_id: str) -> Score | None:
    """The last record in the chain of corrections that starts at *score_id*."""
    found = next((s for s in log if s.score_id == score_id), None)
    seen: set[str] = set()
    while found is not None and found.score_id not in seen:
        seen.add(found.score_id)
        later = [s for s in log if s.supersedes == found.score_id]
        if not later:
            break
        found = later[-1]
    return found


def _is_human_feedback(assessment: Any) -> bool:
    source = getattr(assessment, "source", None)
    return (
        getattr(assessment, "feedback", None) is not None
        and str(getattr(source, "source_type", "")) == "HUMAN"
    )


def _score_value(
    policy: ResultContent, raw: Any
) -> tuple[bool | float | str, ScoreValueType] | ItemStatus:
    if isinstance(raw, bool):
        return raw, ScoreValueType.BOOLEAN
    if isinstance(raw, (int, float)):
        try:
            number = float(raw)
        except OverflowError:
            return "skipped_unsupported_value"
        if not math.isfinite(number):
            return "skipped_unsupported_value"
        return number, ScoreValueType.NUMERIC
    if isinstance(raw, str):
        text = _content(policy, raw, "value")
        return "digest_unavailable" if text is None else (text, ScoreValueType.CATEGORICAL)
    return "skipped_unsupported_value"


def import_feedback(
    capsule_dir: str | Path,
    mlflow_trace_id: str,
    *,
    tracking_uri: str | None = None,
    client: TraceClient | None = None,
    db_path: Path | None = None,
    role_key: str = "reviewer_role",
) -> FeedbackImportReceipt:
    """Append the trace's human feedback to the capsule's scores; see the module docstring.

    Importing again adds nothing. A value or role that changed under the same
    assessment id is a ``conflict``; an MLflow override supersedes the score it
    overrides. MLflow has no reviewer role field: it is read from the
    assessment's metadata entry *role_key*, when there is one.

    Raises:
        MlflowLinkError: bad trace id, no destination, ``mlflow`` not installed
            or an unreadable trace.
        ScoreSubmissionError: the capsule cannot take a score.
    """
    if not _ID_RE.fullmatch(mlflow_trace_id):
        raise MlflowLinkError(f"not an MLflow trace id: {mlflow_trace_id[:64]!r}")
    if client is None:
        if tracking_uri is None:
            raise MlflowLinkError("import_feedback needs a client or a tracking_uri")
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    assert client is not None
    try:
        assessments = sorted(
            client.get_trace(mlflow_trace_id).info.assessments,
            key=lambda a: a.create_time_ms or 0,
        )
    except Exception as exc:  # noqa: BLE001 — third-party client
        # The exception text can hold the tracking URI with its credentials.
        _log.warning("mlflow_get_trace_failed", extra={"error_type": type(exc).__name__})
        raise MlflowLinkError(f"cannot read the trace: {type(exc).__name__}") from None

    policy = resolve_result_content()
    _capsule_identity(Path(capsule_dir))  # refuses a missing or broken capsule early
    subject = annotation_subject_digest(capsule_dir)
    # An overridden original is still imported when a human override will supersede it.
    overridden = {a.overrides for a in assessments if _is_human_feedback(a)}
    recorded: dict[str, str] = {}  # assessment id -> score id
    try:
        log = capsule_scores(capsule_dir)
    except (ValueError, OSError) as exc:
        raise CapsuleUnusableError(
            f"the scores cannot be read; nothing was written: {type(exc).__name__}"
        ) from exc
    prefix = f"mlflow:{mlflow_trace_id}/"

    def append(request: _ImportedScore) -> tuple[ItemStatus, Score | None]:
        try:
            result = submit_request(capsule_dir, request, db_path=db_path)
        except IdempotencyConflictError:
            return "conflict", None
        except ScoreConfigViolation:
            return "rejected", None
        if result.idempotent_replay:
            return "already_imported", result.score
        log.append(result.score)
        return "imported", result.score

    def copy_of(score: Score, *, supersedes: str, withdraw: bool) -> _ImportedScore:
        """A new record repeating *score* that withdraws or reinstates it."""
        fields = score.model_dump(exclude={"score_id", "supersedes", "withdrawn", "created_at"})
        kind = "mlflow-withdrawn" if withdraw else "mlflow-reinstated"
        return _ImportedScore(
            **fields,
            score_id=_stable_id(kind, supersedes),
            supersedes=supersedes,
            withdrawn=True if withdraw else None,
            created_at=None if withdraw else score.created_at,
        )

    def one(assessment: Any) -> FeedbackItem:
        raw_id = getattr(assessment, "assessment_id", None)
        if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id):
            return FeedbackItem(status="skipped_no_id")

        def skipped(status: ItemStatus) -> FeedbackItem:
            return FeedbackItem(status=status, assessment_id=raw_id)

        if not _is_human_feedback(assessment):
            return skipped("skipped_not_human")
        if assessment.valid is False and raw_id not in overridden:
            return skipped("skipped_overridden")
        if assessment.feedback.error is not None:
            return skipped("skipped_unsupported_value")
        value = _score_value(policy, assessment.feedback.value)
        if isinstance(value, str):
            return skipped(value)
        reviewer = _content(policy, str(assessment.source.source_id or "unknown"), "identity")
        if reviewer is None:
            return skipped("digest_unavailable")
        role = (getattr(assessment, "metadata", None) or {}).get(role_key)
        if role:
            role = _content(policy, str(role), "role")
            if role is None:
                return skipped("digest_unavailable")
        name = redact_secrets_in_text(str(assessment.name or "feedback"))[:_MAX_NAME_CHARS]
        card = json.dumps(["mlflow", "HUMAN", name]).encode()
        score_id = _stable_id("mlflow", subject, mlflow_trace_id, raw_id)
        prior = next((s for s in log if s.score_id == score_id), None)
        overrides = recorded.get(assessment.overrides or "")
        if prior is not None:
            supersedes = prior.supersedes  # the same body as when it was recorded
        else:
            latest = None if overrides is None else _latest(log, overrides)
            supersedes = None if latest is None else latest.score_id
        created = assessment.create_time_ms
        request = _ImportedScore(
            name=name,
            value=value[0],
            value_type=value[1],
            source=ScoreSource.HUMAN,
            evaluator_id=f"mlflow:human:{reviewer}",
            subject=subject,
            subject_kind="capsule",
            eval_card_digest=f"sha256:{hashlib.sha256(card).hexdigest()}",
            score_id=score_id,
            supersedes=supersedes,
            reviewer_role=role or None,
            external_ref=f"{prefix}{raw_id}",
            created_at=None
            if created is None
            else datetime.fromtimestamp(created / 1000, timezone.utc).isoformat(),
        )
        status, stored = append(request)
        if stored is None:
            return skipped(status)
        recorded[raw_id] = score_id
        text = assessment.rationale
        kept = _content(policy, text, "rationale") if text else None
        return FeedbackItem(
            status=status,
            assessment_id=raw_id,
            score_id=score_id,
            rationale=kept if policy.keep else None,
            rationale_digest=None if policy.keep else kept,
        )

    items = [one(a) for a in assessments]

    # What MLflow still stands by: deleted and invalidated feedback is not in it.
    live = {
        f"{prefix}{getattr(a, 'assessment_id', None)}"
        for a in assessments
        if _is_human_feedback(a) and a.valid is not False
    }
    superseded = {s.supersedes for s in log}
    for score in list(log):
        ref = score.external_ref
        if ref is None or not ref.startswith(prefix) or ref in live:
            continue
        if score.withdrawn or score.score_id in superseded:
            continue
        status, stored = append(copy_of(score, supersedes=score.score_id, withdraw=True))
        items.append(
            FeedbackItem(
                status="withdrawn" if stored is not None else status,
                assessment_id=ref.removeprefix(prefix),
                score_id=None if stored is None else stored.score_id,
            )
        )

    # Valid again after a withdrawal (an override was deleted): record it anew.
    for index, item in enumerate(items):
        if item.status != "already_imported" or f"{prefix}{item.assessment_id}" not in live:
            continue
        assert item.score_id is not None
        original = next(s for s in log if s.score_id == item.score_id)
        latest = _latest(log, item.score_id)
        if latest is None or not latest.withdrawn:
            continue
        status, stored = append(copy_of(original, supersedes=latest.score_id, withdraw=False))
        items[index] = item.model_copy(
            update={
                "status": "reinstated" if stored is not None else status,
                "score_id": item.score_id if stored is None else stored.score_id,
            }
        )

    return FeedbackImportReceipt(
        mlflow_trace_id=mlflow_trace_id, subject=subject, items=tuple(items)
    )
