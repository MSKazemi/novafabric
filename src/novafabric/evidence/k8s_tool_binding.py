"""Bind recorded MCP tool calls to derived Kubernetes audit evidence (experimental).

A read-only report over three things the operator already has: a capsule's
``tool-calls.jsonl``, a signed envelope from
:func:`~novafabric.evidence.k8s_audit.derive_k8s_audit_evidence`, and the two
sources that envelope was derived from. Nothing is collected, sent or written.

A tool call is linked to an API request only through IDs the sources carry:

1. the ``traceparent`` the client put in the request's ``params._meta``;
2. an OTLP span that descends from that span and carries a Kubernetes audit ID;
3. the audit record with that audit ID in the verified envelope.

Time, order, tool names, arguments and tool results never create a link, so a
result that claims an audit ID or an approval changes nothing. Whatever cannot
be established is ``unknown``. That includes a call with an HTTP span that has no audit
ID: it may be an API request that nothing here shows, or a request to something else.
It also includes a call whose trace has a request that cannot be placed, below a call or
outside it, because a span is missing.

``allowed`` means only that the API server recorded ``allow`` for the user it
authenticated. It does not show that this user is the person or agent behind
the tool call, which RBAC rule matched, or that the trace was reported
truthfully. The API user is often the MCP server's own service account.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleLinkError,
    CapsuleSpecialFileError,
    read_capsule_file,
)
from novafabric.evidence import k8s_audit
from novafabric.otel.genai_ingest import parse_otlp_json

MAX_TOOL_CALLS_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_ANCESTOR_DEPTH = 128

CAVEATS = (
    "the trace context and the spans are asserted by the instrumented client",
    "allowed means the API server allowed its authenticated user, not that the call was "
    "authorized by or for any particular person or agent",
    "the matching RBAC rule and any token delegation or revocation are not observed",
    "the capsule's seal is not checked here; verify the capsule separately",
)

#: Reasons from envelope verification that mean its records cannot be relied on.
_UNTRUSTED = frozenset({"no_trusted_signer_key", "source_not_supplied", "source_unreadable"})
#: Coverage counters that can hide or misplace an audit line or an audit ID.
_GAPS = ("invalid_events", "truncated_tail")

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}\Z")

Observation = Literal["observed", "unknown"]
Authorization = Literal["allowed", "denied", "unknown"]
Maturity = Literal["works today", "experimental", "planned"]
SpanKey = tuple[str, str]


class ObservedRequest(k8s_audit._Strict):
    """One API request linked to a tool call, as the audit log recorded it."""

    audit_id: str
    verb: str | None
    resource: str | None
    subresource: str | None
    namespace: str
    name: str | None
    user: str | None
    impersonated_user: str | None
    authorization_decision: str | None
    response_code: int | None
    terminal: bool


class ToolCallBinding(k8s_audit._Strict):
    tool_call_id: str | None
    jsonrpc_request_id: str | None
    server_name: str | None
    tool_name: str | None
    #: As the client recorded it (``success``, ``error``, ...).
    tool_status: str | None
    trace_id: str | None
    span_id: str | None
    correlation: Literal["linked", "unknown"]
    identity: Observation
    #: The effective API user (impersonated, else authenticated), if exactly one.
    api_user: str | None
    authorization: Authorization
    reasons: list[str]
    requests: list[ObservedRequest]


class AuditCoverage(k8s_audit._Strict):
    """Non-blank lines of the audit log; ``read`` is the sum of the other three."""

    read: int
    #: Events whose audit ID is among the ``requests`` of a call.
    matched: int
    #: Usable events that are not. This does not show that no tool call caused them.
    unmatched: int
    #: Lines that could not be used as an audit event.
    unusable: int


class BindingReport(k8s_audit._Strict):
    """Unsigned and reproducible from its inputs; not a stored format."""

    run_id: str | None
    tool_calls_sha256: str
    audit_evidence: k8s_audit.Verification
    namespaces: list[str]
    unreadable_tool_call_lines: int
    calls: list[ToolCallBinding]
    caveats: list[str]
    #: How mature this binding is, not how good the evidence is. ``None`` in a report
    #: saved before the field existed.
    maturity: Maturity | None = None
    #: These three are ``None`` if the evidence was not verified, or in a report saved
    #: before they existed. The trace digest is also ``None`` without a trace source.
    audit_coverage: AuditCoverage | None = None
    audit_log_sha256: str | None = None
    otlp_trace_sha256: str | None = None


def _count_events(audit: bytes, matched_ids: set[str]) -> AuditCoverage:
    matched = unmatched = unusable = 0
    for line in audit.split(b"\n"):
        if not line.strip():
            continue
        try:
            audit_id = k8s_audit._project(line)["audit_id"]
        except (ValueError, RecursionError):
            unusable += 1
            continue
        if audit_id in matched_ids:
            matched += 1
        else:
            unmatched += 1
    return AuditCoverage(
        read=matched + unmatched + unusable,
        matched=matched,
        unmatched=unmatched,
        unusable=unusable,
    )


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _trace_key(record: dict[str, Any]) -> SpanKey | None:
    value: Any = record
    for key in ("mcp", "envelope", "params", "_meta", "traceparent"):
        value = value.get(key) if isinstance(value, dict) else None
    match = _TRACEPARENT.match(value) if isinstance(value, str) else None
    if match is None or not int(match.group(1), 16) or not int(match.group(2), 16):
        return None
    return match.group(1), match.group(2)


def _stated_namespaces(record: dict[str, Any]) -> list[Any]:
    """Every ``namespace`` the call names: as recorded, and in the request as sent.

    The record's own arguments can be absent or redacted, so the request that
    carries the trace context is read too. A value that is not a string is kept:
    it equals no namespace.
    """
    value: Any = record
    for key in ("mcp", "envelope", "params", "arguments"):
        value = value.get(key) if isinstance(value, dict) else None
    named = [a.get("namespace") for a in (record.get("arguments"), value) if isinstance(a, dict)]
    return [n for n in named if n is not None and n != ""]


def _read_tool_calls(data: bytes) -> tuple[list[dict[str, Any]], int]:
    """The MCP ``tools/call`` records and the number of lines that could not be read."""
    calls: list[dict[str, Any]] = []
    unreadable = 0
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            unreadable += 1
            continue
        if not isinstance(record, dict):
            unreadable += 1
            continue
        mcp = record.get("mcp")
        if isinstance(mcp, dict) and mcp.get("method") == "tools/call":
            calls.append(record)
    return calls, unreadable


def _run_id(capsule_dir: Path) -> str | None:
    try:
        raw = read_capsule_file(capsule_dir, "capsule.yaml", max_bytes=MAX_MANIFEST_BYTES)
        manifest = _bounded_yaml.safe_load(raw)
    except (
        OSError,
        ValueError,
        CapsuleLinkError,
        CapsuleSpecialFileError,
        yaml.YAMLError,
        RecursionError,
    ):
        return None
    return _string(manifest.get("run_id")) if isinstance(manifest, dict) else None


def _attribute_spans(
    otlp: bytes, call_keys: set[SpanKey]
) -> tuple[dict[SpanKey, set[str]], set[str], int, set[SpanKey], set[SpanKey]]:
    """``{call span: audit IDs below it}``, the audit IDs also seen elsewhere, the
    count of unusable audit-ID spans, the calls with an HTTP span without one, and the
    calls that a request of their trace may belong to without being shown below them.

    Each audit-ID span goes to its nearest ancestor (or itself) that is a
    recorded tool call. An audit ID is one API request, so a span that carries it
    below no recorded call means the request may belong to someone else.

    A request below no call is known to be made outside a call only when both lead up to
    the same span. Otherwise a span between them was lost or cannot be followed.
    """
    parents: dict[SpanKey, set[str | None]] = {}
    conflicting = 0
    http_only: list[SpanKey] = []
    for span in parse_otlp_json(json.loads(otlp)):
        trace_id = span["trace_id"].lower()
        parent = span["parent_span_id"]
        span_key = (trace_id, span["span_id"].lower())
        parents.setdefault(span_key, set()).add(parent.lower() if parent else None)
        # ``_span_links`` takes the first attribute; two that disagree name two requests.
        ids = [span["attributes"].get(name) for name in k8s_audit.LINK_ATTRIBUTES]
        ids = [i[0] if isinstance(i, list) and len(i) == 1 else i for i in ids if i is not None]
        conflicting += any(i != ids[0] for i in ids)
        if not ids and any(name.startswith("http.") for name in span["attributes"]):
            http_only.append(span_key)

    def call_of(key: SpanKey | None) -> SpanKey | None:
        seen: set[SpanKey] = set()
        while key is not None and key not in seen and len(seen) < MAX_ANCESTOR_DEPTH:
            if key in call_keys:
                return key
            seen.add(key)
            # A span ID reused with two parents has no known ancestry.
            found = parents.get(key, set())
            above = next(iter(found)) if len(found) == 1 else None
            key = (key[0], above) if above else None
        return None

    def top_of(key: SpanKey) -> SpanKey | None:
        """The last span ID that can be reached upwards, exported or not. Every span has at
        most one usable parent, so two ways up that meet end at the same one. ``None`` for
        a cycle or a chain that is too deep."""
        seen: set[SpanKey] = set()
        while key not in seen and len(seen) < MAX_ANCESTOR_DEPTH:
            seen.add(key)
            found = parents.get(key, set())
            above = next(iter(found)) if len(found) == 1 else None
            if not above:
                return key
            key = (key[0], above)
        return None

    links, ambiguous = k8s_audit._span_links(otlp)
    below: dict[SpanKey, set[str]] = {}
    outside: set[str] = set()
    without_id: set[SpanKey] = set()
    elsewhere: dict[str, set[SpanKey | None]] = {}
    for audit_id, spans in links.items():
        for link in spans:
            span_key = (link.trace_id.lower(), link.span_id.lower())
            call = call_of(span_key)
            if call is None:
                outside.add(audit_id)
                elsewhere.setdefault(span_key[0], set()).add(top_of(span_key))
            else:
                below.setdefault(call, set()).add(audit_id)
    for span_key in http_only:
        call = call_of(span_key)
        if call is None:
            elsewhere.setdefault(span_key[0], set()).add(top_of(span_key))
        else:
            without_id.add(call)
    not_placed = {
        call
        for call in call_keys
        if (tops := elsewhere.get(call[0])) and (None in tops or tops != {top_of(call)})
    }
    return below, outside, ambiguous + conflicting, without_id, not_placed


def _judge(
    requests: list[ObservedRequest], blockers: list[str], expected_user: str | None
) -> tuple[Observation, str | None, Authorization, list[str]]:
    """Identity and authorization of a linked call. Only complete evidence allows."""
    reasons = list(blockers)
    identities = {(r.user, r.impersonated_user) for r in requests}
    api_user: str | None = None
    identity: Observation = "unknown"
    if len(identities) == 1 and next(iter(identities))[0] is not None:
        user, impersonated = next(iter(identities))
        api_user = impersonated or user
        identity = "observed"
    else:
        reasons.append("identity_unknown")
    if expected_user is not None and api_user is not None and api_user != expected_user:
        reasons.append("unexpected_user")

    if any(
        r.authorization_decision == "forbid" or r.response_code in (401, 403) for r in requests
    ):
        return identity, api_user, "denied", reasons
    if not all(r.terminal for r in requests):
        reasons.append("incomplete_request")
    if not all(r.authorization_decision == "allow" for r in requests):
        reasons.append("no_allow_decision")
    return identity, api_user, "unknown" if reasons else "allowed", reasons


def bind_tool_calls_to_k8s_audit(
    capsule_dir: Path,
    envelope: dict[str, Any],
    *,
    trusted_public_key_pem: bytes | None,
    audit_log: Path | None = None,
    otlp_trace: Path | None = None,
    expected_user: str | None = None,
) -> BindingReport:
    """Report, per recorded MCP tool call, what the audit evidence shows about it.

    The envelope is verified first with the pinned key and the supplied sources;
    if that fails, every call is ``unknown``. ``expected_user`` is the API user
    the caller says should have acted: any other observed user is not
    ``allowed``. Raises ``FileNotFoundError`` if the capsule has no
    ``tool-calls.jsonl`` and the :mod:`novafabric._capsule_fs` errors for a
    link, special file or oversized file.
    """
    data = read_capsule_file(capsule_dir, "tool-calls.jsonl", max_bytes=MAX_TOOL_CALLS_BYTES)
    records, unreadable = _read_tool_calls(data)
    verification = k8s_audit.verify_k8s_audit_evidence(
        envelope,
        trusted_public_key_pem=trusted_public_key_pem,
        audit_log=audit_log,
        otlp_trace=otlp_trace,
    )

    keys = [_trace_key(record) for record in records]
    namespaces: list[str] = []
    audit_records: dict[str, k8s_audit.AuditRecord] = {}
    below: dict[SpanKey, set[str]] = {}
    outside: set[str] = set()
    without_id: set[SpanKey] = set()
    not_placed: set[SpanKey] = set()
    blockers: list[str] = []
    unusable: str | None = None
    audit: bytes | None = None
    audit_sha256: str | None = None
    otlp_sha256: str | None = None
    if (
        verification.status == "INVALID"
        or _UNTRUSTED.intersection(verification.reasons)
        or trusted_public_key_pem is None
        or audit_log is None
    ):
        unusable = "audit_evidence_not_verified"
    else:
        derivation, _ = k8s_audit._open_envelope(envelope, trusted_public_key_pem)
        namespaces = derivation.namespaces
        audit_records = {r.audit_id: r for r in derivation.records}
        # The sources are read a second time here, so check they are still the verified bytes.
        audit = k8s_audit._read_source(audit_log, k8s_audit.MAX_AUDIT_BYTES)
        if k8s_audit._digest(audit) != derivation.audit_source:
            audit = None
            unusable = "audit_evidence_not_verified"
        elif derivation.otlp_source is None or otlp_trace is None:
            audit_sha256 = derivation.audit_source.sha256
            unusable = "no_trace_source"
        else:
            otlp = k8s_audit._read_source(otlp_trace, k8s_audit.MAX_OTLP_BYTES)
            if k8s_audit._digest(otlp) != derivation.otlp_source:
                audit = None
                unusable = "audit_evidence_not_verified"
            else:
                audit_sha256 = derivation.audit_source.sha256
                otlp_sha256 = derivation.otlp_source.sha256
                below, outside, ambiguous, without_id, not_placed = _attribute_spans(
                    otlp, {k for k in keys if k}
                )
                if ambiguous or any(getattr(derivation.coverage, name) for name in _GAPS):
                    blockers.append("audit_evidence_has_gaps")
    if unreadable:
        blockers.append("unreadable_tool_call_lines")

    shared: dict[str, int] = {}
    for audit_ids in below.values():
        for audit_id in audit_ids:
            shared[audit_id] = shared.get(audit_id, 0) + 1

    calls: list[ToolCallBinding] = []
    for record, key in zip(records, keys):
        audit_ids = below.get(key, set()) if key else set()
        reason: str | None = unusable
        if reason is None:
            if key is None:
                reason = "no_trace_context"
            elif keys.count(key) > 1:
                reason = "ambiguous_trace_context"
            elif not audit_ids:
                reason = "no_audit_id_for_call"
            elif any(shared[a] > 1 for a in audit_ids):
                reason = "audit_id_shared_between_calls"
            elif audit_ids & outside:
                reason = "audit_id_outside_call"
            elif not audit_ids <= audit_records.keys():
                # Absent from the log, or outside the authorized namespaces.
                reason = "audit_id_not_in_evidence"

        requests: list[ObservedRequest] = []
        identity: Observation = "unknown"
        api_user: str | None = None
        authorization: Authorization = "unknown"
        reasons = [reason] if reason else []
        if reason is None:
            requests = [
                ObservedRequest(
                    **audit_records[a].model_dump(include=set(ObservedRequest.model_fields))
                )
                for a in sorted(audit_ids)
            ]
            call_blockers = list(blockers)
            if key in without_id:
                call_blockers.append("request_without_audit_id")
            if key in not_placed:
                call_blockers.append("request_not_placed")
            stated = _stated_namespaces(record)
            if any(r.namespace != name for r in requests for name in stated):
                call_blockers.append("namespace_mismatch")
            elif not stated and len(namespaces) > 1:
                # Which of the namespaces the call was meant for is not known.
                call_blockers.append("namespace_not_stated")
            identity, api_user, authorization, reasons = _judge(
                requests, call_blockers, expected_user
            )

        mcp = record["mcp"]
        calls.append(
            ToolCallBinding(
                tool_call_id=_string(record.get("tool_call_id")),
                jsonrpc_request_id=_string(mcp.get("request_id")),
                server_name=_string(mcp.get("server_name")),
                tool_name=_string(record.get("tool_name")),
                tool_status=_string(record.get("status")),
                trace_id=key[0] if key else None,
                span_id=key[1] if key else None,
                correlation="linked" if requests else "unknown",
                identity=identity,
                api_user=api_user,
                authorization=authorization,
                reasons=reasons,
                requests=requests,
            )
        )

    matched_ids = {r.audit_id for call in calls for r in call.requests}
    return BindingReport(
        run_id=_run_id(capsule_dir),
        tool_calls_sha256=hashlib.sha256(data).hexdigest(),
        audit_evidence=verification,
        namespaces=namespaces,
        unreadable_tool_call_lines=unreadable,
        calls=calls,
        caveats=list(CAVEATS),
        maturity="experimental",
        audit_coverage=None if audit is None else _count_events(audit, matched_ids),
        audit_log_sha256=audit_sha256,
        otlp_trace_sha256=otlp_sha256,
    )
