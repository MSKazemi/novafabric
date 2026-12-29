"""Derived evidence from an exported Kubernetes API audit log (experimental).

Takes an audit log that an authorized operator already exported (JSON lines of
``audit.k8s.io/v1`` ``Event`` objects), optionally an OTLP/JSON trace export, and
produces a DSSE-signed in-toto statement. Nothing is collected from a cluster and
nothing is sent anywhere.

What the statement does and does not mean:

* The sources are unsigned. The signature is the *ingester's*, made after
  collection: it fixes the source digests and the derived records, and says
  nothing about whether the cluster logged every action.
* A span is linked to an audit event only when it carries the same audit ID.
  Nothing is joined by time, name or order, and no actor, decision or ID is
  filled in when the source has none.
* A time range (``since`` inclusive, ``until`` exclusive) bounds what is copied by
  the time the API server received the request. An event without a usable time is
  not copied into a range, and is a gap.
* Only allow-listed metadata is copied. Request and response objects, request
  URIs, source addresses, user agents and groups never enter the statement.
* ``PASS`` means every line was usable and the records reproduce from these
  bytes. Whole lines removed before ingest cannot be detected.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from novafabric._decode_error import without_document
from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    INTOTO_STATEMENT_TYPE,
    dsse_sign,
    dsse_verify,
    make_intoto_statement,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.otel.genai_ingest import OTLPIngestError, parse_otlp_json

PREDICATE_TYPE = "https://novafabric.io/k8s-audit-derivation/v0"
SUBJECT_NAME = "k8s-audit-log"

MAX_AUDIT_BYTES = 64 * 1024 * 1024
MAX_OTLP_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_EVENTS = 50_000
MAX_VALUE_CHARS = 512

#: Span attributes that carry a Kubernetes audit ID. The two header names are the
#: OpenTelemetry HTTP header convention; ``k8s.audit.id`` is a custom attribute.
LINK_ATTRIBUTES = (
    "http.response.header.audit-id",
    "http.request.header.audit-id",
    "k8s.audit.id",
)

_STAGE_RANK = {"RequestReceived": 0, "ResponseStarted": 1, "ResponseComplete": 2, "Panic": 2}
_DECISION_KEY = "authorization.k8s.io/decision"

CAVEATS = (
    "source logs are unsigned; the signature is the ingester's, made after collection",
    "an audit log shows what the API server recorded, not every action taken",
    "lines removed before ingest cannot be detected",
    "timestamps are the source's clocks; no event ordering is asserted",
    "a span link is asserted by the instrumented client, not verified",
)

Status = Literal["PASS", "UNKNOWN", "INVALID"]


class K8sAuditSourceError(ValueError):
    """A source file is missing, not a regular file, too large or unreadable."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanLink(_Strict):
    trace_id: str
    span_id: str
    link_attribute: str


class AuditRecord(_Strict):
    """Allow-listed metadata of one audit ID. ``None`` means the source had none."""

    audit_id: str
    stages: list[str]
    terminal: bool
    source_lines: list[int]
    verb: str | None = None
    user: str | None = None
    impersonated_user: str | None = None
    namespace: str
    resource: str | None = None
    subresource: str | None = None
    name: str | None = None
    object_uid: str | None = None
    resource_version: str | None = None
    response_code: int | None = None
    authorization_decision: str | None = None
    request_received_at: str | None = None
    stage_at: str | None = None
    spans: list[SpanLink] = Field(default_factory=list)


class Coverage(_Strict):
    lines: int = 0
    invalid_events: int = 0
    duplicate_events: int = 0
    conflicting_events: int = 0
    out_of_scope_events: int = 0
    incomplete_records: int = 0
    truncated_tail: bool = False
    spans_linked: int = 0
    spans_unmatched: int = 0
    #: These two are counted only when a time range was given.
    out_of_range_events: int = 0
    undated_events: int = 0


class SourceDigest(_Strict):
    sha256: str
    size_bytes: int


