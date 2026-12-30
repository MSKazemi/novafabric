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

"""Detached provenance receipt for the scores on one MLflow trace (experimental).

:func:`score_receipt` reads a trace's feedback assessments and returns a receipt
binding them to one local capsule digest. :func:`check_score_receipt` reads the
trace again and reports what changed. Both only read; the capsule is not
modified and no receipt is written anywhere.

What MLflow does not record is ``unknown``, never guessed. A scorer version or a
dataset revision is only what the caller declares, and every score is graded
``imported_unverified``: importing does not calibrate a judge.

Text values, rationales and human reviewer identities are kept only as keyed
digests (:mod:`novafabric.capture.content_digest`), at every capture level.

``MLFLOW_TRACKING_URI`` is not consulted and ``mlflow`` is an optional import.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.interop.mlflow_feedback import TraceClient
from novafabric.interop.mlflow_link import (
    _ID_RE,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _quiet_mlflow,
    _refuse_databricks,
)
from novafabric.replay._result_content import ResultContent

_log = logging.getLogger(__name__)

#: 0.2.0 added the two times of a score. A 0.1.0 receipt has none: its age is unknown.
SCHEMA_VERSION: Literal["0.2.0"] = "0.2.0"
#: The last millisecond of year 9999.
_MAX_TIME_MS = 253_402_300_799_999
UNKNOWN = "unknown"
_MAX_ASSESSMENTS = 1000
_MAX_CHARS = 128
_DOMAIN = "interop.mlflow_scores"

CheckState = Literal["current", "stale", "unverifiable"]


class ScoreEntry(BaseModel):
    """One feedback assessment as MLflow reported it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assessment_id: str
    name: str
    #: None means MLflow bound the score to the trace only; a span is never inferred.
    span_id: str | None
    source_type: str
    #: The judge or code identifier, a keyed digest for a human, or ``unknown``.
    scorer: str
    scorer_version: str
    #: Booleans and finite numbers only; see ``value_digest`` and ``error``.
    value: bool | float | None
    value_digest: str | None
    #: True when the scorer failed. An error is not a score.
    error: bool
    #: False when MLflow says another assessment overrides this one.
    valid: bool
    #: Keyed digest of everything compared later; None when no digest can be made.
    fingerprint: str | None
    grade: Literal["imported_unverified"] = "imported_unverified"
    #: Milliseconds since 1970 as MLflow reported them; whoever writes a score can set them.
    create_time_ms: int | None = Field(default=None, ge=0, le=_MAX_TIME_MS)
    last_update_time_ms: int | None = Field(default=None, ge=0, le=_MAX_TIME_MS)


class ScoreReceipt(BaseModel):
    """Scores of one trace, bound to one capsule digest at one point in time."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0", "0.2.0"] = SCHEMA_VERSION
    mlflow_trace_id: str
    capsule_run_id: str
    capsule_digest: str
    seal_status: Literal["absent", "valid"]
    #: Declared by the caller; MLflow assessments carry none of the three.
    dataset: str
    dataset_revision: str
    dataset_split: str
    scores: tuple[ScoreEntry, ...]
    created_at: str

    @model_validator(mode="after")
    def _no_times_before_0_2_0(self) -> ScoreReceipt:
        if self.schema_version == "0.1.0" and any(
            s.create_time_ms is not None or s.last_update_time_ms is not None
            for s in self.scores
        ):
            raise ValueError("score times need schema_version 0.2.0")
        return self


class ScoreCheck(BaseModel):
    """How the trace compares with a receipt now."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: CheckState
    changed: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    added: tuple[str, ...] = ()


def _text(raw: str | None) -> str:
    """A declared or reported identifier, redacted and bounded."""
    if not raw or not raw.strip():
        return UNKNOWN
    return redact_secrets_in_text(raw.strip())[:_MAX_CHARS]


def _time_ms(raw: object) -> int | None:
    return raw if type(raw) is int and 0 <= raw <= _MAX_TIME_MS else None


def _digest(policy: ResultContent, value: Any, kind: str) -> str | None:
    block, _ = policy.digest(value, f"{_DOMAIN}.{kind}.v1")
    return None if block is None else f"{block['alg']}:{block['key_id']}:{block['digest']}"


def _read_feedback(
    trace_id: str, tracking_uri: str | None, client: TraceClient | None
) -> dict[str, Any]:
    """Feedback assessments of the trace by id."""
    if not _ID_RE.fullmatch(trace_id):
        raise MlflowLinkError(f"not an MLflow trace id: {trace_id[:64]!r}")
    _refuse_databricks(client, tracking_uri)  # before a client of it exists
    if client is None:
        if tracking_uri is None:
            raise MlflowLinkError("a client or a tracking_uri is needed")
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    assert client is not None
    try:
        with _quiet_mlflow(redirects=False):
            assessments = list(client.get_trace(trace_id).info.assessments)
    except Exception as exc:  # noqa: BLE001 — third-party client
        # The exception text can hold the tracking URI with its credentials.
        _log.warning("mlflow_get_trace_failed", extra={"error_type": type(exc).__name__})
        raise MlflowLinkError(f"cannot read the trace: {type(exc).__name__}") from None
    if len(assessments) > _MAX_ASSESSMENTS:
        raise MlflowLinkError(f"the trace has more than {_MAX_ASSESSMENTS} assessments")
    found: dict[str, Any] = {}
    for item in assessments:
        if getattr(item, "feedback", None) is None:
            continue  # an expectation is ground truth, not a score
        raw_id = getattr(item, "assessment_id", None)
        if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id):
            raise MlflowLinkError("a feedback assessment has no usable id")
        found[raw_id] = item
    return found


