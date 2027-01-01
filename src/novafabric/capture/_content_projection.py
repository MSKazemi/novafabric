"""Project a model-call record through a run's content policy (internal, experimental).

This module projects model-call records (``model-calls.jsonl``); tool-call records
are projected by :mod:`novafabric.capture._tool_content_projection`. An adapter's own
stream (``a2a-tasks.jsonl``, ``bedrock-traces.jsonl``) has no schema here, so the adapter
names the fields that hold content and :func:`apply_stream_content_policy` projects them.

:func:`apply_content_policy` is called by
:meth:`~novafabric.capture.capsule.CapsuleWriter.append_model_call` before
anything else the writer does with a record (media references, nesting marks,
the append itself), and only for a run whose policy is not the legacy one
(:mod:`novafabric.capture._content_policy`). For a legacy run the record is
returned untouched. The ``urllib.request`` hook also calls it, for a legacy run
below ``forensic``, so that its records hold no content.

What a projected record keeps
-----------------------------
*Minimized* (:attr:`ContentRetention.MINIMIZED`), or *full* without a usable key:

* the envelope and call metadata the schema requires, when each value is a
  number, a boolean, null or a short string: ids, timing, status, provider and
  model names, operation name, token counts, sampling parameters, finish
  reasons, the response id;
* of the endpoint, the scheme, host and port, and the words of a known API route
  (:data:`ROUTE_WORDS`); any other path segment becomes :data:`WITHHELD_TEXT`, and
  query, fragment and user info are left out;
* the token counts under the names NovaFabric defines, and under ``extra`` those
  whose name is a plain ``snake_case`` word;
* ``gen_ai.request.messages`` and ``gen_ai.response.choices`` as empty arrays;
* ``error.type`` when it is an identifier, as the name of an exception class or a
  provider's error code is, with ``error.message`` replaced by :data:`WITHHELD_TEXT`;
* the structural extensions in :data:`STRUCTURAL_EXTENSIONS`, when short;
* the :data:`CONTENT_EXT` block: per message its role and character count, per
  choice its index, finish reason and character count, per tool-call request
  its id and name, each with a keyed commitment when the run has a key, the
  names of every other field that was withheld (a name NovaFabric does not
  define reads :data:`OTHER_NAME`), and (with a key) one
  ``withheld_digest`` committing to the values of all those other fields, so
  two records that differ only there do not compare equal.

Everything else is withheld: a field or extension this module does not list is
never kept, so a content-bearing field added to a hook later is withheld by
default. How a streamed reply was delivered (:data:`DELIVERY_FIELDS`,
:data:`DELIVERY_EXTENSIONS`: where each chunk was cut, chunk count, time to the
first token) is withheld too, since the cuts are lengths of the content, and is
left out of ``withheld_digest``: two runs that received the same reply cut
differently commit to the same values.

*Full* with a usable key (:attr:`ContentRetention.FULL`): the record is stored
as the hook built it, with the :data:`CONTENT_EXT` block beside it.

Failure
-------
A run without a usable key stores neither content nor commitments: the block
says ``"omitted"`` with the policy's fixed reason and has no ``key_id``. If
projecting a record raises, the record is replaced by a skeleton that keeps only
short envelope values and says ``"omitted": "projection failed"``; nothing from
the exception reaches the record or a log. If even the skeleton cannot be built,
:class:`ContentProjectionError` (a fixed message) is raised, so the hook drops
the record and counts the drop. The workload is never affected.

Keyed commitments
-----------------
64 uppercase hex characters: HMAC-SHA-256 under the installation's
content-digest key (:func:`~novafabric.capture.content_digest.keyed_digest`),
domain-separated per kind (:data:`MESSAGE_DOMAIN`, :data:`CHOICE_DOMAIN`,
:data:`TOOL_ARGUMENTS_DOMAIN`, :data:`WITHHELD_DOMAIN`). A string is committed as
its UTF-8 bytes; any other value as JSON with sorted keys, ``,``/``:`` separators
and non-ASCII kept.
Two commitments are comparable only under the same ``key_id`` and ``version``.

Pure functions over the record: no IO, no logging.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable, Collection, Mapping
from datetime import date
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._jsonable import json_default
from novafabric.capture._record_names import OTHER_NAME, extension_name, field_name
from novafabric.capture._request_digests import read_digests
from novafabric.capture._tool_codec import CONTENT_EXT
from novafabric.capture.hooks._otel_genai import REQUEST_SETTINGS_EXT

__all__ = [
    "CHOICE_DOMAIN",
    "CONTENT_EXT",
    "DELIVERY_EXTENSIONS",
    "DELIVERY_FIELDS",
    "MAX_LABEL_CHARS",
    "MAX_NAME_CHARS",
    "MAX_SUMMARY_ITEMS",
    "MESSAGE_DOMAIN",
    "NOT_RECORDED_TEXT",
    "OTHER_NAME",
    "PROJECTION_VERSION",
    "REASON_PROJECTION_FAILED",
    "ROUTE_WORDS",
    "STREAM_DOMAIN",
    "STRUCTURAL_EXTENSIONS",
    "TOOL_ARGUMENTS_DOMAIN",
    "WITHHELD_DOMAIN",
    "WITHHELD_TEXT",
    "ContentProjectionError",
    "apply_content_policy",
    "apply_stream_content_policy",
    "project_entry",
]

#: Version of the block, its commitment domains and its canonical encoding.
PROJECTION_VERSION: Final[int] = 1

MESSAGE_DOMAIN: Final[str] = "native.model_call.message.v1"
#: A choice is committed as ``{"index", "finish_reason", "message"}``, as recorded.
CHOICE_DOMAIN: Final[str] = "native.model_call.choice.v1"
TOOL_ARGUMENTS_DOMAIN: Final[str] = "native.model_call.tool_call.arguments.v1"
#: Commitment over every other withheld field: a mapping of field name to its value.
WITHHELD_DOMAIN: Final[str] = "native.model_call.withheld.v1"
#: A withheld field of an adapter's stream or of an event, committed as ``{"field", "value"}``.
STREAM_DOMAIN: Final[str] = "native.adapter_stream.content.v1"

#: Value written in place of a required text field whose content is withheld.
WITHHELD_TEXT: Final[str] = "(withheld)"
#: What a run without a content policy writes for an error message below ``forensic``.
NOT_RECORDED_TEXT: Final[str] = "(not recorded at this capture level)"
REASON_PROJECTION_FAILED: Final[str] = "projection failed"

#: Longest model name, id or URL kept; a longer one is withheld.
MAX_NAME_CHARS: Final[int] = 256
#: Longest role, finish reason, tool-call id or name, or list item kept.
MAX_LABEL_CHARS: Final[int] = 64
#: Messages or choices described one by one; past this, the count says how many there were.
MAX_SUMMARY_ITEMS: Final[int] = 256
#: Tool-call requests described per choice.
MAX_TOOL_CALLS: Final[int] = 64
#: Withheld field names listed.
MAX_WITHHELD_NAMES: Final[int] = 64
#: Items a structural list may hold and still be kept.
_MAX_LIST_ITEMS: Final[int] = 64
#: Values visited when counting the characters of one value.
_MAX_VISITED: Final[int] = 100_000

_MESSAGES = "gen_ai.request.messages"
_CHOICES = "gen_ai.response.choices"

#: Required string fields: kept when short, else replaced by :data:`WITHHELD_TEXT`.
_REQUIRED_TEXT: Final[tuple[str, ...]] = (
    "schema_version",
    "semconv_version",
    "model_call_id",
    "parent_span_id",
    "started_at",
    "finished_at",
    "status",
    "gen_ai.system",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
)
#: Required numeric fields: kept when a number, else 0.
_REQUIRED_NUMBERS: Final[tuple[str, ...]] = ("duration_ms",)
#: Token counts: kept when a number, else left out; 0 would claim a measurement.
_TOKEN_COUNTS: Final[tuple[str, ...]] = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
)
#: Optional fields kept when their value is structural (see :func:`_structural`).
_OPTIONAL_STRUCTURAL: Final[frozenset[str]] = frozenset({
    "gen_ai.request.temperature",
    "gen_ai.request.top_p",
    "gen_ai.request.top_k",
    "gen_ai.request.max_tokens",
    "gen_ai.request.frequency_penalty",
    "gen_ai.request.presence_penalty",
    "gen_ai.request.seed",
    "gen_ai.request.choice.count",
    "gen_ai.response.id",
    "gen_ai.response.finish_reasons",
    "provider_request_id",
    "tool_choice_call_ids",
    "log_level",
    "log_level_source",
})
#: Fields and extensions that describe how a streamed reply was delivered, not what
#: it said: withheld from a minimized record and left out of its commitment.
DELIVERY_FIELDS: Final[frozenset[str]] = frozenset({"nova.streaming"})
DELIVERY_EXTENSIONS: Final[frozenset[str]] = frozenset({"io.novafabric.stream_fragments"})
#: Extensions that describe the call rather than carry its content.
STRUCTURAL_EXTENSIONS: Final[frozenset[str]] = frozenset({
    "io.novafabric.record_role",
    "io.novafabric.logical_call_id",
    "io.novafabric.api_surface",
    "io.novafabric.within_tool_call_id",
    "io.novafabric.provider_finish_reasons",
    "io.novafabric.tool_calls_dropped",
    "io.novafabric.stream_complete",
    # A fixed sentence: replay needs it to say the served reply is incomplete.
    "io.novafabric.response_truncated",
    # A boolean: without it replay would give a broken wire call an SDK queue place.
    "io.novafabric.stream_failed",
    # A fixed label: replay needs it to answer ``messages.stream()`` itself.
    "io.novafabric.sdk_helper",
    # A fixed label: without it a call replay never serves would take a queue place.
    "io.novafabric.unserved_sdk_surface",
})


#: The words of model, tool and file API routes. A path can hold anything a program puts in
#: it, so a segment is kept only when it is one of these, or a version such as ``v1beta``.
ROUTE_WORDS: Final[frozenset[str]] = frozenset({
    "anthropic", "api", "apply", "async-invoke", "audio", "batches", "chat", "completions",
    "converse", "converse-stream", "count-tokens", "count_tokens", "deployments",
    "detokenize", "edits", "embed", "embeddings", "endpoints", "engines", "files",
    "generate", "generations", "guardrail", "guardrail-checks", "images", "inference",
    "input_tokens", "invocations", "invoke", "invoke-with-response-stream", "locations",
    "mcp", "messages", "model", "models", "moderations", "openai", "predict", "projects",
    "ps", "publishers", "rerank", "responses", "serving-endpoints", "show", "speech", "sse",
    "tags", "tokenize", "tools", "transcriptions", "translations", "version",
    # Google's methods, written after a colon.
    "batchembedcontents", "counttokens", "embedcontent", "generatecontent", "rawpredict",
    "streamgeneratecontent", "streamrawpredict",
})
_VERSION_SEGMENT: Final = re.compile(r"v\d{1,2}((alpha|beta)\d{0,2})?", re.ASCII)
_IDENTIFIER: Final = re.compile(r"[A-Za-z_][\w.\-]*", re.ASCII)
#: A letter may be of any alphabet: an internationalised name is recorded as it was written.
_HOST_NAME: Final = re.compile(r"[\w-]+(\.[\w-]+)*\.?")
_JSON_POINTER: Final = re.compile(r"(/[\w$.~-]+)+", re.ASCII)
_USAGE_KEY: Final = re.compile(r"[a-z][a-z0-9_]*")


class ContentProjectionError(Exception):
    """A record could not be projected, not even to a skeleton. The message is fixed."""


# ── shapes ───────────────────────────────────────────────────────────────────


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float))


def _label(value: Any, limit: int = MAX_LABEL_CHARS) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= limit:
        return value
    return None


def _structural(value: Any) -> bool:
    """A number, boolean, null, short string, or short list of those."""
    if _is_scalar(value):
        return True
    if isinstance(value, str):
        return len(value) <= MAX_NAME_CHARS
    if isinstance(value, list):
        return len(value) <= _MAX_LIST_ITEMS and all(
            _is_scalar(v) or (isinstance(v, str) and len(v) <= MAX_LABEL_CHARS) for v in value
        )
    return False


def _error_type(value: Any) -> str | None:
    """An exception's class name or a provider's error code; ``None`` for any other text."""
    label = _label(value)
    return label if label is not None and _IDENTIFIER.fullmatch(label) else None


def _usage(value: Mapping[str, Any]) -> dict[str, Any]:
    """The counts of a ``nova.usage`` block, under the names its schema defines."""
    from novafabric.cost.usage_types import NAMED_USAGE_FIELDS

    def counts(source: Any, known: Callable[[str], Any]) -> dict[str, Any]:
        items = list(source.items())[:_MAX_LIST_ITEMS] if isinstance(source, dict) else []
        return {
            k: v for k, v in items
            if _label(k) is not None and known(k)
            and isinstance(v, (int, float)) and not isinstance(v, bool)
        }

    kept = counts(value, NAMED_USAGE_FIELDS.__contains__)
    extra = counts(value.get("extra"), _USAGE_KEY.fullmatch)
    if extra or value.get("extra") == {}:
        kept["extra"] = extra
    return kept


def _say_unreported(out: dict[str, Any]) -> None:
    """A record that leaves out a token count must carry ``nova.usage``."""
    if any(key not in out for key in _TOKEN_COUNTS):
        out.setdefault("nova.usage", {})


def _chars(value: Any) -> int:
    """Characters in the strings *value* holds (keys excluded); bounded, so a lower bound."""
    total = 0
    stack = [value]
    visited = 0
    while stack and visited < _MAX_VISITED:
        item = stack.pop()
        visited += 1
        if isinstance(item, str):
            total += len(item)
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return total


def _route_segment(segment: str) -> str:
    """A segment of a URL path when it is a word of an API route. In ``name:method`` each
    part is judged by itself."""
    return ":".join(
        part if not part or part.lower() in ROUTE_WORDS or _VERSION_SEGMENT.fullmatch(part)
        else WITHHELD_TEXT
        for part in segment.split(":")
    )


def _is_address(text: str) -> bool:
    address, separator, zone = text.partition("%")
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return False
    return not separator or _HOST_NAME.fullmatch(zone) is not None


def _host(value: Any) -> str | None:
    """The host name or address in *value*, without user info and port; ``None`` when there
    is none, or when it is not shaped like one (a URL parser accepts any text there)."""
    if not isinstance(value, str) or len(value) > MAX_NAME_CHARS:
        return None
    if _HOST_NAME.fullmatch(value) or _is_address(value):
        return value
    authority = re.split(r"[/?#]", value, maxsplit=1)[0].rpartition("@")[2]
    if authority.count(":") > 1 and not authority.startswith("["):
        return None  # an address with a bad zone, which the parser would cut at a colon
    try:
        host = urlsplit(f"//{value}").hostname or ""
    except ValueError:
        return None
    return host if _HOST_NAME.fullmatch(host) or _is_address(host) else None


def _without_parameters(value: str) -> str:
    """*value*, a reference or a name, without its query and with any user info replaced. A
    fragment stays when it is a JSON pointer."""
    base, _, fragment = value.partition("#")
    scheme, separator, rest = base.partition("?")[0].rpartition("://")
    head, slash, tail = rest.partition("/")
    if "@" in head[1:]:  # not the "@scope" of a package name
        head = f"{WITHHELD_TEXT}@{head.rpartition('@')[2]}"
    pointer = f"#{fragment}" if _JSON_POINTER.fullmatch(fragment) else ""
    return f"{scheme}{separator}{head}{slash}{tail}{pointer}"


def _endpoint(value: Any) -> str | None:
    """Scheme, host, port and route (:data:`ROUTE_WORDS`) of a URL; ``None`` when there is
    no scheme and host (free text is content, not an endpoint) or the result is not short."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    if not parts.scheme or _host(host) is None:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    path = "/".join(_route_segment(segment) for segment in parts.path.split("/"))
    kept = urlunsplit((parts.scheme, netloc, path, "", ""))
    return kept if len(kept) <= MAX_NAME_CHARS else None


