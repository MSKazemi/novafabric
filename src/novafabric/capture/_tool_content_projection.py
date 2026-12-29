"""Project a tool-call record through a run's content policy (internal, experimental).

The tool-record counterpart of :mod:`novafabric.capture._content_projection`,
called by :meth:`~novafabric.capture.capsule.CapsuleWriter.append_tool_call`
before anything else the writer does with a record, and only for a run whose
policy is not the legacy one. For a legacy run nothing here is imported.

What a projected record keeps
-----------------------------
*Minimized*, or *full* without a usable key:

* ids, timing, tool name, version, provider, transport, mutation class, status
  and the other call metadata, when each is a number, a boolean, null or a
  short string; a provider, a server name or an endpoint that is a URL keeps what
  the endpoint of a model call does; a name loses its query, and a reference to a
  schema its query and user info;
* ``arguments`` as an empty object and ``result`` as null;
* ``error.type`` when it is an identifier, with ``error.message`` replaced by the
  withheld marker;
* the ``mcp`` block with both envelopes emptied;
* the structural extensions in :data:`STRUCTURAL_EXTENSIONS`, when short;
* the result codec ``not-servable``, with the fixed
  :data:`~novafabric.capture._tool_codec.WITHHELD_TOOL_REASON`;
* the :data:`~novafabric.capture._tool_codec.CONTENT_EXT` block: with a
  key, ``arguments_digest``, ``result_digest`` and one ``withheld_digest`` over
  every other withheld value, plus the names of the withheld fields.

Everything else is withheld, the unkeyed argument, result and payload digests
included: a field or extension this module does not list is never kept.

*Full* with a usable key: the record is stored as the hook built it, with the
block (``arguments_digest``, ``result_digest``) beside it.

Failure follows the model-call projection: no key means no commitments, a record
that cannot be projected becomes a skeleton, and
:class:`~novafabric.capture._content_projection.ContentProjectionError` (a fixed
message) is raised only when not even that can be built.

Pure functions over the record: no IO, no logging.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from novafabric.capture import _tool_codec as codec
from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import (
    MAX_LABEL_CHARS,
    MAX_NAME_CHARS,
    PROJECTION_VERSION,
    REASON_PROJECTION_FAILED,
    WITHHELD_TEXT,
    ContentProjectionError,
    _committer,
    _endpoint,
    _error_type,
    _label,
    _name_withheld,
    _structural,
    _without_parameters,
)
from novafabric.capture._hold import (
    HOLD_ERROR_TYPE_EXT,
    HOLD_EXECUTED_EXT,
    HOLD_EXT,
    HOLD_FAIL_MODE_EXT,
    HOLD_WAITED_MS_EXT,
)
from novafabric.capture._record_names import extension_name, field_name
from novafabric.capture._tool_codec import CONTENT_EXT, WITHHELD_TOOL_REASON

__all__ = [
    "ARGUMENTS_DOMAIN",
    "RESULT_DOMAIN",
    "STRUCTURAL_EXTENSIONS",
    "WITHHELD_TOOL_DOMAIN",
    "apply_tool_content_policy",
]

#: Commitment over ``{"value": arguments, "digest": the recorded unkeyed digest}``.
ARGUMENTS_DOMAIN: Final[str] = "native.tool_call.arguments.v1"
#: The same for the result.
RESULT_DOMAIN: Final[str] = "native.tool_call.result.v1"
#: Commitment over every other withheld value: a mapping of field name to value.
WITHHELD_TOOL_DOMAIN: Final[str] = "native.tool_call.withheld.v1"

#: Extensions that describe the call rather than carry its content.
STRUCTURAL_EXTENSIONS: Final[frozenset[str]] = frozenset({
    codec.TOOL_SURFACE_EXT,
    codec.QUALNAME_EXT,
    codec.WITHIN_TOOL_CALL_EXT,
    codec.NESTED_RECORDS_EXT,
    codec.IGNORED_ARGUMENTS_EXT,
    codec.EXCEPTION_BUILTIN_EXT,
    codec.LANGCHAIN_SEAM_EXT,
    codec.OPENAI_AGENTS_SEAM_EXT,
    "io.novafabric.langchain_tool_call_id",
    "io.novafabric.langchain_tool_class",
    "io.novafabric.langchain_result_kind",
    "io.novafabric.openai_agents_call_id",
    "io.novafabric.openai_agents_tool_class",
    "io.novafabric.adk_function_call_id",
    "io.novafabric.adk_tool_class",
    "io.novafabric.pydantic_ai_tool_call_id",
    "io.novafabric.pydantic_ai_toolset_class",
    "io.novafabric.smolagents.outcome_scope",
    "io.novafabric.smolagents.requested_only",
    "io.novafabric.smolagents.managed_agent",
    "io.novafabric.smolagents.code_execution",
    "io.novafabric.capture_method",
    "io.novafabric.mcp_protocol_version",
    # Which connection of the process the call was made on: a count, not content.
    "io.novafabric.mcp_session",
    # A digest of the server's own definition, not of anything the run sent or got.
    codec.MCP_TOOL_DEFINITION_EXT,
    "io.novafabric.transport_kind",
    codec.RECORD_TRUNCATED_EXT,
    "io.novafabric.replay_placeholder",
    HOLD_EXT,
    HOLD_EXECUTED_EXT,
    HOLD_FAIL_MODE_EXT,
    HOLD_WAITED_MS_EXT,
    HOLD_ERROR_TYPE_EXT,
})

_TEXT: Final[tuple[str, ...]] = (
    "schema_version",
    "tool_call_id",
    "parent_span_id",
    "started_at",
    "finished_at",
    "tool_name",
    "tool_version",
    "tool_provider",
    "transport",
    "mutation_class",
    "status",
)
#: Fields kept when their value is structural.
_OPTIONAL_STRUCTURAL: Final[frozenset[str]] = frozenset({
    "agent_call_id",
    "mutates",
    "duration_ms",
    "log_level",
    "log_level_source",
    "retries",
    "cache_hit",
    "latency_ms",
    "bytes_in",
    "bytes_out",
    # The fields of a multi-round-trip exchange leg.
    "kind",
    "mcp_method",
    "mcp_exchange_id",
    "round",
    "direction",
    "mcp_protocol_version",
})
#: ``tool_provider`` schemes NovaFabric writes itself: what follows is a module, a class or
#: the name of an MCP server, not an address.
_NAME_SCHEMES: Final[frozenset[str]] = frozenset({
    "google-adk", "langchain", "mcp", "openai-agents", "pydantic-ai", "python",
})
#: References to a schema: kept without a URL's user info and query.
_SCHEMA_REFS: Final[frozenset[str]] = frozenset({"arguments_schema_ref", "result_schema_ref"})
_COST_KEYS: Final[frozenset[str]] = frozenset({"currency", "amount", "unit_count", "unit_kind"})
_MCP_TEXT: Final[tuple[str, ...]] = ("server_name", "server_version", "method", "request_id")

Commit = Callable[[Any, str], str]


def _text(value: Any) -> str:
    return value if isinstance(value, str) and len(value) <= MAX_NAME_CHARS else WITHHELD_TEXT


def _own_name(value: Any) -> str:
    """The name of a module, a class or an MCP server; one that is a URL is an address."""
    text = _text(value)
    if "://" in text:
        return _endpoint(text) or WITHHELD_TEXT
    return _without_parameters(text)


def _provider(value: Any) -> str:
    text = _text(value)
    scheme, separator, name = text.partition("://")
    if not separator:
        return text
    if scheme in _NAME_SCHEMES:
        return f"{scheme}://{_own_name(name)}"
    return _endpoint(text) or WITHHELD_TEXT


def _new_block(policy: RunContentPolicy, *, stored: bool, commit: Commit | None) -> dict[str, Any]:
    return {
        "version": PROJECTION_VERSION,
        "retention": policy.retention.value,
        "content_stored": stored,
        "alg": "hmac-sha256",
        "key_id": policy.key_id if commit is not None else None,
    }


def _commit_content(
    block: dict[str, Any], record: Mapping[str, Any], commit: Commit | None
) -> None:
    """``arguments_digest`` and ``result_digest``.

    A level that records no payloads leaves an unkeyed digest instead of the
    value, so the commitment covers both: two different calls never commit alike.
    """
    if commit is None or "arguments" not in record:
        return
    raw = record.get("extensions")
    extensions = raw if isinstance(raw, dict) else {}
    for name, digest_name, domain in (
        ("arguments", codec.ARGUMENTS_DIGEST_EXT, ARGUMENTS_DOMAIN),
        ("result", codec.RESULT_DIGEST_EXT, RESULT_DOMAIN),
    ):
        committed = {"value": record.get(name), "digest": extensions.get(digest_name)}
        block[f"{name}_digest"] = commit(committed, domain)


def _envelope_content(envelope: Any) -> Any:
    """A JSON-RPC envelope without what differs between two identical calls."""
    if not isinstance(envelope, dict):
        return envelope
    kept = {k: v for k, v in envelope.items() if k not in ("id", "jsonrpc")}
    params = kept.get("params")
    if isinstance(params, dict):
        kept["params"] = {k: v for k, v in params.items() if k != "_meta"}
    return kept


def _mcp_block(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **{name: _text(value.get(name)) for name in _MCP_TEXT},
        "server_name": _own_name(value.get("server_name")),
        "envelope": {},
        "response_envelope": None,
    }


def _withheld_error(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": _error_type(value.get("type")) or "Error",
        "message": WITHHELD_TEXT,
        "traceback_ref": None,
    }


def _minimized(
    record: Mapping[str, Any], block: dict[str, Any], commit: Commit | None
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    withheld: list[str] = []
    values: dict[str, Any] = {}

    def withhold(name: str, value: Any, *, listed: str | None = None) -> None:
        withheld.append(name if listed is None else listed)
        values[name] = value

    for key, value in record.items():
        if key == "arguments":
            out[key] = {}
            if value not in ({}, None):
                withheld.append(key)  # committed as arguments_digest
        elif key == "result":
            out[key] = None
            if value is not None:
                withheld.append(key)  # committed as result_digest
        elif key in _TEXT:
            out[key] = _provider(value) if key == "tool_provider" else _text(value)
            if out[key] != value:
                withhold(key, value)
        elif key in _OPTIONAL_STRUCTURAL and _structural(value):
            out[key] = value
        elif key in _SCHEMA_REFS:
            short = isinstance(value, str) and len(value) <= MAX_NAME_CHARS
            out[key] = (_without_parameters(value) or None) if short else None
            if out[key] != value:
                withhold(key, value)
        elif key == "cost" and isinstance(value, dict) and set(value) <= _COST_KEYS \
                and all(_structural(v) for v in value.values()):
            out[key] = dict(value)
        elif key == "endpoint" and _endpoint(value) is not None:
            out[key] = _endpoint(value)
            if out[key] != value:
                withhold("endpoint", value)
        elif key == "error":
            out[key] = _withheld_error(value) if isinstance(value, dict) else None
            if value is not None:
                withhold("error.message", value)
        elif key == "mcp" and isinstance(value, dict):
            out[key] = _mcp_block(value)
            envelopes = {
                name: _envelope_content(value.get(name))
                for name in ("envelope", "response_envelope")
            }
            extra = {
                k: v for k, v in value.items()
                if k not in (*_MCP_TEXT, "envelope", "response_envelope")
            }
            server = value.get("server_name")
            if isinstance(server, str) and out[key]["server_name"] != server:
                extra["server_name"] = server
            withhold("mcp.envelopes", {**envelopes, **extra})
        elif key != "extensions":
            withhold(key, value, listed=field_name(key))

    extensions: dict[str, Any] = {}
    raw = record.get("extensions")
    if isinstance(raw, dict):
        for name, value in raw.items():
            if name in STRUCTURAL_EXTENSIONS and _structural(value):
                extensions[name] = value
            elif name not in (codec.RESULT_CODEC_EXT, codec.NOT_SERVABLE_REASON_EXT):
                withhold(f"extensions.{name}", value, listed=extension_name(name))
            else:
                values[f"extensions.{name}"] = value  # replaced below, still committed
    elif raw is not None:
        withhold("extensions", raw)
    if "tool_name" in record:
        extensions[codec.RESULT_CODEC_EXT] = codec.CODEC_NOT_SERVABLE
        extensions[codec.NOT_SERVABLE_REASON_EXT] = WITHHELD_TOOL_REASON
    _commit_content(block, record, commit)
    _name_withheld(block, withheld)
    if commit is not None:
        block["withheld_digest"] = commit(values, WITHHELD_TOOL_DOMAIN)
    extensions[CONTENT_EXT] = block
    out["extensions"] = extensions
    return out


def _project(record: dict[str, Any], policy: RunContentPolicy) -> dict[str, Any]:
    commit = _committer(policy)
    if policy.retention is ContentRetention.FULL and commit is not None:
        block = _new_block(policy, stored=True, commit=commit)
        _commit_content(block, record, commit)
        extensions = record.get("extensions")
        kept = dict(extensions) if isinstance(extensions, dict) else {}
        return {**record, "extensions": {**kept, CONTENT_EXT: block}}
    block = _new_block(policy, stored=False, commit=commit)
    if commit is None:
        block["omitted"] = policy.key_unavailable or REASON_PROJECTION_FAILED
    return _minimized(record, block, commit)


def _skeleton(record: Any, policy: RunContentPolicy) -> dict[str, Any]:
    source: Mapping[str, Any] = record if isinstance(record, dict) else {}

    def short(key: str) -> str:
        return _label(source.get(key)) or WITHHELD_TEXT

    def one_of(key: str, allowed: tuple[str, ...], default: str) -> str:
        value = source.get(key)
        return value if isinstance(value, str) and value in allowed else default

    duration = source.get("duration_ms")
    mutates = source.get("mutates")
    out: dict[str, Any] = {
        key: short(key)
        for key in (
            "schema_version", "tool_call_id", "parent_span_id", "started_at", "finished_at",
            "tool_name", "tool_version",
        )
    }
    out["tool_provider"] = _provider(_label(source.get("tool_provider")))
    out.update({
        "duration_ms": duration if type(duration) is int else 0,
        "transport": one_of(
            "transport",
            ("mcp", "http", "grpc", "shell", "python", "filesystem", "non-mcp"),
            "non-mcp",
        ),
        "mutates": mutates if isinstance(mutates, bool) else True,
        "mutation_class": one_of(
            "mutation_class",
            ("none", "read-only", "idempotent-write", "non-idempotent-write",
             "external-side-effect", "unknown"),
            "unknown",
        ),
        "arguments": {},
        "arguments_schema_ref": None,
        "result": None,
        "result_schema_ref": None,
        "status": one_of("status", ("success", "error", "timeout", "denied"), "error"),
        "agent_call_id": None,
    })
    if out["status"] != "success":
        out["error"] = {"type": "Error", "message": WITHHELD_TEXT, "traceback_ref": None}
    if out["transport"] == "mcp":
        raw_mcp = source.get("mcp")
        given: Mapping[str, Any] = raw_mcp if isinstance(raw_mcp, dict) else {}
        out["mcp"] = {
            **{name: _label(given.get(name)) or WITHHELD_TEXT for name in _MCP_TEXT},
            "server_name": _own_name(_label(given.get("server_name"))),
            "envelope": {},
            "response_envelope": None,
        }
    extensions: dict[str, Any] = {}
    raw = source.get("extensions")
    if isinstance(raw, dict):
        for name in sorted(STRUCTURAL_EXTENSIONS):
            value = raw.get(name)
            if isinstance(value, bool) or (
                isinstance(value, str) and 0 < len(value) <= MAX_LABEL_CHARS
            ):
                extensions[name] = value
    if "tool_name" in source:
        extensions[codec.RESULT_CODEC_EXT] = codec.CODEC_NOT_SERVABLE
        extensions[codec.NOT_SERVABLE_REASON_EXT] = WITHHELD_TOOL_REASON
    else:  # an exchange leg: keep its own fields, invent no tool call
        out = {
            key: _text(value) if key in _TEXT else value
            for key, value in source.items()
            if key in _TEXT or (key in _OPTIONAL_STRUCTURAL and _structural(value))
        }
    block = _new_block(policy, stored=False, commit=None)
    block["omitted"] = REASON_PROJECTION_FAILED
    extensions[CONTENT_EXT] = block
    out["extensions"] = extensions
    return out


def apply_tool_content_policy(
    record: dict[str, Any], policy: RunContentPolicy
) -> tuple[dict[str, Any], str | None]:
    """The record to store under *policy*, and why its content was omitted (if it was).

    A legacy policy returns *record* itself, untouched. The contract is that of
    :func:`~novafabric.capture._content_projection.apply_content_policy`.
    """
    if policy.is_legacy:
        return record, None
    try:
        projected = _project(record, policy)
    except Exception:  # noqa: BLE001 -- fail closed: nothing of the record's content is kept
        try:
            return _skeleton(record, policy), REASON_PROJECTION_FAILED
        except Exception:  # noqa: BLE001
            raise ContentProjectionError("a tool-call record could not be projected") from None
    return projected, (None if policy.has_key else policy.key_unavailable)
