"""Pydantic models for the three new capsule event JSONL streams.

These models are written to:
- ``file_events.jsonl``    — file I/O operations performed by the agent
- ``network_events.jsonl`` — external network egress captured by wire-level hooks
- ``human_approvals.jsonl`` — structured human approval records from maker-checker

Design principle: all models are additive and optional-first so that they can
be extended without breaking existing capsules (ADR-0039 / additive schema rule).
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Literal
from urllib.parse import unquote_plus

from pydantic import BaseModel, Field, field_validator

from novafabric.capture._url_params import (
    CODE_MIN_CHARS,
    NESTED_CREDENTIAL_PARAMS,
    RECORDED_CREDENTIAL_PARAMS,
    flat_name,
    innermost_name,
)

#: ``scheme://`` followed by an authority that holds an ``@``: everything up to
#: the last ``@`` before the path, query or fragment is userinfo.
_USERINFO = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*://)[^/?#]*@")


def url_without_userinfo(url: str) -> str:
    """*url* with any ``user:password@`` removed from its authority. Never raises.

    A client given ``https://user:secret@host/v1`` (an LLM gateway behind basic
    auth, a token passed as the user name) keeps the credential in the request
    URL. No secret-scanner rule matches a low-entropy password there, so it is
    removed before the URL is recorded. Everything else is kept byte for byte.
    """
    return _USERINFO.sub(r"\1", url, count=1) if "@" in url else url


def url_without_query(url: str) -> str:
    """*url* without userinfo, query and fragment: what is kept of a redirect target.

    A server writes a ``Location`` header, so its parameter names are not ours to
    list: a one-time ticket or a signature can sit under any of them. Never raises.
    """
    return url_without_userinfo(url).partition("#")[0].partition("?")[0]


def url_without_parameters(url: str) -> str:
    """:func:`url_without_query`, also without the ``;name=value`` of a path segment.

    What a network event keeps below a payload capture level: a query can hold a search
    text. Scheme, host, port and path say where the request went. Never raises.
    """
    return _PATH_PARAMETERS.sub("", url_without_query(url))


_PATH_PARAMETERS = re.compile(r";[^/]*")
_URL_CREDENTIAL_MARKER = "[REDACTED:url-credential]"


def _names_credential(name: str, value_chars: int) -> bool:
    name = flat_name(unquote_plus(name).lower())
    if name == "code":
        return value_chars >= CODE_MIN_CHARS
    return name in RECORDED_CREDENTIAL_PARAMS or innermost_name(name) in NESTED_CREDENTIAL_PARAMS


def _masked_parameter(parameter: str) -> str:
    """*parameter* (what stands between two ``&``) with a credential value masked.

    Some servers also separate with ``;``, and a URL copied out of HTML or XML with
    ``&amp;``, so a name is read after a ``;`` too. The value is all that follows: whether
    a ``;`` in it ends it is the server's choice.
    """
    start = 0
    while True:
        end = parameter.find(";", start)
        equals = parameter.find("=", start, end if end >= 0 else len(parameter))
        value_chars = len(parameter) - equals - 1
        if equals >= 0 and value_chars and _names_credential(parameter[start:equals], value_chars):
            break
        if end < 0:
            return parameter
        start = end + 1
    # Imported here: the scanner is not needed to load the event models.
    from novafabric.capture.secrets import redact_secrets_in_text

    # A value the pack masks whole is left for the finalize scan, which names the
    # rule and lists the finding in the redaction proof.
    # ``url-credential`` is this same mask as a scanner rule, so it is not a reason
    # to leave the value here.
    kept = parameter[: equals + 1]
    probe = redact_secrets_in_text(f"?{parameter}")
    marker = r"\[REDACTED:(?!url-credential\])[a-z0-9\-]+\]"
    if re.fullmatch(re.escape(f"?{kept}") + marker, probe):
        return parameter
    return kept + _URL_CREDENTIAL_MARKER


def _url_for_record(url: str) -> str:
    """*url* as a capsule keeps it: no userinfo, and no credential query value.

    A gateway key or a SAS signature in ``?api-key=``/``?sig=`` has no shape a
    scanner rule matches, so it is masked by its parameter name. Never raises.
    """
    url = url_without_userinfo(url)
    head, question, tail = url.partition("?")
    if not question:
        return url
    query, fragment_mark, fragment = tail.partition("#")
    masked = "&".join(_masked_parameter(p) for p in query.split("&"))
    return f"{head}?{masked}{fragment_mark}{fragment}"


class FileEvent(BaseModel):
    """One file I/O operation performed by the agent during a run."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str  # ISO 8601
    operation: Literal["read", "write", "append", "delete", "mkdir", "listdir", "stat"]
    path: str  # absolute path (PII: may be redacted)
    size_bytes: int | None = None
    success: bool = True
    error: str | None = None
    agent_id: str | None = None


class NetworkEvent(BaseModel):
    """One external network egress event captured from wire-level hooks."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    method: str  # GET, POST, etc.
    #: Without userinfo and credential query values; the rest is secret-scanned. The
    #: recorder drops the whole query below ``forensic``.
    url: str
    host: str
    port: int | None = None
    status_code: int | None = None
    response_size_bytes: int | None = None
    duration_ms: float | None = None
    library: str  # "requests", "httpx", "httpx2", "aiohttp", "urllib3"
    is_ai_api: bool = False  # True if host matches known AI API endpoints

    @field_validator("url")
    @classmethod
    def _drop_credentials(cls, value: str) -> str:
        return _url_for_record(value)


class HumanApprovalEvent(BaseModel):
    """A structured human approval record from the maker-checker workflow."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    approver_id: str  # identity of the human approver
    action: Literal["proposed", "approved", "rejected", "bypassed"]
    target_run_id: str  # run being approved
    rationale: str | None = None
    policy_version: str | None = None
    seal_bundle_path: str | None = None  # path to NovaSeal bundle if signed


