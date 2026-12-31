"""OTel GenAI semconv attribute extraction (RFC-0001 Option C, sub-track C-4).

A single source of truth for "given a parsed JSON request body and the
URL it was sent to, what `gen_ai.*` attributes can we populate?"

Wire-level hooks (`_httpx`, `_requests`, `_aiohttp`, `_urllib3`) call
:func:`extract_request_attributes` instead of hand-rolling field extraction.
This guarantees:

1. **Consistency.** All hooks emit the same field set for a given body
   shape — no drift between sync httpx and async aiohttp.
2. **Coverage.** Every semconv "required when applicable" field
   (temperature, max_tokens, top_p, top_k, stop_sequences, seed,
   frequency_penalty, presence_penalty) is extracted when present.
3. **Forward extensibility.** Adding a new semconv field means editing
   one file, not four.

Per the private `design/spec/model-call-v0.md`, fields are emitted only when present
in the body — there is no "default 0" for unset fields. This matches
the OTel semconv contract and avoids polluting records with synthetic
values.

Body shapes supported today (all OpenAI-compatible — Anthropic
Messages API, OpenAI Chat Completions, Mistral, Together, Cohere via
OpenAI-compatible endpoint, etc.), plus ``p``/``k`` of Cohere's native v2 chat.
Per-provider body adapters for non-OpenAI shapes (Bedrock-Cohere, Bedrock-Titan, Bedrock-Llama,
native Vertex, native watsonx) are queued as v0.6 sub-track C-3.3b.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from novafabric.capture._jsonable import to_jsonable
from novafabric.capture._request_digests import digest_settings
from novafabric.capture.events import _url_for_record

# OTel-aligned mapping from request-body keys to semconv attribute names.
# Both the OpenAI and Anthropic Messages API surface these keys with the
# same JSON name (the differences are at the SDK call site, not the
# wire); the Bedrock providers diverge and are handled separately
# in the planned C-3.3b body adapters.
_REQUEST_FIELD_MAP: tuple[tuple[str, str, type | tuple[type, ...]], ...] = (
    # (body-key, semconv-attribute, expected-type)
    ("temperature",       "gen_ai.request.temperature",       (int, float)),
    ("top_p",             "gen_ai.request.top_p",             (int, float)),
    ("top_k",             "gen_ai.request.top_k",             int),
    ("max_tokens",        "gen_ai.request.max_tokens",        int),
    ("frequency_penalty", "gen_ai.request.frequency_penalty", (int, float)),
    ("presence_penalty",  "gen_ai.request.presence_penalty",  (int, float)),
    ("seed",              "gen_ai.request.seed",              int),
)


#: Reverse-DNS extension key: the request settings beside the semconv ones that change
#: what the model may do, each as a keyed digest, never the value. Written on every record,
#: with no digests when none was set, so that "not set" can be told from a record made
#: before they were recorded.
REQUEST_SETTINGS_EXT = "io.novafabric.request_settings"
_SETTING_KEYS = (
    "tools", "tool_choice", "functions", "function_call", "response_format",
    "reasoning_effort", "thinking", "output_config", "mcp_servers", "toolConfig",
    "additionalModelRequestFields",
)
#: Responses API objects under names other APIs use for a prompt, so only an object.
_OBJECT_SETTING_KEYS = ("reasoning", "text")
#: Every setting name a record can hold (``system``: a Bedrock Converse request).
REQUEST_SETTING_NAMES = frozenset({*_SETTING_KEYS, *_OBJECT_SETTING_KEYS, "system"})
#: How the SDKs spell "argument not passed".
_UNSET_TYPES = frozenset({"NotGiven", "Omit"})


def _as_sent(body: dict[str, Any]) -> dict[str, Any]:
    """The request's top-level fields as the OpenAI and Anthropic SDKs send them:
    ``extra_body`` is merged over the named arguments, one level deep, and wins."""
    extra = body.get("extra_body")
    try:
        return {**body, **extra} if isinstance(extra, Mapping) else body
    except Exception:  # noqa: BLE001 -- a mapping that cannot be read must not reach the caller
        return body


def _request_settings(body: dict[str, Any]) -> dict[str, Any]:
    body = _as_sent(body)
    keys = [k for k in _SETTING_KEYS if k in body]
    keys += [
        k for k in _OBJECT_SETTING_KEYS
        if isinstance(body.get(k), Mapping) or hasattr(body.get(k), "model_dump")
    ]
    return {
        k: body[k]
        for k in keys
        if body[k] is not None and type(body[k]).__name__ not in _UNSET_TYPES
    }


def _extract_stop_sequences(body: dict[str, Any]) -> list[str] | None:
    """Normalize OpenAI's ``stop`` (str | list) and Anthropic's
    ``stop_sequences`` (list) into a single ``list[str]``."""
    if "stop_sequences" in body:
        value = body["stop_sequences"]
        if isinstance(value, list) and all(isinstance(s, str) for s in value):
            return list(value)
    if "stop" in body:
        value = body["stop"]
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(s, str) for s in value):
            return list(value)
    return None


def _extract_choice_count(body: dict[str, Any]) -> int | None:
    """OTel: ``gen_ai.request.choice.count``. OpenAI uses ``n``; Anthropic
    does not support multiple choices."""
    n = body.get("n")
    if isinstance(n, int) and n > 0:
        return n
    return None


#: Gemini and Vertex REST name the model in the path (``.../models/<id>:<method>``),
#: not in the body.
_PATH_MODEL_SYSTEMS = frozenset({"gcp.gemini", "gcp.vertex_ai"})
_PATH_MODEL = re.compile(r"/(?:models/([^/:]+)|(tunedModels/[^/:]+)):[A-Za-z]+$")


def _path_model(url: str, gen_ai_system: str) -> str | None:
    if gen_ai_system not in _PATH_MODEL_SYSTEMS:
        return None
    try:
        match = _PATH_MODEL.search(urlsplit(url).path)
    except ValueError:
        return None
    return match.group(1) or match.group(2) if match else None


#: A request nests a few levels; a deeper value is kept by reference.
_SNAPSHOT_DEPTH = 32


def request_snapshot(kwargs: dict[str, Any]) -> dict[str, Any]:
    """*kwargs* with every dict, list and tuple copied: the request as it was sent.

    A streamed call is recorded when its stream ends, and a chat loop appends the
    reply to the very list it sent while reading it. Recorded from the live
    containers, the capsule then holds messages the provider never received.
    Other values -- strings, SDK objects, iterators -- are kept by reference, so
    nothing the SDK has yet to read is consumed. Never raises: a request that
    cannot be copied is recorded from *kwargs* itself.
    """
    copies: dict[int, Any] = {}

    def copy(value: Any, depth: int) -> Any:
        if depth >= _SNAPSHOT_DEPTH or not isinstance(value, (dict, list, tuple)):
            return value
        if id(value) in copies:  # shared, or a cycle
            return copies[id(value)]
        if isinstance(value, tuple):
            return tuple(copy(item, depth + 1) for item in value)
        if isinstance(value, list):
            items: list[Any] = []
            copies[id(value)] = items
            items.extend(copy(item, depth + 1) for item in value)
            return items
        mapping: dict[Any, Any] = {}
        copies[id(value)] = mapping
        for key, item in list(value.items()):
            mapping[key] = copy(item, depth + 1)
        return mapping

    try:
        return {key: copy(value, 0) for key, value in kwargs.items()}
    except Exception:  # noqa: BLE001 -- the call and its record must still happen
        return kwargs


def _request_messages(value: Any) -> list[Any]:
    """``messages`` as a JSON-safe list.

    The SDK hooks pass the caller's own ``kwargs``, whose messages may hold SDK
    objects (``completion.choices[0].message`` passed back into the next call).
    Each one is converted the way the SDK serialises it on the wire (see
    :mod:`novafabric.capture._jsonable`), so the record never holds a value
    ``json.dumps`` rejects and later steps (media annotation) see plain dicts.
    Wire-hook bodies are parsed JSON already and come back equal.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        try:
            value = list(value)
        except TypeError:  # not iterable: nothing to record
            return []
    return [to_jsonable(m) for m in value]