def _entry(
    policy: ResultContent, assessment_id: str, item: Any, versions: Mapping[str, str]
) -> ScoreEntry:
    source = getattr(item, "source", None)
    source_type = str(getattr(source, "source_type", "") or UNKNOWN)
    source_id = str(getattr(source, "source_id", "") or "")
    raw = item.feedback.value
    error = item.feedback.error
    name = str(item.name or "")
    span_id = getattr(item, "span_id", None)
    valid = item.valid is not False

    value: bool | float | None = None
    value_digest: str | None = None
    if isinstance(raw, bool):
        value = raw
    elif isinstance(raw, (int, float)) and math.isfinite(raw):
        value = float(raw)
    elif raw is not None:
        value_digest = _digest(policy, raw, "value")

    # "default" is what MLflow fills in when no source was named.
    scorer = UNKNOWN
    if source_id and source_id != "default":
        if source_type == "HUMAN":
            scorer = _digest(policy, source_id, "identity") or UNKNOWN
        else:
            scorer = _text(source_id)

    compared = [
        name,
        raw,
        None if error is None else str(getattr(error, "error_code", "")),
        source_type,
        source_id,
        span_id,
        valid,
        item.rationale,
    ]
    return ScoreEntry(
        assessment_id=assessment_id,
        name=_text(name),
        span_id=span_id if isinstance(span_id, str) and _ID_RE.fullmatch(span_id) else None,
        source_type=_text(source_type),
        scorer=scorer,
        scorer_version=_text(versions.get(name)),
        value=value,
        value_digest=value_digest,
        error=error is not None,
        valid=valid,
        fingerprint=_digest(policy, compared, "fingerprint"),
        create_time_ms=_time_ms(getattr(item, "create_time_ms", None)),
        last_update_time_ms=_time_ms(getattr(item, "last_update_time_ms", None)),
    )


def _refuse_old(feedback: Mapping[str, Any], scored_after: datetime) -> None:
    """Refuse valid feedback that was made before *scored_after*, or has no time."""
    since = scored_after.timestamp() * 1000
    for item in feedback.values():
        if item.valid is False:
            continue
        # The creation time: an edit in place must not make an old score new.
        made = getattr(item, "create_time_ms", None)
        if not isinstance(made, int) or made < since:
            raise MlflowLinkError(
                "a score of this trace is older than scored_after or has no creation time"
            )


def score_receipt(
    capsule_dir: str | Path,
    mlflow_trace_id: str,
    *,
    tracking_uri: str | None = None,
    client: TraceClient | None = None,
    scorer_versions: Mapping[str, str] | None = None,
    dataset: str | None = None,
    dataset_revision: str | None = None,
    dataset_split: str | None = None,
    scored_after: datetime | None = None,
) -> ScoreReceipt:
    """Build a receipt for the trace's scores; see the module docstring.

    ``scorer_versions`` maps a score name to the version the caller ran.

    With ``scored_after``, no receipt is made if a valid feedback of the trace was
    created before that time or has no creation time. MLflow takes that time from
    whoever writes the score. The receipt does not record that the check was made.

    Raises:
        MlflowLinkError: bad trace id, no destination, a Databricks tracking URI,
            ``mlflow`` not installed, an unreadable trace, an unusable capsule or seal,
            or a score older than ``scored_after``.
        ValueError: ``scored_after`` has no UTC offset.
    """
    if scored_after is not None and scored_after.tzinfo is None:
        raise ValueError("scored_after needs a UTC offset")
    run_id, digest, seal, _ = _capsule_identity(Path(capsule_dir))
    feedback = _read_feedback(mlflow_trace_id, tracking_uri, client)
    if scored_after is not None:
        _refuse_old(feedback, scored_after)
    policy = ResultContent(keep=False)
    return ScoreReceipt(
        mlflow_trace_id=mlflow_trace_id,
        capsule_run_id=run_id,
        capsule_digest=digest,
        seal_status=seal,
        dataset=_text(dataset),
        dataset_revision=_text(dataset_revision),
        dataset_split=_text(dataset_split),
        scores=tuple(
            _entry(policy, key, feedback[key], scorer_versions or {}) for key in sorted(feedback)
        ),
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def check_score_receipt(
    receipt: ScoreReceipt,
    *,
    tracking_uri: str | None = None,
    client: TraceClient | None = None,
) -> ScoreCheck:
    """Compare the trace's scores now with *receipt*, which is left as it is.

    ``stale`` means a score changed, disappeared or was added. ``unverifiable``
    means nothing is known to differ but a score cannot be compared, for example
    because this installation has another digest key. The capsule is not checked
    here; use :func:`novafabric.interop.mlflow_link.check_link` for that.
    """
    feedback = _read_feedback(receipt.mlflow_trace_id, tracking_uri, client)
    policy = ResultContent(keep=False)
    changed: list[str] = []
    missing: list[str] = []
    comparable = True
    for entry in receipt.scores:
        item = feedback.get(entry.assessment_id)
        if item is None:
            missing.append(entry.assessment_id)
            continue
        now = _entry(policy, entry.assessment_id, item, {}).fingerprint
        then = entry.fingerprint
        # The part before the last colon names the algorithm and key.
        if now is None or then is None or now.rpartition(":")[0] != then.rpartition(":")[0]:
            comparable = False
        elif now != then:
            changed.append(entry.assessment_id)
    added = sorted(set(feedback) - {entry.assessment_id for entry in receipt.scores})
    state: CheckState = "current"
    if changed or missing or added:
        state = "stale"
    elif not comparable:
        state = "unverifiable"
    return ScoreCheck(
        state=state, changed=tuple(changed), missing=tuple(missing), added=tuple(added)
    )