#: Top-level key of an approval record NovaFabric did not observe: who states it.
STATED_BY_KEY = "stated_by"


def approval_stated_by(record: object) -> str | None:
    """Who states approval *record*, or ``None`` when nothing says it was not observed.

    A stated record is kept and shown, and no report or count treats it as an
    approval: NovaFabric did not see anyone decide.
    """
    value = record.get(STATED_BY_KEY) if isinstance(record, dict) else None
    return None if value is None else str(value)


# ---------------------------------------------------------------------------
# Extended span taxonomy (gap-011, ADR-0082)
#
# Eight new ``CapsuleEventType`` members are backed by the six event models
# below. Each is additive and optional-first, following the same construction
# pattern as the models above. Per ADR-0021 and src-210, identifiers / digests /
# scores / counts are captured by default (bounded, non-sensitive), while raw
# *content* payloads are opt-in (default ``None``) so per-event size stays
# bounded and no sensitive material is logged unless the operator enables it.
# ---------------------------------------------------------------------------


class StateTransitionEvent(BaseModel):
    """Working-memory state before/after a single agent step (src-109).

    Digests are always present (content-addressed, bounded); the raw
    ``state_before``/``state_after`` payloads are opt-in (ADR-0021).
    """

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str  # ISO 8601
    step_index: int
    state_digest_before: str  # e.g. "sha256:…"
    state_digest_after: str
    agent_id: str | None = None
    # Opt-in content (ADR-0021): populated only when content capture is enabled.
    state_before: dict[str, Any] | None = None
    state_after: dict[str, Any] | None = None


class MemoryOperationEvent(BaseModel):
    """A memory read/write/update/delete with relevance/freshness (src-109)."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    operation: Literal["read", "write", "update", "delete"]
    memory_key: str
    relevance_score: float | None = None
    freshness_seconds: float | None = None
    agent_id: str | None = None
    # ADR-0143 P1 — memory provenance (additive, all optional: a capsule is
    # valid without this facet). `origin_run_id` is the run that WROTE the
    # value being read; it is what makes a poisoned-read back-trace possible.
    # It is deliberately not derived from `run_id`: on a read they differ, and
    # defaulting them equal would make every read look self-sourced.
    origin_run_id: str | None = None
    origin_memory_key: str | None = None
    origin_timestamp_utc: str | None = None
    # Opt-in content (ADR-0021).
    value: Any | None = None


class GuardrailEvent(BaseModel):
    """A guardrail check that fired during a run (src-203, OpenInference)."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    guardrail_name: str
    outcome: Literal["passed", "blocked", "modified", "error"]
    category: str | None = None
    score: float | None = None
    agent_id: str | None = None
    # Opt-in content (ADR-0021).
    details: dict[str, Any] | None = None


class EvaluatorEvent(BaseModel):
    """An in-trace evaluator/scorer result (src-203, OpenInference)."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    evaluator_name: str
    score: float | None = None
    label: str | None = None
    passed: bool | None = None
    dataset_id: str | None = None
    agent_id: str | None = None
    # Opt-in content (ADR-0021).
    rationale: str | None = None


class RerankedDocument(BaseModel):
    """One document in a reranker result (bounded; content opt-in)."""

    document_id: str
    score: float | None = None
    rank: int | None = None
    # Opt-in content (ADR-0021).
    content: str | None = None


class RerankerEvent(BaseModel):
    """A reranker that reordered retrieved documents (src-203)."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    reranker_model: str
    input_count: int | None = None
    output_count: int | None = None
    documents: list[RerankedDocument] = Field(default_factory=list)
    agent_id: str | None = None


class RetrievedDocument(BaseModel):
    """One document returned by a vector-DB query (bounded; content opt-in).

    The pin fields (ADR-0153 D3 / NF-215) identify the *exact retrieved
    version* of a source so that a later content change — drift or a
    PoisonedRAG-class injection — is detectable offline. All four are optional
    with ``None`` defaults: a document captured before ADR-0153 stays valid and
    unchanged, and an unpinned document means "unknown", never "unmodified"
    (see ``novafabric.retrieval.source_pin``).
    """

    document_id: str
    score: float | None = None
    # Opt-in content (ADR-0021).
    content: str | None = None
    # ── NF-215 source-integrity pin (additive, optional) ──
    #: ``sha256:`` digest of the exact retrieved body. The body itself is never
    #: stored through this field — that stays behind the ``content`` opt-in.
    content_hash: str | None = None
    #: When this version was observed, ISO 8601.
    retrieved_at: str | None = None
    #: Retriever/store-declared version identifier, when the store exposes one.
    source_version: str | None = None
    #: HTTP entity tag, when the document came from an HTTP-addressable source.
    etag: str | None = None


class VectorRetrievalEvent(BaseModel):
    """A vector-DB retrieval span (src-113, OpenLLMetry).

    Covers Pinecone/Qdrant/Chroma/Weaviate and similar stores. Document
    identifiers and scores are bounded and captured by default; document
    ``content`` is opt-in (ADR-0021).
    """

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    capsule_id: str
    timestamp_utc: str
    vector_store: str  # "pinecone" | "qdrant" | "chroma" | "weaviate" | …
    operation: Literal["query", "upsert", "delete"] = "query"
    collection: str | None = None
    top_k: int | None = None
    returned_count: int | None = None
    duration_ms: float | None = None
    status: Literal["ok", "error"] = "ok"
    error: str | None = None
    documents: list[RetrievedDocument] = Field(default_factory=list)
    agent_id: str | None = None