# ── commitments ──────────────────────────────────────────────────────────────


def _canonical(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=json_default
    )


def _committer(policy: RunContentPolicy) -> Callable[[Any, str], str] | None:
    if not policy.has_key:
        return None
    from novafabric.capture.content_digest import keyed_digest

    key = policy.key
    assert key is not None  # has_key

    def commit(value: Any, domain: str) -> str:
        return keyed_digest(key, _canonical(value), domain=domain)

    return commit


def _message_summary(message: Any, commit: Callable[[Any, str], str] | None) -> dict[str, Any]:
    role = message.get("role") if isinstance(message, dict) else None
    summary: dict[str, Any] = {"role": _label(role), "chars": _chars(message)}
    if commit is not None:
        summary["digest"] = commit(message, MESSAGE_DOMAIN)
    return summary


def _tool_call_summary(call: Any, commit: Callable[[Any, str], str] | None) -> dict[str, Any]:
    get = call.get if isinstance(call, dict) else (lambda _k: None)
    summary: dict[str, Any] = {"id": _label(get("id")), "name": _label(get("name"))}
    if commit is not None:
        summary["arguments_digest"] = commit(get("arguments"), TOOL_ARGUMENTS_DOMAIN)
    return summary


def _choice_summary(choice: Any, commit: Callable[[Any, str], str] | None) -> dict[str, Any]:
    get = choice.get if isinstance(choice, dict) else (lambda _k: None)
    index = get("index")
    message = get("message")
    summary: dict[str, Any] = {
        "index": index if isinstance(index, int) and not isinstance(index, bool) else None,
        "finish_reason": _label(get("finish_reason")),
        "chars": _chars(message),
    }
    if commit is not None:
        # The index and finish reason are part of the reply: a run that stopped on
        # "length" instead of "stop" with the same text did not reply the same.
        committed = {"index": index, "finish_reason": get("finish_reason"), "message": message}
        summary["digest"] = commit(committed, CHOICE_DOMAIN)
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    if isinstance(calls, list) and calls:
        summary["tool_calls"] = [_tool_call_summary(c, commit) for c in calls[:MAX_TOOL_CALLS]]
        if len(calls) > MAX_TOOL_CALLS:
            summary["tool_calls_total"] = len(calls)
    return summary