def _with_system(body: dict[str, Any], messages: list[Any]) -> list[Any]:
    """Anthropic's top-level ``system`` (a string or content blocks) as the
    leading system message. An unset SDK sentinel is neither, so adds nothing."""
    system = body.get("system")
    if "messages" in body and isinstance(system, (str, list, tuple)) and system:
        return [{"role": "system", "content": to_jsonable(system)}, *messages]
    return messages


def _is_responses_url(url: str) -> bool:
    try:
        return urlsplit(url).path.rstrip("/").endswith("/responses")
    except ValueError:
        return False


def _responses_messages(body: dict[str, Any]) -> list[Any]:
    """A Responses API request as a message list.

    ``instructions`` is the leading system message and a string ``input`` one
    user message. A list ``input`` is kept item by item, so
    ``function_call_output`` items stay readable by replay.
    """
    messages: list[Any] = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions:
        messages.append({"role": "system", "content": instructions})
    value = body.get("input")
    if isinstance(value, str):
        messages.append({"role": "user", "content": value})
    else:
        messages.extend(_request_messages(value))
    return messages


def extract_request_attributes(
    body: dict[str, Any],
    *,
    url: str = "",
    gen_ai_system: str = "unknown",
    operation_name: str = "chat",
    responses_api: bool = False,
) -> dict[str, Any]:
    """Extract all semconv-defined ``gen_ai.*`` attributes present in
    an OpenAI-shaped request body.

    A Responses API request (*responses_api*, or a ``/responses`` URL) has no
    ``messages``: they are built from ``instructions`` and ``input``.

    Returns a dict ready to merge into a ``model-calls.jsonl`` record.
    Fields absent from the body are also absent from the returned dict
    (no ``None`` placeholders; no zero defaults).

    Always-included keys (with sensible defaults if missing):
      - ``gen_ai.system``
      - ``gen_ai.operation.name``
      - ``gen_ai.request.model``
      - ``gen_ai.response.model``  (mirrors request.model until the recorded
        reply, when there is one, names the model)
      - ``gen_ai.request.messages``  (defaults to ``[]``)
      - ``gen_ai.response.choices``  (defaults to ``[]``)
      - ``nova.usage``  (``{}``: no count reported; the hook that reads the
        reply's usage replaces it, see :func:`record_usage`)
      - ``endpoint``  (the request URL)
    """
    if not isinstance(body, dict):
        body = {}

    # C-3.3b: normalize non-OpenAI body shapes (Bedrock providers, etc.)
    # before extraction. Adapters are pure dict→dict transforms with no
    # side effects; passthrough for OpenAI-shaped bodies.
    from novafabric.capture.body_adapters import adapt_body
    # The adapters keep only what the semconv names, so settings are read before them.
    settings = _request_settings(body)
    body = adapt_body(body, url=url)

    model = str(body["model"] if "model" in body
                else _path_model(url, gen_ai_system) or "unknown")
    responses = "messages" not in body and (responses_api or _is_responses_url(url))
    if responses:
        messages = _responses_messages(body)
    else:
        messages = _with_system(body, _request_messages(body.get("messages")))
    attrs: dict[str, Any] = {
        "gen_ai.system": gen_ai_system,
        "gen_ai.operation.name": operation_name,
        "gen_ai.request.model": model,
        "gen_ai.response.model": model,
        "gen_ai.request.messages": messages,
        "gen_ai.response.choices": [],
        "nova.usage": {},
        "endpoint": _url_for_record(url),
    }

    # Hugging Face only: say what the request does and does not establish about identity
    # (response.model above is a mirror, not an observation). No other system is touched.
    from novafabric.capture.hooks._hf_identity import IDENTITY_EXT, identity_extension

    identity = identity_extension(gen_ai_system, body.get("model"))
    attrs["extensions"] = {} if identity is None else {IDENTITY_EXT: identity}

    # Optional/conditional fields per OTel semconv "Required when applicable".
    for body_key, attr_name, expected_type in _REQUEST_FIELD_MAP:
        if body_key in body:
            value = body[body_key]
            if isinstance(value, expected_type):
                attrs[attr_name] = value

    # The Responses API names its output limit differently.
    max_output = body.get("max_output_tokens")
    if responses and isinstance(max_output, int) and not isinstance(max_output, bool):
        attrs["gen_ai.request.max_tokens"] = max_output

    # OpenAI's current name for max_tokens. The setting keeps where the limit came
    # from: nova diff must not read an older record without it as a change.
    limit = _as_sent(body).get("max_completion_tokens")
    if isinstance(limit, int) and not isinstance(limit, bool):
        attrs["gen_ai.request.max_tokens"] = limit
        settings["max_completion_tokens"] = limit

    # Cohere's native v2 chat API calls top_p ``p`` and top_k ``k``.
    if gen_ai_system == "cohere":
        for body_key, attr_name, expected_type in (
            ("p", "gen_ai.request.top_p", (int, float)),
            ("k", "gen_ai.request.top_k", int),
        ):
            if isinstance(body.get(body_key), expected_type):
                attrs[attr_name] = body[body_key]

    stops = _extract_stop_sequences(body)
    if stops is not None:
        attrs["gen_ai.request.stop_sequences"] = stops

    n = _extract_choice_count(body)
    if n is not None:
        attrs["gen_ai.request.choice.count"] = n

    attrs["extensions"][REQUEST_SETTINGS_EXT] = digest_settings(settings)

    return attrs