class Derivation(_Strict):
    """The in-toto predicate."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    namespaces: list[str]
    #: The time range that was asked for, in UTC; ``None`` when that end is open.
    since: str | None = None
    until: str | None = None
    collected_at: str | None
    derived_at: str
    audit_source: SourceDigest
    otlp_source: SourceDigest | None
    producer_signature: Literal["none"] = "none"
    signed_by: Literal["ingester_after_collection"] = "ingester_after_collection"
    coverage: Coverage
    status: Status
    reasons: list[str]
    caveats: list[str]
    records: list[AuditRecord]


class Scope(_Strict):
    """What the signer says a statement covers. What is left out is counted, never copied."""

    namespaces: list[str]
    since: str | None = None
    until: str | None = None
    out_of_scope_events: int = 0
    out_of_range_events: int = 0
    undated_events: int = 0


class Verification(_Strict):
    status: Status
    reasons: list[str]
    #: Set for a statement whose signature holds and that is not ``INVALID``.
    scope: Scope | None = None


def _read_source(path: Path, limit: int) -> bytes:
    try:
        # O_NONBLOCK: opening a FIFO must not hang before the type check.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise K8sAuditSourceError(f"{path.name}: not a regular file")
            data = handle.read(limit + 1)
    except OSError as exc:
        raise K8sAuditSourceError(f"{path.name}: {exc.strerror or 'unreadable'}") from exc
    if len(data) > limit:
        raise K8sAuditSourceError(f"{path.name}: larger than {limit} bytes")
    return data


def _digest(data: bytes) -> SourceDigest:
    return SourceDigest(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))


def _text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_VALUE_CHARS:
        raise ValueError("not a bounded string")
    value.encode("utf-8")  # a lone surrogate cannot be written back out
    return value


def _mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _instant(value: str) -> datetime:
    """An ISO 8601 time; one without a zone is UTC. Raises ``ValueError``."""
    when = datetime.fromisoformat(value)
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _bound(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    try:
        return _instant(value).astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{name} is not an ISO 8601 time: {value!r}") from exc


def _outside_range(received: str | None, since: str | None, until: str | None) -> str | None:
    """The coverage counter of an event that the range leaves out, or ``None`` if it is in."""
    if since is None and until is None:
        return None
    try:
        when = _instant(received) if received is not None else None
    except ValueError:
        when = None
    if when is None:
        return "undated_events"
    if (since is not None and when < _instant(since)) or (
        until is not None and when >= _instant(until)
    ):
        return "out_of_range_events"
    return None


def _project(line: bytes) -> dict[str, Any]:
    """One audit line to its allow-listed fields; raises ``ValueError`` if unusable."""
    if len(line) > MAX_LINE_BYTES:
        raise ValueError("line too long")
    event = _mapping(json.loads(line))
    if event.get("apiVersion") != "audit.k8s.io/v1" or event.get("kind") != "Event":
        raise ValueError("not an audit.k8s.io/v1 Event")
    audit_id = _text(event.get("auditID"))
    stage = _text(event.get("stage"))
    if audit_id is None or stage not in _STAGE_RANK:
        raise ValueError("missing auditID or unknown stage")
    ref = _mapping(event.get("objectRef"))
    code = _mapping(event.get("responseStatus")).get("code")
    if code is not None and type(code) is not int:
        raise ValueError("response code is not an integer")
    return {
        "audit_id": audit_id,
        "stage": stage,
        "verb": _text(event.get("verb")),
        "user": _text(_mapping(event.get("user")).get("username")),
        "impersonated_user": _text(_mapping(event.get("impersonatedUser")).get("username")),
        "namespace": _text(ref.get("namespace")),
        "resource": _text(ref.get("resource")),
        "subresource": _text(ref.get("subresource")),
        "name": _text(ref.get("name")),
        "object_uid": _text(ref.get("uid")),
        "resource_version": _text(ref.get("resourceVersion")),
        "response_code": code,
        "authorization_decision": _text(_mapping(event.get("annotations")).get(_DECISION_KEY)),
        "request_received_at": _text(event.get("requestReceivedTimestamp")),
        "stage_at": _text(event.get("stageTimestamp")),
    }


#: Fields that must not differ between the stages of one request.
_STABLE = ("verb", "user", "impersonated_user", "namespace", "resource", "subresource", "name")


def _read_events(data: bytes, counts: dict[str, int]) -> dict[str, dict[str, tuple[int, Any]]]:
    """Group usable events as ``{audit_id: {stage: (line number, fields)}}``."""
    grouped: dict[str, dict[str, tuple[int, Any]]] = {}
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if len(lines) > MAX_EVENTS:
        raise K8sAuditSourceError(f"audit log has more than {MAX_EVENTS} lines")
    for number, line in enumerate(lines, start=1):
        counts["lines"] += 1
        if not line.strip():
            continue
        try:
            fields = _project(line)
        except (ValueError, RecursionError):
            counts["invalid_events"] += 1
            continue
        stages = grouped.setdefault(fields["audit_id"], {})
        previous = stages.get(fields["stage"])
        if previous is None:
            stages[fields["stage"]] = (number, fields)
        elif previous[1] == fields:
            counts["duplicate_events"] += 1
        else:
            counts["conflicting_events"] += 1
    return grouped


def _span_links(data: bytes) -> tuple[dict[str, list[SpanLink]], int]:
    """``{audit_id: links}`` and the number of spans with an ambiguous audit ID."""
    try:
        spans = parse_otlp_json(json.loads(data))
    except (OTLPIngestError, ValueError, RecursionError, TypeError, AttributeError) as exc:
        raise K8sAuditSourceError(
            "OTLP source is not an OTLP/JSON trace export"
        ) from without_document(exc)
    links: dict[str, list[SpanLink]] = {}
    ambiguous = 0
    for span in spans:
        for attribute in LINK_ATTRIBUTES:
            value = span["attributes"].get(attribute)
            if value is None:
                continue
            if isinstance(value, list) and len(value) == 1:
                value = value[0]
            try:
                audit_id = _text(value)
                trace_id = _text(span["trace_id"])
                span_id = _text(span["span_id"])
            except ValueError:
                audit_id = trace_id = span_id = None
            if audit_id is None or trace_id is None or span_id is None:
                ambiguous += 1
            else:
                links.setdefault(audit_id, []).append(
                    SpanLink(trace_id=trace_id, span_id=span_id, link_attribute=attribute)
                )
            break
    return links, ambiguous


def _build(
    audit: bytes,
    otlp: bytes | None,
    *,
    namespaces: list[str],
    collected_at: str | None,
    derived_at: str,
    since: str | None = None,
    until: str | None = None,
) -> Derivation:
    counts = dict.fromkeys(
        (
            "lines",
            "invalid_events",
            "duplicate_events",
            "conflicting_events",
            "out_of_scope_events",
            "incomplete_records",
            "spans_linked",
            "spans_unmatched",
            "out_of_range_events",
            "undated_events",
        ),
        0,
    )
    grouped = _read_events(audit, counts)
    links, ambiguous = _span_links(otlp) if otlp is not None else ({}, 0)
    counts["spans_unmatched"] = ambiguous

    records: list[AuditRecord] = []
    for audit_id in sorted(grouped):
        stages = grouped[audit_id]
        events = [fields for _, fields in stages.values()]
        if any(len({e[k] for e in events if e[k] is not None}) > 1 for k in _STABLE):
            counts["conflicting_events"] += 1
            continue
        best = max(stages, key=lambda s: _STAGE_RANK[s])
        fields = dict(stages[best][1])
        for key in _STABLE:
            fields[key] = next((e[key] for e in events if e[key] is not None), None)
        if fields["namespace"] not in namespaces:
            counts["out_of_scope_events"] += len(events)
            continue
        left_out = _outside_range(
            fields["request_received_at"] or fields["stage_at"], since, until
        )
        if left_out is not None:
            counts[left_out] += len(events)
            continue
        fields.pop("stage")
        terminal = _STAGE_RANK[best] == 2
        counts["incomplete_records"] += not terminal
        spans = sorted(links.pop(audit_id, []), key=lambda s: (s.trace_id, s.span_id))
        counts["spans_linked"] += len(spans)
        records.append(
            AuditRecord(
                **fields,
                stages=sorted(stages, key=lambda s: (_STAGE_RANK[s], s)),
                terminal=terminal,
                source_lines=sorted(number for number, _ in stages.values()),
                spans=spans,
            )
        )
    # A span naming an audit ID with no in-scope record is a gap, whatever the cause.
    counts["spans_unmatched"] += sum(len(v) for v in links.values())

    truncated = bool(audit) and not audit.endswith(b"\n")
    coverage = Coverage(**counts, truncated_tail=truncated)
    invalid = ["conflicting_events"] if coverage.conflicting_events else []
    gaps = [
        name
        for name, present in (
            ("invalid_events", coverage.invalid_events),
            ("duplicate_events", coverage.duplicate_events),
            ("incomplete_records", coverage.incomplete_records),
            ("truncated_tail", coverage.truncated_tail),
            ("spans_unmatched", coverage.spans_unmatched),
            ("undated_events", coverage.undated_events),
            ("no_records_in_scope", not records),
        )
        if present
    ]
    status: Status = "INVALID" if invalid else "UNKNOWN" if gaps else "PASS"
    return Derivation(
        namespaces=namespaces,
        since=since,
        until=until,
        collected_at=collected_at,
        derived_at=derived_at,
        audit_source=_digest(audit),
        otlp_source=_digest(otlp) if otlp is not None else None,
        coverage=coverage,
        status=status,
        reasons=invalid + gaps,
        caveats=list(CAVEATS),
        records=records,
    )


def derive_k8s_audit_evidence(
    audit_log: Path,
    *,
    namespaces: list[str],
    signer: Any,
    otlp_trace: Path | None = None,
    collected_at: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any]:
    """Return a signed DSSE envelope derived from the exported sources.

    ``namespaces`` is the authorized scope; events for any other namespace (and
    cluster-scoped ones) are counted but never copied. ``collected_at`` is the
    caller's statement of when the log was exported and is not invented here.
    ``since`` (inclusive) and ``until`` (exclusive) are ISO 8601 times that bound
    which events are copied; a time without a zone is UTC.
    The sources are only read. Raises :class:`K8sAuditSourceError`, and
    ``ValueError`` for no namespace or an unusable range.
    """
    if not namespaces or not all(namespaces):
        raise ValueError("at least one non-empty namespace is required")
    since, until = _bound(since, "since"), _bound(until, "until")
    if since is not None and until is not None and _instant(since) >= _instant(until):
        raise ValueError("since must be before until")
    derivation = _build(
        _read_source(audit_log, MAX_AUDIT_BYTES),
        _read_source(otlp_trace, MAX_OTLP_BYTES) if otlp_trace is not None else None,
        namespaces=sorted(set(namespaces)),
        collected_at=collected_at,
        derived_at=datetime.now(timezone.utc).isoformat(),
        since=since,
        until=until,
    )
    predicate = derivation.model_dump(mode="json")
    if since is None and until is None:  # as before the range existed: older verifiers
        del predicate["since"], predicate["until"]
        del predicate["coverage"]["out_of_range_events"]
        del predicate["coverage"]["undated_events"]
    statement = make_intoto_statement(
        PREDICATE_TYPE, SUBJECT_NAME, derivation.audit_source.sha256, predicate
    )
    return dsse_sign(statement, signer)


def _open_envelope(envelope: Any, public_pem: bytes) -> tuple[Derivation, str]:
    """Check the signature and shape; return the predicate and the subject digest."""
    if envelope["payloadType"] != DSSE_PAYLOAD_TYPE or len(envelope["signatures"]) != 1:
        raise ValueError("unexpected envelope")
    base64.b64decode(envelope["payload"], validate=True)
    statement = dsse_verify(envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig))
    if (
        statement["_type"] != INTOTO_STATEMENT_TYPE
        or statement["predicateType"] != PREDICATE_TYPE
    ):
        raise ValueError("unexpected statement type")
    return (
        Derivation.model_validate(statement["predicate"]),
        str(statement["subject"][0]["digest"]["sha256"]),
    )


def verify_k8s_audit_evidence(
    envelope: dict[str, Any],
    *,
    trusted_public_key_pem: bytes | None,
    audit_log: Path | None = None,
    otlp_trace: Path | None = None,
) -> Verification:
    """Check a derived-evidence envelope offline.

    ``PASS`` needs a pinned signer key, every recorded source present and
    unchanged, records that re-derive identically, and a ``PASS`` recorded at
    derivation time. A bad signature or a mismatch is ``INVALID``; anything that
    cannot be checked is ``UNKNOWN``.
    """
    if trusted_public_key_pem is None:
        return Verification(status="UNKNOWN", reasons=["no_trusted_signer_key"])
    try:
        claimed, subject = _open_envelope(envelope, trusted_public_key_pem)
    except (KeyError, IndexError, TypeError, ValueError, ValidationError, RecursionError):
        return Verification(status="INVALID", reasons=["signature_or_statement_invalid"])
    if subject != claimed.audit_source.sha256:
        return Verification(status="INVALID", reasons=["subject_mismatch"])
    scope = Scope(
        namespaces=claimed.namespaces,
        since=claimed.since,
        until=claimed.until,
        out_of_scope_events=claimed.coverage.out_of_scope_events,
        out_of_range_events=claimed.coverage.out_of_range_events,
        undated_events=claimed.coverage.undated_events,
    )
    if audit_log is None or (claimed.otlp_source is not None and otlp_trace is None):
        return Verification(status="UNKNOWN", reasons=["source_not_supplied"], scope=scope)
    try:
        audit = _read_source(audit_log, MAX_AUDIT_BYTES)
        otlp = (
            _read_source(otlp_trace, MAX_OTLP_BYTES)
            if claimed.otlp_source is not None and otlp_trace is not None
            else None
        )
    except K8sAuditSourceError:
        return Verification(status="UNKNOWN", reasons=["source_unreadable"], scope=scope)
    if _digest(audit) != claimed.audit_source or (
        otlp is not None and _digest(otlp) != claimed.otlp_source
    ):
        return Verification(status="INVALID", reasons=["source_digest_mismatch"])
    try:
        expected = _build(
            audit,
            otlp,
            namespaces=claimed.namespaces,
            collected_at=claimed.collected_at,
            derived_at=claimed.derived_at,
            since=claimed.since,
            until=claimed.until,
        )
    except (K8sAuditSourceError, ValueError):
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    if expected != claimed:
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    return Verification(status=claimed.status, reasons=claimed.reasons, scope=scope)