def _summaries(
    items: Any, describe: Callable[[Any], dict[str, Any]]
) -> tuple[list[dict[str, Any]], int | None]:
    if not isinstance(items, list):
        return [], None
    described = [describe(item) for item in items[:MAX_SUMMARY_ITEMS]]
    return described, (len(items) if len(items) > MAX_SUMMARY_ITEMS else None)


def _content_block(
    record: Mapping[str, Any], policy: RunContentPolicy, *, stored: bool
) -> dict[str, Any]:
    commit = _committer(policy)
    messages, messages_total = _summaries(
        record.get(_MESSAGES), lambda m: _message_summary(m, commit)
    )
    choices, choices_total = _summaries(
        record.get(_CHOICES), lambda c: _choice_summary(c, commit)
    )
    block: dict[str, Any] = {
        "version": PROJECTION_VERSION,
        "retention": policy.retention.value,
        "content_stored": stored,
        "alg": "hmac-sha256",
        "key_id": policy.key_id if commit is not None else None,
        "messages": messages,
        "choices": choices,
    }
    if messages_total is not None:
        block["messages_total"] = messages_total
    if choices_total is not None:
        block["choices_total"] = choices_total
    if commit is None:
        block["omitted"] = policy.key_unavailable or REASON_PROJECTION_FAILED
    return block