def record_usage(record: dict[str, Any], block: dict[str, Any] | None) -> None:
    """Write the ``nova.usage`` *block* of a reply and, beside it, the
    ``gen_ai.usage.*`` count of each side it states. A count the provider did not
    report gets no field; a reported 0 stays 0."""
    record["nova.usage"] = block or {}
    for name in ("input_tokens", "output_tokens"):
        if block and name in block:
            record[f"gen_ai.usage.{name}"] = block[name]


def build_record_envelope(
    *,
    model_call_id: str,
    parent_span_id: str,
    started_at: str,
    finished_at: str,
    duration_ms: int,
    status: str,
) -> dict[str, Any]:
    """Build the ``schema_version`` / timing envelope every record needs.

    Returned dict is meant to be merged with the result of
    :func:`extract_request_attributes`.
    """
    return {
        "schema_version": "0.1.0",
        "semconv_version": "1.30.0",
        "model_call_id": model_call_id,
        "parent_span_id": parent_span_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": status,
    }


#: Instance attributes in which a client library keeps a body it has already
#: read: ``requests``/``httpx``/``httpx2`` use ``_content``, ``aiohttp`` and
#: ``urllib3`` use ``_body``. Read from the instance ``__dict__`` only, so no
#: property or descriptor -- nothing that could do I/O -- ever runs.
_BUFFERED_BODY_ATTRS = ("_content", "_body")


