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

"""Import the feedback on one MLflow trace as capsule scores (experimental).

:func:`import_feedback` reads the trace's assessments and submits each feedback of
the wanted sources, by default humans only, through
:mod:`novafabric.eval.score_submission`. Nothing is sent to MLflow beyond that read.
Who made it is what MLflow says; any writer to the server can claim to be a human.

MLflow changes an assessment in place, under the same id. A feedback imported before
whose value or role changed gets a record that supersedes the last one. One that is now
deleted, invalid or no longer a score gets a withdrawal record; one that is valid again
is recorded anew. No line is changed.

:func:`reviewer_role_matches` checks a role against a recorded one.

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
from collections.abc import Collection
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from novafabric.capture.content_digest import DigestKeyUnavailableError, load_digest_key
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.score_config import ScoreConfigViolation
from novafabric.eval.score_submission import (
    CapsuleUnusableError,
    IdempotencyConflictError,
    SeenScores,
    submission_turn,
    submit_request,
)
from novafabric.eval.score_submission import ScoreSubmissionRequest as Request
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType
from novafabric.interop.mlflow_link import (
    _ID_RE,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _quiet_mlflow,
    _refuse_databricks,
)
from novafabric.replay._result_content import ResultContent, resolve_result_content

_log = logging.getLogger(__name__)

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
_MAX_NAME_CHARS = 128
_MAX_TEXT_CHARS = 4000
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_SOURCES = {
    "HUMAN": ScoreSource.HUMAN,
    "LLM_JUDGE": ScoreSource.JUDGE,
    "CODE": ScoreSource.CODE,
}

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
    "revised",
]
FeedbackSource = Literal["human", "judge", "code"]
_HUMAN_ONLY: tuple[FeedbackSource, ...] = ("human",)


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


def reviewer_role_matches(score: Score, role: str) -> bool | None:
    """Whether *role* is the reviewer role recorded on an imported MLflow score.

    No name is needed or shown. True means only that MLflow stated this role when it
    was imported; nothing shows that the reviewer held it. None when that cannot be
    known: the score is not from MLflow or records no role, or its digest was made with
    a key that is not this installation's. No key is created to answer.
    """
    recorded = score.reviewer_role
    if recorded is None or not (score.external_ref or "").startswith("mlflow:"):
        return None
    if not recorded.startswith("hmac-sha256:"):  # kept as text
        return recorded == redact_secrets_in_text(role)[:_MAX_TEXT_CHARS]
    try:
        load_digest_key()
    except DigestKeyUnavailableError:
        return None
    claimed = _content(ResultContent(keep=False), role, "role")
    return None if claimed is None else _same(recorded, claimed)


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


def _last_of(log: list[Score], request: _ImportedScore) -> Score:
    """The last value recorded for the assessment that *request* was made from."""
    own = (request.external_ref, request.score_id)
    mine = (s for s in log if own[0] == s.external_ref or own[1] == s.score_id)
    return [s for s in mine if not s.withdrawn][-1]


def _claimed_by(assessment: Any) -> ScoreSource | None:
    """Who made this feedback, as MLflow states it; None when it is not feedback."""
    if getattr(assessment, "feedback", None) is None:
        return None
    source = getattr(assessment, "source", None)
    return _SOURCES.get(str(getattr(source, "source_type", "")))


def _same(old: object, new: object) -> bool | None:
    """Whether two recorded values are equal; None when that cannot be known.

    Digests made with different keys, or a digest and a text, say nothing about each other.
    """
    if old == new:
        return True
    if isinstance(old, str) and isinstance(new, str):
        kinds = [v.rpartition(":")[0] if v.startswith("hmac-sha256:") else "" for v in (old, new)]
        if kinds[0] != kinds[1]:
            return None
    return False


def _is_a_score(feedback: Any) -> bool:
    """A boolean, a finite number or a text; not an error, a list or nothing."""
    raw = feedback.value
    if feedback.error is not None:
        return False
    if isinstance(raw, (bool, str)):
        return True
    try:
        return isinstance(raw, (int, float)) and math.isfinite(float(raw))
    except OverflowError:
        return False


def _score_value(
    policy: ResultContent, raw: bool | float | str
) -> tuple[bool | float | str, ScoreValueType] | None:
    """The value to record; None when no digest of a text can be made."""
    if isinstance(raw, bool):
        return raw, ScoreValueType.BOOLEAN
    if isinstance(raw, str):
        text = _content(policy, raw, "value")
        return None if text is None else (text, ScoreValueType.CATEGORICAL)
    return float(raw), ScoreValueType.NUMERIC


def _time(milliseconds: int | None) -> str | None:
    if milliseconds is None:
        return None
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat()


def _compare(old: Score, new: _ImportedScore) -> ItemStatus:
    """``already_imported``, ``revised`` or ``conflict`` for one assessment read again.

    A correction must keep the metric name, and MLflow never changes who made an
    assessment, so a difference there is not a revision.
    """
    prefix = f"mlflow:{new.source.value}:"
    who = _same(old.evaluator_id.removeprefix(prefix), new.evaluator_id.removeprefix(prefix))
    if old.name != new.name or who is False:
        return "conflict"
    found = [_same(old.value, new.value), _same(old.reviewer_role, new.reviewer_role)]
    if old.value_type is not new.value_type or False in found:
        return "revised"
    return "conflict" if None in (who, *found) else "already_imported"


def import_feedback(
    capsule_dir: str | Path,
    mlflow_trace_id: str,
    *,
    tracking_uri: str | None = None,
    client: TraceClient | None = None,
    db_path: Path | None = None,
    role_key: str = "reviewer_role",
    sources: Collection[FeedbackSource] = _HUMAN_ONLY,
) -> FeedbackImportReceipt:
    """Append the trace's feedback to the capsule's scores; see the module docstring.

    Importing again adds nothing. A value or role that changed under the same
    assessment id is ``revised``, or a ``conflict`` when it cannot be compared
    with what was recorded; an MLflow override supersedes the score it
    overrides. MLflow has no reviewer role field: it is read from the
    assessment's metadata entry *role_key*, when there is one.

    *sources* selects whose feedback is imported. What was imported before is
    withdrawn when it is gone from MLflow, whatever *sources* says now.

    Raises:
        MlflowLinkError: bad trace id, unknown source, no destination, a Databricks
            tracking URI, ``mlflow`` not installed or an unreadable trace.
        ScoreSubmissionError: the capsule cannot take a score.
    """
    if not _ID_RE.fullmatch(mlflow_trace_id):
        raise MlflowLinkError(f"not an MLflow trace id: {mlflow_trace_id[:64]!r}")
    if isinstance(sources, str) or not set(sources) <= {s.value for s in _SOURCES.values()}:
        raise MlflowLinkError("sources is a collection of 'human', 'judge' and 'code'")
    _refuse_databricks(client, tracking_uri)  # before a client of it exists
    if client is None:
        if tracking_uri is None:
            raise MlflowLinkError("import_feedback needs a client or a tracking_uri")
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    assert client is not None
    try:
        with _quiet_mlflow(redirects=False):
            found = client.get_trace(mlflow_trace_id).info.assessments
        assessments = sorted(found, key=lambda a: a.create_time_ms or 0)
    except Exception as exc:  # noqa: BLE001 — third-party client
        # The exception text can hold the tracking URI with its credentials.
        _log.warning("mlflow_get_trace_failed", extra={"error_type": type(exc).__name__})
        raise MlflowLinkError(f"cannot read the trace: {type(exc).__name__}") from None

    policy = resolve_result_content()
    _capsule_identity(Path(capsule_dir))  # refuses a missing or broken capsule early
    # One turn for the whole import: what to record is decided from the scores as read.
    with submission_turn(capsule_dir):
        return _record_assessments(
            capsule_dir, mlflow_trace_id, assessments,
            policy=policy, db_path=db_path, role_key=role_key, sources=sources,
        )


def _record_assessments(
    capsule_dir: str | Path,
    mlflow_trace_id: str,
    assessments: list[Any],
    *,
    policy: ResultContent,
    db_path: Path | None,
    role_key: str,
    sources: Collection[FeedbackSource],
) -> FeedbackImportReceipt:
    """:func:`import_feedback` once the trace is read, in the caller's turn."""
    subject = annotation_subject_digest(capsule_dir)

    def wanted(assessment: Any) -> bool:
        claimed_by = _claimed_by(assessment)
        return claimed_by is not None and claimed_by.value in sources

    def id_for(assessment_id: str) -> str:
        return _stable_id("mlflow", subject, mlflow_trace_id, assessment_id)

    # An overridden original is still imported when a wanted override will supersede it.
    overridden = {a.overrides: a.assessment_id for a in assessments if wanted(a) and a.overrides}
    seen = SeenScores(capsule_dir)
    try:
        log = list(seen.read().values())
    except (ValueError, OSError) as exc:
        raise CapsuleUnusableError(
            f"the scores cannot be read; nothing was written: {type(exc).__name__}"
        ) from exc
    prefix = f"mlflow:{mlflow_trace_id}/"

    def append(request: _ImportedScore) -> tuple[ItemStatus, Score | None]:
        try:
            result = submit_request(capsule_dir, request, db_path=db_path, seen=seen)
        except IdempotencyConflictError:
            return "conflict", None
        except ScoreConfigViolation:
            return "rejected", None
        if result.idempotent_replay:
            return "already_imported", result.score
        log.append(result.score)
        return "imported", result.score

    def request_for(assessment: Any, raw_id: str) -> _ImportedScore | ItemStatus:
        """What to record for this feedback, as a first record."""
        source = _claimed_by(assessment)
        assert source is not None
        if not _is_a_score(assessment.feedback):
            return "skipped_unsupported_value"
        value = _score_value(policy, assessment.feedback.value)
        claimant = str(assessment.source.source_id or "unknown")
        reviewer: str | None
        if source is ScoreSource.HUMAN:
            reviewer = _content(policy, claimant, "identity")
        else:  # a program's name; "default" is what MLflow fills in for none
            known = claimant.strip() not in ("", "default")
            reviewer = redact_secrets_in_text(claimant)[:_MAX_NAME_CHARS] if known else "unknown"
        role = (getattr(assessment, "metadata", None) or {}).get(role_key) or None
        if role is not None:
            role = _content(policy, str(role), "role")
            if role is None:
                return "digest_unavailable"
        if value is None or reviewer is None:
            return "digest_unavailable"
        name = redact_secrets_in_text(str(assessment.name or "feedback"))[:_MAX_NAME_CHARS]
        card = json.dumps(["mlflow", str(assessment.source.source_type), name]).encode()
        return _ImportedScore(
            name=name,
            value=value[0],
            value_type=value[1],
            source=source,
            evaluator_id=f"mlflow:{source.value}:{reviewer}",
            subject=subject,
            subject_kind="capsule",
            eval_card_digest=f"sha256:{hashlib.sha256(card).hexdigest()}",
            score_id=id_for(raw_id),
            reviewer_role=role,
            external_ref=f"{prefix}{raw_id}",
            created_at=_time(assessment.create_time_ms),
        )

    def item_for(status: ItemStatus, assessment: Any, score_id: str | None) -> FeedbackItem:
        text = assessment.rationale
        kept = _content(policy, text, "rationale") if text and score_id else None
        return FeedbackItem(
            status=status,
            assessment_id=assessment.assessment_id,
            score_id=score_id,
            rationale=kept if policy.keep else None,
            rationale_digest=None if policy.keep else kept,
        )

    items: list[FeedbackItem] = []
    again: list[tuple[int, Any, _ImportedScore]] = []  # recorded before and valid now
    for assessment in assessments:
        raw_id = getattr(assessment, "assessment_id", None)
        if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id):
            items.append(FeedbackItem(status="skipped_no_id"))
            continue
        ids = {s.score_id for s in log}
        invalid = assessment.valid is False
        request: _ImportedScore | ItemStatus
        if not wanted(assessment):
            request = "skipped_not_human"
        elif invalid and raw_id not in overridden:
            request = "skipped_overridden"
        elif invalid and id_for(raw_id) not in ids and id_for(str(overridden[raw_id])) in ids:
            # Its override is already a score of its own; both would count.
            request = "skipped_overridden"
        else:
            request = request_for(assessment, raw_id)
        if isinstance(request, str):
            items.append(FeedbackItem(status=request, assessment_id=raw_id))
            continue
        assert request.score_id is not None
        if request.score_id in ids:
            if not invalid:  # settled below, after the withdrawals
                again.append((len(items), assessment, request))
            same = _compare(_last_of(log, request), request) == "already_imported"
            status: ItemStatus = "already_imported" if same else "conflict"
            items.append(item_for(status, assessment, request.score_id if same else None))
            continue
        if assessment.overrides:
            latest = _latest(log, id_for(str(assessment.overrides)))
            # A correction keeps the name; under another name the original is withdrawn.
            if latest is not None and latest.name == request.name:
                request = request.model_copy(update={"supersedes": latest.score_id})
        status, stored = append(request)
        items.append(item_for(status, assessment, None if stored is None else stored.score_id))

    # What MLflow still stands by, whatever *sources* selects now. Deleted and invalidated
    # feedback is not in it, nor is one that was edited into something that is no score.
    live = {
        f"{prefix}{getattr(a, 'assessment_id', None)}"
        for a in assessments
        if _claimed_by(a) is not None and a.valid is not False and _is_a_score(a.feedback)
    }
    superseded = {s.supersedes for s in log}
    for score in list(log):
        ref = score.external_ref
        if ref is None or not ref.startswith(prefix) or ref in live:
            continue
        if score.withdrawn or score.score_id in superseded:
            continue
        fields = score.model_dump(exclude={"score_id", "supersedes", "created_at"})
        withdrawal = _ImportedScore(
            **{**fields, "withdrawn": True},
            score_id=_stable_id("mlflow-withdrawn", score.score_id),
            supersedes=score.score_id,
        )
        status, stored = append(withdrawal)
        items.append(
            FeedbackItem(
                status="withdrawn" if stored is not None else status,
                assessment_id=ref.removeprefix(prefix),
                score_id=None if stored is None else stored.score_id,
            )
        )

    for index, assessment, request in again:
        last = _last_of(log, request)
        latest = _latest(log, last.score_id)
        assert latest is not None
        if latest.withdrawn:
            # Valid again (an override was deleted, or the value is a score again).
            outcome: ItemStatus = "reinstated" if latest.name == request.name else "conflict"
        else:
            outcome = _compare(last, request)
            if outcome == "revised" and latest.score_id != last.score_id:
                outcome = "conflict"  # somebody corrected the score here; theirs stays
        stored_id: str | None = last.score_id
        if outcome in ("reinstated", "revised"):
            # The id depends on what is replaced only, so two imports cannot both replace it.
            update: dict[str, object] = {
                "score_id": _stable_id(f"mlflow-{outcome}", latest.score_id),
                "supersedes": latest.score_id,
            }
            if outcome == "revised":
                update["created_at"] = _time(getattr(assessment, "last_update_time_ms", None))
            status, stored = append(request.model_copy(update=update))
            if status != "imported":
                outcome = status
            stored_id = None if stored is None else stored.score_id
        elif outcome == "conflict":
            stored_id = None
        items[index] = item_for(outcome, assessment, stored_id)

    return FeedbackImportReceipt(
        mlflow_trace_id=mlflow_trace_id, subject=subject, items=tuple(items)
    )