# ── projections ──────────────────────────────────────────────────────────────


def _bounded_names(names: list[str]) -> list[str]:
    return [name[:MAX_NAME_CHARS] for name in names[:MAX_WITHHELD_NAMES]]


def _name_withheld(block: dict[str, Any], names: list[str]) -> None:
    """``withheld``, and how many there were when the list is cut."""
    block["withheld"] = _bounded_names(names)
    if len(names) > MAX_WITHHELD_NAMES:
        block["withheld_total"] = len(names)


def _minimized(
    record: Mapping[str, Any], block: dict[str, Any],
    commit: Callable[[Any, str], str] | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    withheld: list[str] = []
    #: Name -> original value of everything withheld outside messages and choices.
    values: dict[str, Any] = {}

    def withhold(
        name: str, value: Any, *, committed: bool = True, listed: str | None = None
    ) -> None:
        withheld.append(name if listed is None else listed)
        if committed:
            values[name] = value

    for key in _REQUIRED_TEXT:
        value = record.get(key)
        if isinstance(value, str) and len(value) <= MAX_NAME_CHARS:
            out[key] = value
        else:
            out[key] = WITHHELD_TEXT
            withhold(key, value)
    for key in _REQUIRED_NUMBERS:
        value = record.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
        else:
            out[key] = 0
            if key in record:
                withhold(key, value)
    for key in _TOKEN_COUNTS:
        value = record.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
        elif key in record:
            withhold(key, value)
    out[_MESSAGES] = []
    out[_CHOICES] = []
    handled = {*_REQUIRED_TEXT, *_REQUIRED_NUMBERS, *_TOKEN_COUNTS, _MESSAGES, _CHOICES}
    for key, value in record.items():
        if key in handled:
            continue
        if key in _OPTIONAL_STRUCTURAL and _structural(value):
            out[key] = value
        elif key == "nova.usage" and isinstance(value, dict):
            out[key] = _usage(value)
            if out[key] != value:
                withhold("nova.usage", value)
        elif key == "endpoint" and _endpoint(value) is not None:
            out[key] = _endpoint(value)
            if out[key] != value:
                withhold("endpoint", value)
        elif key == "error" and isinstance(value, dict):
            out[key] = {
                "type": _error_type(value.get("type")) or "Error",
                "message": WITHHELD_TEXT,
                "traceback_ref": None,
            }
            withhold("error.message", value)
        elif key != "extensions":
            withhold(key, value, committed=key not in DELIVERY_FIELDS, listed=field_name(key))
    _say_unreported(out)
    extensions: dict[str, Any] = {}
    raw_extensions = record.get("extensions")
    if isinstance(raw_extensions, dict):
        for name, value in raw_extensions.items():
            if name in STRUCTURAL_EXTENSIONS and _structural(value):
                extensions[name] = value
            elif (name == REQUEST_SETTINGS_EXT and commit is not None
                  and read_digests(value) is not None):
                # Keyed digests already, no content. Kept rather than committed: in
                # ``withheld_digest`` they would make an older record read as different.
                # A run without a usable key stores no commitment, this one included.
                # Bedrock's digests are committed below like any extension: an older
                # record committed the request as sent, so exempting them would not
                # make the two commitments equal.
                extensions[name] = value
            else:
                withhold(
                    f"extensions.{name}", value, committed=name not in DELIVERY_EXTENSIONS,
                    listed=extension_name(name),
                )
    elif raw_extensions is not None:
        withhold("extensions", raw_extensions)
    _name_withheld(block, withheld)
    if commit is not None:
        block["withheld_digest"] = commit(values, WITHHELD_DOMAIN)
    extensions[CONTENT_EXT] = block
    out["extensions"] = extensions
    return out


def _with_block(record: dict[str, Any], block: dict[str, Any]) -> dict[str, Any]:
    out = dict(record)
    extensions = out.get("extensions")
    out["extensions"] = {**extensions} if isinstance(extensions, dict) else {}
    out["extensions"][CONTENT_EXT] = block
    return out


def _project(record: dict[str, Any], policy: RunContentPolicy) -> dict[str, Any]:
    if policy.retention is ContentRetention.FULL and policy.has_key:
        return _with_block(record, _content_block(record, policy, stored=True))
    return _minimized(record, _content_block(record, policy, stored=False), _committer(policy))


def _skeleton(record: Any, policy: RunContentPolicy) -> dict[str, Any]:
    source: Mapping[str, Any] = record if isinstance(record, dict) else {}
    block: dict[str, Any] = {
        "version": PROJECTION_VERSION,
        "retention": policy.retention.value,
        "content_stored": False,
        "alg": "hmac-sha256",
        "key_id": None,
        "messages": [],
        "choices": [],
        "omitted": REASON_PROJECTION_FAILED,
    }
    out: dict[str, Any] = {}
    for key in _REQUIRED_TEXT:
        value = source.get(key)
        out[key] = value if isinstance(value, str) and len(value) <= MAX_LABEL_CHARS else (
            WITHHELD_TEXT
        )
    for key in _REQUIRED_NUMBERS:
        value = source.get(key)
        out[key] = value if isinstance(value, int) and not isinstance(value, bool) else 0
    for key in _TOKEN_COUNTS:
        value = source.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    usage = source.get("nova.usage")
    # Without a block the record's own 0s would read as they do in an older capsule.
    if isinstance(usage, dict):
        out["nova.usage"] = _usage(usage)
    _say_unreported(out)
    out[_MESSAGES] = []
    out[_CHOICES] = []
    if out["status"] not in ("success", "error"):
        out["status"] = "error"
    if out["status"] == "error":
        out["error"] = {"type": "Error", "message": WITHHELD_TEXT, "traceback_ref": None}
    extensions: dict[str, Any] = {}
    raw = source.get("extensions")
    if isinstance(raw, dict):
        for name in (
            "io.novafabric.record_role",
            "io.novafabric.logical_call_id",
            "io.novafabric.sdk_helper",
        ):
            label = _label(raw.get(name))
            if label is not None:
                extensions[name] = label
    extensions[CONTENT_EXT] = block
    out["extensions"] = extensions
    return out


def apply_content_policy(
    record: dict[str, Any], policy: RunContentPolicy
) -> tuple[dict[str, Any], str | None]:
    """The record to store under *policy*, and why its content was omitted (if it was).

    The second value is ``None`` when the record keeps what the policy allows
    (content for a full run with a key, commitments for a minimized run with a
    key), else the fixed reason the content and commitments were omitted. A
    legacy policy returns *record* itself, untouched. Never raises anything but
    :class:`ContentProjectionError`.
    """
    if policy.is_legacy:
        return record, None
    try:
        projected = _project(record, policy)
    except Exception:  # noqa: BLE001 -- fail closed: nothing of the record's content is kept
        try:
            return _skeleton(record, policy), REASON_PROJECTION_FAILED
        except Exception:  # noqa: BLE001
            raise ContentProjectionError("a model-call record could not be projected") from None
    return projected, (None if policy.has_key else policy.key_unavailable)


def apply_stream_content_policy(
    entry: dict[str, Any], content: Collection[str], policy: RunContentPolicy
) -> tuple[dict[str, Any], str | None]:
    """The entry of an adapter's own stream to store under *policy*, and why its content
    was omitted (if it was), as :func:`apply_content_policy`.

    *content* names the fields of *entry* that hold content. Withheld, they are absent
    and named in the block's ``withheld``, each with a ``<field>_digest`` when the run has
    a key. Any other field is kept when it is a number, a boolean, null, a time, a short
    string or a short list of those, and withheld like content otherwise.
    """
    if policy.is_legacy:
        return entry, None
    values = {
        name: value for name, value in entry.items()
        if name in content or not (_structural(value) or isinstance(value, date))
    }
    kept = {name: value for name, value in entry.items() if name not in values}
    return project_entry(entry, kept, values, policy)


def project_entry(
    entry: dict[str, Any], kept: dict[str, Any], values: Mapping[str, Any],
    policy: RunContentPolicy,
) -> tuple[dict[str, Any], str | None]:
    """*kept* with the block that names the withheld *values* and commits to each, or
    *entry* itself with their digests when *policy* stores content."""
    block: dict[str, Any] = {
        "version": PROJECTION_VERSION,
        "retention": policy.retention.value,
        "content_stored": False,
        "alg": "hmac-sha256",
        "key_id": None,
    }
    _name_withheld(block, list(values))
    try:
        commit = _committer(policy)
        digests = {} if commit is None else {
            f"{name}_digest": commit({"field": name, "value": value}, STREAM_DOMAIN)
            for name, value in values.items()
        }
    except Exception:  # noqa: BLE001 -- fail closed: nothing of the entry's content is kept
        block["omitted"] = REASON_PROJECTION_FAILED
        return _with_block(kept, block), REASON_PROJECTION_FAILED
    if commit is None:
        reason = policy.key_unavailable or REASON_PROJECTION_FAILED
        block["omitted"] = reason
        return _with_block(kept, block), reason
    block.update(digests, key_id=policy.key_id)
    if policy.retention is ContentRetention.FULL:
        del block["withheld"]
        block.pop("withheld_total", None)
        block["content_stored"] = True
        return _with_block(entry, block), None
    return _with_block(kept, block), None