def _buffered_body_size(response: Any) -> int | None:
    try:
        attrs = vars(response)
    except TypeError:  # no __dict__ (slots): nothing we may look at
        return None
    for name in _BUFFERED_BODY_ATTRS:
        value = attrs.get(name)
        if isinstance(value, (bytes, bytearray)):
            return len(value)
    return None


def _declared_content_length(response: Any) -> int | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("content-length") or headers.get("Content-Length")
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    if not isinstance(value, str):
        return None
    value = value.strip()
    return int(value) if value.isdigit() else None


def safe_response_size(response: Any) -> int | None:
    """The response body size in bytes, **without ever touching the body**.

    A wire hook runs inside the user's ``send``; a streamed response
    (``stream=True``, ``client.stream()``, an SSE feed) is handed back before
    its body is read, and the hook must neither consume, buffer nor wait for
    that body (ADR-0021: capture never changes the workload's behaviour).
    ``requests.Response.content`` *reads the whole body*: calling it here made
    ``Session.send`` block until a streamed response ended -- forever, for an
    endless SSE stream. So this never calls ``.content``/``.data``/``read()``:

    1. a body the library has **already buffered** (a non-streamed response)
       -> its exact length;
    2. otherwise the declared ``Content-Length`` header -> that value (the
       size on the wire, i.e. before any content-decoding);
    3. otherwise -> ``None`` (unknown): a chunked or endless stream.

    Never raises.
    """
    if response is None:
        return None
    try:
        size = _buffered_body_size(response)
        return size if size is not None else _declared_content_length(response)
    except Exception:  # noqa: BLE001 -- sizing is best-effort, never fatal
        return None
