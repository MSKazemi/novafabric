"""LLM API proxy (ADR-0026 / Path A / v0.6.4).

A transparent HTTP proxy for non-Python LLM clients (Claude Code, Cursor,
Continue, custom Node/Go/Rust agents, …). Listens on a TCP port, forwards
POST requests to an upstream LLM API URL, and records each call into
the active capsule's ``model-calls.jsonl``. Token-count requests
(``/messages/count_tokens``, ``/responses/input_tokens``) are forwarded but not
recorded: they are not model calls.

Inside ``nova capture`` the capture hooks see each call twice more: in the client, when it
is a Python program, and in the proxy's own HTTP client. So that the capsule does not call a
recorded call missing, the proxy counts a call as missing before it forwards it, removes
that count once the record is written
(:class:`~novafabric.capture.workload_health.ProxyAccounts`), and says so to the client's
hook in the response header ``x-novafabric-proxy-account``. That header is the one addition
to what the upstream sent, and only a proxy that runs inside a capture makes it.

Scope locked by ADR-0026:

* **Base-URL override only.** Users configure their client to point at
  the proxy (e.g. ``OPENAI_BASE_URL=http://127.0.0.1:8765``). Permanently
  rejected: TLS MITM with a local CA.
* **Captures into model-calls.jsonl** (LLM calls), reusing the wire-level
  pipeline: URL registry → body adapter → OTel GenAI extractor.
* **Stdlib + httpx only.** One client per proxy, so upstream connections are
  reused; it stores no cookies.
* **Non-streaming responses captured fully.** Streaming SSE responses
  (OpenAI-style delta streams) are recorded with a ``streaming: true`` flag.
* **Ollama's own API** (``/api/chat``, ``/api/generate``; experimental) is read with the
  wire hook's reader (ADR-0320), so both write the same record, buffered or NDJSON. Its
  NDJSON stream is not SSE: it is buffered and reaches the client in one piece.
* **Streams are relayed as they arrive.** A request that asks for a stream
  (``"stream": true`` in its JSON body, or ``alt=sse`` in its query) is sent
  with ``httpx.stream``; when the upstream answers ``text/event-stream``, each
  piece goes to the client as soon as it is read (chunked transfer encoding for
  an HTTP/1.1 client, so a stream cut short by the upstream is visibly
  incomplete; delimited by the connection close for an HTTP/1.0 client). The
  record is written once the stream ends; a stream that did not run to its end
  is flagged ``io.novafabric.stream_complete: false``. So is one still open when
  SIGINT, SIGTERM or SIGHUP stops the proxy; a call without an answer by then is
  recorded as ``NoResponse``. Every other answer is
  buffered whole, as is every answer through :meth:`ApiProxy.serve_one_request_for_test`.
  Upstream response headers (retry hints, rate limits, request ids) are relayed.

Anti-patterns (per ADR-0026):

* No request modification — proxy is record-only. Never rewrite prompts
  or mutate payloads.
* No phone-home / heartbeat.
* No multi-upstream routing in a single proxy instance.
* No caching of LLM responses.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from novafabric.capture._ulid import new_ulid
from novafabric.capture.hooks._finish_reason import (
    attach_provider_finish_reasons,
    canonical_finish_reason,
)
from novafabric.capture.hooks._ollama import (
    OLLAMA_CHAT_SURFACE,
    NdjsonSplitter,
    OllamaAccumulator,
    ollama_surface,
    operation_name,
    request_streams,
)
from novafabric.capture.hooks._ollama import apply_response as apply_ollama_response
from novafabric.capture.hooks._ollama import request_body as ollama_request_body
from novafabric.capture.hooks._openai import responses_choice
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
)
from novafabric.capture.hooks._sdk_streams import (
    REFUSAL_EXT,
    RESPONSE_STATUS_EXT,
    STREAM_ERROR_EVENT_EXT,
    OpenAIResponsesStreamAccumulator,
    mark_broken_reply,
    response_status_detail,
    stream_error_event_detail,
)
from novafabric.capture.hooks._tool_call_refs import (
    anthropic_tool_call_refs_with_dropped,
    note_dropped_tool_calls,
    note_other_tool_calls,
    openai_custom_calls,
    openai_tool_call_refs_with_dropped,
    parse_tool_arguments,
    responses_custom_calls,
    tool_delta_position,
)
from novafabric.capture.hooks._unlisted_host import PROXY_ACCOUNT_HEADER
from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.capture.hooks._wire_usage import apply_usage
from novafabric.capture.record_roles import sdk_call_scope
from novafabric.capture.workload_health import ProxyAccounts
from novafabric.cost.usage_types import (
    usage_from_anthropic,
    usage_from_openai,
    usage_from_openai_responses,
)
from novafabric.proxy._bounded import unix_newlines
from novafabric.proxy._relay import HandlerSink as _HandlerSink
from novafabric.proxy._relay import QuietHangUp, browser_refusal, read_request_body
from novafabric.proxy._relay import ResponseSink as _ResponseSink
from novafabric.proxy._stop import STOP_DRAIN_SECONDS, StopSignals
from novafabric.proxy._url import failure_text, split_userinfo, upstream_url_error

if TYPE_CHECKING:
    import httpx

    from novafabric.capture.capsule import CapsuleWriter

_log = logging.getLogger(__name__)


def _not_forwarded() -> tuple[type[Exception], ...]:
    """What building or sending a forwarded request raises.

    ``httpx.InvalidURL`` is not an ``HTTPError`` (a control character in the path), and
    ``UnicodeError`` is a client's header that cannot be written.
    """
    import httpx

    return (httpx.HTTPError, httpx.InvalidURL, UnicodeError)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


#: Endpoints that only count the tokens of a prompt (Anthropic, OpenAI). Nothing is
#: generated, so they are forwarded but not recorded as model calls.
_TOKEN_COUNT_PATHS = ("/messages/count_tokens", "/responses/input_tokens")


def _endpoint_path(url: str) -> str:
    """The path of a request URL, without query or trailing slash."""
    return urlsplit(url).path.rstrip("/")


def _counts_tokens(url: str) -> bool:
    return _endpoint_path(url).endswith(_TOKEN_COUNT_PATHS)


def _count_sse_events(body: bytes) -> int:
    """Count blank-line-separated SSE event blocks in a body."""
    count = 0
    has_data = False
    for line in unix_newlines(body).split(b"\n"):
        if line.startswith(b"data:"):
            has_data = True
        elif not line.strip():
            if has_data:
                count += 1
            has_data = False
    if has_data:
        count += 1
    return count


def _iter_sse_data_payloads(body: bytes) -> list[bytes]:
    """Yield each SSE event's ``data:`` payload as bytes.

    The OpenAI Chat Completions streaming format uses one ``data:`` line
    per event. The terminal sentinel is ``data: [DONE]``. We return raw
    payloads (still bytes); callers parse JSON.
    """
    out: list[bytes] = []
    for line in unix_newlines(body).split(b"\n"):
        if line.startswith(b"data:"):
            payload = line[5:].strip()
            if payload:
                out.append(payload)
    return out


def _merge_anthropic_streaming_response(body: bytes) -> dict[str, Any]:
    """Walk an Anthropic SSE delta stream, merge events, return a
    synthesized non-streaming response envelope.

    Anthropic's streaming uses a different event-type model than
    OpenAI:

    * ``message_start`` — payload has ``message`` with id, model, usage
    * ``content_block_start`` — declares a content block at index N
      (``text`` or ``tool_use``)
    * ``content_block_delta`` — extends a block; ``text_delta`` for
      text, ``input_json_delta`` for tool input arguments
    * ``content_block_stop`` — closes a block (no payload changes)
    * ``message_delta`` — top-level updates: ``stop_reason``,
      cumulative ``usage.output_tokens``
    * ``message_stop`` — terminal sentinel

    The synthesized response mirrors the non-streaming Anthropic API:
    ``{id, model, content: [{type, text|input}, ...], stop_reason,
    usage: {input_tokens, output_tokens}}``.
    """
    response: dict[str, Any] = {}
    blocks: dict[int, dict[str, Any]] = {}
    # The pieces of each block, joined once at the end: joining each piece to the text so
    # far would copy the whole text every time.
    texts: dict[int, list[str]] = {}
    inputs: dict[int, list[str]] = {}

    for raw in _iter_sse_data_payloads(body):
        try:
            event = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        ev_type = event.get("type")

        if ev_type == "message_start":
            message = event.get("message") or {}
            if isinstance(message, dict):
                for key in ("id", "model"):
                    value = message.get(key)
                    if isinstance(value, str) and value:
                        response[key] = value
                usage = message.get("usage")
                if isinstance(usage, dict):
                    response.setdefault("usage", {}).update(usage)
        elif ev_type == "content_block_start":
            idx = event.get("index", 0)
            if not isinstance(idx, int):
                idx = 0
            block = event.get("content_block") or {}
            if not isinstance(block, dict):
                block = {}
            # Initialize the slot with a copy of the declared block.
            blocks[idx] = dict(block)
            texts[idx], inputs[idx] = [], []
        elif ev_type == "content_block_delta":
            idx = event.get("index", 0)
            if not isinstance(idx, int):
                idx = 0
            blocks.setdefault(idx, {"type": "text", "text": ""})
            delta = event.get("delta") or {}
            if not isinstance(delta, dict):
                continue
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                text = delta.get("text")
                if isinstance(text, str):
                    texts.setdefault(idx, []).append(text)
            elif delta_type == "input_json_delta":
                partial = delta.get("partial_json")
                if isinstance(partial, str):
                    inputs.setdefault(idx, []).append(partial)
        elif ev_type == "message_delta":
            delta = event.get("delta") or {}
            if isinstance(delta, dict):
                stop_reason = delta.get("stop_reason")
                if isinstance(stop_reason, str) and stop_reason:
                    response["stop_reason"] = stop_reason
            usage = event.get("usage")
            if isinstance(usage, dict):
                response.setdefault("usage", {}).update(
                    {k: v for k, v in usage.items() if v is not None}
                )
        # message_stop has no payload to merge; it's just a sentinel.

    # Finalize tool_use blocks by parsing the accumulated JSON. A stream that
    # never sent input deltas keeps the block's declared ``input``; invalid JSON
    # is kept verbatim under ``_unparsed`` (the same rule as the SDK hooks).
    for idx, block in blocks.items():
        if texts.get(idx) or block.get("type") == "text":
            declared = block.get("text")
            block["text"] = "".join(
                [declared if isinstance(declared, str) else "", *texts.get(idx, [])]
            )
        if block.get("type") == "tool_use":
            block["input"] = parse_tool_arguments(
                "".join(inputs.get(idx, [])) or block.get("input")
            )

    if blocks:
        response["content"] = [blocks[i] for i in sorted(blocks.keys())]
    return response


def _stream_error(body: bytes) -> dict[str, Any] | None:
    """The record's ``error`` for an SSE body with an error event: the ``error`` field of
    an event, which OpenAI-compatible, Anthropic and Gemini streams all use."""
    for raw in _iter_sse_data_payloads(body):
        try:
            event = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        error = event.get("error") if isinstance(event, dict) else None
        if not error:
            continue
        fields = error if isinstance(error, dict) else {"message": error}
        return {
            "type": str(fields.get("code") or fields.get("type") or "error"),
            "message": str(fields.get("message") or ""),
            "traceback_ref": None,
        }
    return None


def _iter_stream(response: httpx.Response) -> Iterator[bytes]:
    """The decoded pieces of a streamed answer. Raises when the upstream closed the
    connection inside a gzip stream: httpx ends such a stream as if it were whole."""
    import httpx

    if response.headers.get("content-encoding", "").strip().lower() != "gzip":
        yield from response.iter_bytes()
        return
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    received = False
    for raw in response.iter_raw():
        received = received or bool(raw)
        try:
            piece = decoder.decompress(raw)
        except zlib.error as exc:
            raise httpx.DecodingError(str(exc)) from exc
        if piece:
            yield piece
    if received and not decoder.eof:
        raise httpx.RemoteProtocolError("the upstream closed the connection inside a gzip stream")


def _merge_streaming_response(body: bytes, gen_ai_system: str) -> dict[str, Any]:
    """Provider-aware dispatcher for SSE delta merging.

    OpenAI / Anthropic each have distinct event-type models. Falls back
    to the OpenAI shape for unknown providers (since OpenAI-compatible
    is the most common gateway shape).
    """
    if gen_ai_system == "anthropic":
        return _merge_anthropic_streaming_response(body)
    return _merge_openai_streaming_response(body)


def _merge_openai_streaming_response(body: bytes) -> dict[str, Any]:
    """Walk an OpenAI SSE delta stream, merge the deltas, return a
    synthesized non-streaming response envelope.

    Each event payload is a dict like::

        {"id": "chatcmpl-…", "model": "gpt-4o-…", "choices": [
            {"index": 0, "delta": {"content": "hello"}}
        ]}

    The terminal event is the literal string ``[DONE]`` (not JSON).
    Content deltas concatenate. Tool-call deltas accumulate by
    ``tool_calls[i].index`` and concatenate the ``arguments`` JSON
    string. Usage (when emitted in the final stream-options chunk) is
    pulled into the synthesized response.

    On malformed input we return whatever we managed to parse —
    capture is a recorder, not a validator.
    """
    response: dict[str, Any] = {}
    # Per-choice accumulators keyed by index. Texts are lists of pieces, joined once at
    # the end: joining each piece to the text so far would copy the whole text every time.
    choices: dict[int, dict[str, Any]] = {}

    for raw in _iter_sse_data_payloads(body):
        if raw == b"[DONE]":
            continue
        try:
            event = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue

        # Top-level fields appear on every event in the stream;
        # keep the latest non-empty one.
        for key in ("id", "model", "object", "system_fingerprint"):
            value = event.get(key)
            if isinstance(value, str) and value:
                response[key] = value
        if "created" in event and isinstance(event["created"], int):
            response["created"] = event["created"]

        usage = event.get("usage")
        if isinstance(usage, dict) and usage:
            # Final usage event (when stream_options.include_usage = true).
            response["usage"] = usage

        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            idx = choice.get("index", 0)
            if not isinstance(idx, int):
                idx = 0
            slot = choices.setdefault(idx, {
                "index": idx,
                "message": {"role": "assistant", "content": []},
                "finish_reason": None,
            })
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                delta = {}

            role = delta.get("role")
            if isinstance(role, str) and role:
                slot["message"]["role"] = role

            refusal_delta = delta.get("refusal")
            if isinstance(refusal_delta, str) and refusal_delta:
                slot["message"].setdefault("refusal", []).append(refusal_delta)

            content_delta = delta.get("content")
            if isinstance(content_delta, str):
                # OpenAI sends content as bare strings.
                slot["message"]["content"].append(content_delta)

            # Tool call deltas: each delta has tool_calls[i].index and
            # may add to id/function.name/function.arguments piecewise.
            tc_deltas = delta.get("tool_calls")
            if isinstance(tc_deltas, list):
                tc_acc: dict[int, dict[str, Any]] = slot["message"].setdefault(
                    "tool_calls", {}
                )
                for tc in tc_deltas:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    position = tool_delta_position(
                        tc_acc, tc.get("index"), tc.get("id"),
                        fn.get("name") if isinstance(fn, dict) else None,
                    )
                    target = tc_acc.setdefault(position, {
                        "id": "",
                        "type": "function",
                        "function": {"name": [], "arguments": []},
                    })
                    custom = tc.get("custom")
                    if isinstance(custom, dict):
                        pieces_by_key = target.setdefault("custom", {"name": [], "input": []})
                        for key, pieces in pieces_by_key.items():
                            if isinstance(custom.get(key), str):
                                pieces.append(custom[key])
                    if isinstance(tc.get("id"), str) and tc["id"]:
                        target["id"] = tc["id"]
                    if isinstance(tc.get("type"), str):
                        target["type"] = tc["type"]
                    if isinstance(fn, dict):
                        for key, pieces in target["function"].items():
                            if isinstance(fn.get(key), str):
                                pieces.append(fn[key])

            legacy = delta.get("function_call")
            if isinstance(legacy, dict):
                call_pieces = slot["message"].setdefault(
                    "function_call", {"name": [], "arguments": []}
                )
                for key, pieces in call_pieces.items():
                    if isinstance(legacy.get(key), str):
                        pieces.append(legacy[key])

            finish = choice.get("finish_reason")
            if isinstance(finish, str) and finish:
                slot["finish_reason"] = finish

    for slot in choices.values():
        message = slot["message"]
        message["content"] = "".join(message["content"])
        if "tool_calls" in message:
            by_index = message["tool_calls"]
            message["tool_calls"] = [by_index[i] for i in sorted(by_index)]
            for call in message["tool_calls"]:
                call["function"] = {k: "".join(v) for k, v in call["function"].items()}
                if "custom" in call:
                    call["custom"] = {k: "".join(v) for k, v in call["custom"].items()}
        if "function_call" in message:
            message["function_call"] = {
                k: "".join(v) for k, v in message["function_call"].items()
            }
        if "refusal" in message:
            message["refusal"] = "".join(message["refusal"])
            # A refused choice delivered no content: null, not the empty text.
            message["content"] = message["content"] or None
    if choices:
        response["choices"] = [choices[i] for i in sorted(choices.keys())]
    return response


def _field(obj: Any, key: str) -> Any:
    """A field of a parsed JSON object, or of the accumulator's partial fold."""
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _record_responses_reply(
    record: dict[str, Any], content_type: str, body: bytes,
) -> None:
    """Fold an OpenAI Responses API reply (``output`` items, streamed or not) into
    *record*, by the same rules as the SDK hook (ADR-0304)."""
    response: Any = None
    error_event: Any = None
    if content_type == "text/event-stream":
        accumulator = OpenAIResponsesStreamAccumulator(bounded=False)
        for raw in _iter_sse_data_payloads(body):
            try:
                event = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(event, dict):
                accumulator.add(event)
        response = accumulator.response()
        error_event = accumulator.error_event
    else:
        try:
            response = json.loads(body) if body else None
        except (ValueError, RecursionError):
            return

    for field, attr in (("id", "gen_ai.response.id"), ("model", "gen_ai.response.model")):
        value = _field(response, field)
        if isinstance(value, str) and value:
            record[attr] = value
    choice, dropped = responses_choice(response)
    note_dropped_tool_calls(record, dropped)
    note_other_tool_calls(record, [[0, call] for call in responses_custom_calls(response)])
    if choice:
        record["gen_ai.response.choices"] = [choice]
        if choice["finish_reason"] is not None:
            record["gen_ai.response.finish_reasons"] = [choice["finish_reason"]]
    usage = _field(response, "usage")
    if isinstance(usage, dict):
        for field in ("input_tokens", "output_tokens"):
            if isinstance(usage.get(field), int):
                record[f"gen_ai.usage.{field}"] = usage[field]
        record["nova.usage"] = usage_from_openai_responses(usage) or {}

    error: Any = None
    if _field(response, "status") == "failed":
        error = _field(response, "error") or {"code": "ResponseFailed",
                                              "message": "the response failed"}
    elif error_event is not None:
        error = error_event
    if error is not None:
        record["status"] = "error"
        record["error"] = {
            "type": str(_field(error, "code") or _field(error, "type") or "error"),
            "message": str(_field(error, "message") or ""),
            "traceback_ref": None,
        }
    event_detail = stream_error_event_detail(error_event)
    if event_detail is not None:
        record["extensions"][STREAM_ERROR_EVENT_EXT] = event_detail
    status_detail = response_status_detail(response)
    if status_detail is not None:
        record["extensions"][RESPONSE_STATUS_EXT] = status_detail


def _proxied_ollama_surface(
    url: str, gen_ai_system: str, body: dict[str, Any], reply: bytes, status: int,
) -> str | None:
    """``ollama.chat`` / ``ollama.generate`` for a call of Ollama's own API, else None.

    A proxy's upstream is a model API whatever its address, so an Ollama on another
    port or machine, which the URL registry does not know, is told by its wire shape:
    the path, the request fields and, on a reply, the boolean ``done``. Without the
    last, another API that serves ``/api/chat`` would lose the reply the
    OpenAI-shaped reader finds.
    """
    if gen_ai_system != "unknown":
        return ollama_surface(url, gen_ai_system)
    surface = ollama_surface(url, "ollama")  # the path alone
    if surface is None or not isinstance(body.get("model"), str):
        return None
    if ("messages" if surface == OLLAMA_CHAT_SURFACE else "prompt") not in body:
        return None
    if 200 <= status < 300:
        try:
            first = json.loads(reply.lstrip().split(b"\n", 1)[0])
        except (ValueError, RecursionError):
            return None
        if not isinstance(first, dict) or not isinstance(first.get("done"), bool):
            return None
    return surface


def _record_ollama_reply(
    record: dict[str, Any], surface: str, body: dict[str, Any], reply: bytes,
    status: int, upstream_error: str | None,
) -> None:
    """The response side of an Ollama record, as the wire hook writes it (ADR-0320)."""
    acc = OllamaAccumulator(surface, bounded=False)  # the whole body is here already
    if upstream_error or not 200 <= status < 300:
        apply_ollama_response(
            record, acc, streamed=False, chunk_count=0, first_ms=None,
            not_recorded=("the request raised before a response" if upstream_error
                          else f"HTTP status {status}"),
        )
        # The error block keeps the call's place in the replay queue. The caller
        # replaces it when it knows more than the status.
        record["error"] = {
            "type": "HTTPStatusError", "message": f"HTTP {status}", "traceback_ref": None,
        }
        return
    splitter = NdjsonSplitter()
    for obj in [*splitter.feed(reply), *splitter.flush()]:
        acc.add(obj)
    if splitter.failed is not None:
        apply_ollama_response(record, acc, streamed=False, chunk_count=0, first_ms=None,
                              not_recorded=splitter.failed)
        return
    streamed = request_streams(body)
    if streamed:
        acc.signature.feed_lines(reply)
    apply_ollama_response(record, acc, streamed=streamed, chunk_count=acc.objects,
                          first_ms=None)


# Headers we strip when forwarding (hop-by-hop or set by the listener).
# Per RFC 7230 §6.1, these MUST NOT be forwarded by intermediaries.
_HOP_BY_HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    # We re-set these from the actual response.
    "content-length", "host",
})


def _filter_forwarded_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: v for k, v in headers.items()
        if k.lower() not in _HOP_BY_HOP_HEADERS
    }


#: Response headers the listener sets itself or that no longer describe the relayed body:
#: httpx has already decoded content-encoding, and the length/type are re-set from the
#: relayed bytes.
_RESPONSE_OWN_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({"content-encoding", "content-type"})


def _filter_response_headers(headers: Any) -> list[tuple[str, str]]:
    """The upstream response headers a client must still see.

    The proxy relayed only the status and ``Content-Type``, so ``retry-after``,
    ``x-should-retry``, ``x-ratelimit-*`` and ``request-id`` never reached the client SDK,
    whose retry and backoff logic then acted on a 429 with no hints (review
    capture-runners-14). Hop-by-hop headers and the ones re-set from the relayed body are
    dropped, and so is an account of calls that another proxy upstream gave: it is about
    that proxy's record, not this one's.
    """
    return [
        (str(k), str(v)) for k, v in headers.items()
        if str(k).lower() not in _RESPONSE_OWN_HEADERS | {PROXY_ACCOUNT_HEADER}
    ]


def _asks_for_stream(path: str, body: bytes) -> bool:
    """True when a request asks for a streamed answer: ``"stream": true`` in its JSON
    body (OpenAI, Anthropic) or ``alt=sse`` in its query (Gemini)."""
    if "sse" in parse_qs(urlsplit(path).query).get("alt", []):
        return True
    try:
        parsed = json.loads(body) if body else None
    except (ValueError, RecursionError):
        return False
    return isinstance(parsed, dict) and parsed.get("stream") is True


#: Longest wait for one upstream address to accept a connection. httpx tries the
#: addresses of a host in turn (IPv6 first, usually), so on a host that silently
#: drops one family this is what each new connection costs.
_CONNECT_TIMEOUT_S = 5.0


def _upstream_client(timeout_s: float) -> httpx.Client:
    """The one client a proxy sends every call through, so connections are reused.

    It keeps no cookies: a shared jar would add to later requests a header the
    client never sent. The pool is unbounded, as a client per call was.
    """
    import httpx

    return httpx.Client(
        timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, _CONNECT_TIMEOUT_S)),
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    )


class _Account:
    """One call the proxy forwards, counted as missing until its record is written."""

    def __init__(self, accounts: ProxyAccounts | None, url: str) -> None:
        #: The id of the call's record.
        self.call_id = new_ulid()
        self._held = (
            accounts.hold() if accounts is not None and not _counts_tokens(url) else None
        )

    def headers(self) -> list[tuple[str, str]]:
        """What tells the client's hook that this call is accounted for. Good for one
        answer, so ask when the answer is about to be sent."""
        token = self._held.vouch() if self._held is not None else None
        return [] if token is None else [(PROXY_ACCOUNT_HEADER, token)]

    @contextmanager
    def forwarding(self) -> Iterator[None]:
        """Around the upstream request: the proxy's own HTTP client is hooked too, and
        what it sends is this call, not another one."""
        if self._held is None:
            yield
            return
        with sdk_call_scope(self.call_id):
            yield

    def release(self) -> None:
        if self._held is not None:
            self._held.release()


@dataclasses.dataclass
class _Flight:
    """One POST the proxy has forwarded and not yet recorded."""

    request_body: bytes
    request_url: str
    account: _Account
    started_at: str = dataclasses.field(default_factory=_now)
    t0: float = dataclasses.field(default_factory=time.monotonic)
    #: Set when the answer is a stream the client is being sent.
    streaming: bool = False
    status: int = 200
    relayed: list[bytes] = dataclasses.field(default_factory=list)
    #: Held while the answer begins, while a piece goes to the client and into ``relayed``,
    #: and while the call is recorded, so that a stop finds none of these half done.
    passing: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    _claimed: threading.Lock = dataclasses.field(default_factory=threading.Lock)

    def claim(self) -> bool:
        """True for the one caller that is to record this call."""
        return self._claimed.acquire(blocking=False)

    def begin(
        self, sink: _ResponseSink, status: int, content_type: str,
        headers: list[tuple[str, str]],
    ) -> bool:
        """Begin to send the client a stream. False once a stop has claimed the call: then
        nothing is sent, as the record says that no response came."""
        with self.passing:
            if self._claimed.locked():
                return False
            self.status, self.streaming = status, True
            sink.start(status, content_type, headers + self.account.headers(), None)
            return True

    def pass_on(self, piece: bytes, sink: _ResponseSink) -> bool:
        """Send *piece* and keep it for the record. False once the call is claimed:
        then neither, as the client must not get what the record cannot say."""
        with self.passing:
            if self._claimed.locked():
                return False
            sink.write(piece)
            self.relayed.append(piece)
            return True

    def duration_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)


#: The error of a call still open when the proxy is stopped, and of one that comes after.
_STOPPED = "the proxy was stopped before the response to this request"


class ApiProxy:
    """Transparent LLM API proxy.

    Forwards every POST request to ``upstream_url + path`` and records
    each call as a ``model-calls.jsonl`` entry (token counts excepted). GET and other non-POST
    requests are forwarded but not recorded (they are not LLM calls).

    Parameters
    ----------
    listen_host, listen_port:
        TCP listener address.
    upstream_url:
        Base URL of the upstream LLM API. Trailing slashes are stripped.
        Each forwarded request hits ``upstream_url + path``.
    writer:
        Active :class:`CapsuleWriter` whose directory is the capsule.
    parent_span_id:
        16-char hex span id used as ``parent_span_id`` in emitted records.
    upstream_timeout_s:
        Timeout in seconds for each upstream read and write, not for the whole
        call (a stream may run longer). Connecting gives up sooner, after 5s per
        upstream address. A relayed stream also gives up on a client that accepts
        no bytes for this long. Default 60s.
    accounts:
        How the proxy tells the hooks of the capture it runs in that it accounts for a
        call; ``None`` outside a capture.
    """

    def __init__(
        self,
        *,
        listen_host: str,
        listen_port: int,
        upstream_url: str,
        writer: "CapsuleWriter",
        parent_span_id: str,
        upstream_timeout_s: float = 60.0,
        allowed_hosts: frozenset[str] = frozenset(),
        accounts: ProxyAccounts | None = None,
    ) -> None:
        if (problem := upstream_url_error(upstream_url)) is not None:
            raise ValueError(f"upstream_url {problem}")
        self._listen_host = listen_host
        self._listen_port = listen_port
        # Credentials in the URL are sent as the client's Basic auth, which is what
        # httpx does with them, so no request URL, log or record carries them.
        bare_url, credentials = split_userinfo(upstream_url)
        self._upstream_url = bare_url.rstrip("/")
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._upstream_timeout_s = upstream_timeout_s
        self._allowed_hosts = allowed_hosts
        self._accounts = accounts
        self._registry = load_url_registry()
        self._client = _upstream_client(upstream_timeout_s)
        if credentials is not None:
            import httpx

            self._client.auth = httpx.BasicAuth(*credentials)
        self._server: Any = None  # set in run()
        self._flights: dict[int, _Flight] = {}
        self._flight_lock = threading.Lock()
        self._stopped = False

    # ── Test seam: process one request without binding a socket ──────────────

    def serve_one_request_for_test(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, bytes, str | None]:
        """Process a single client request as if received over HTTP.

        Used by unit tests to exercise the request-handler logic without
        binding a port. The real HTTP server uses the same internal
        method (:meth:`_handle_request`), except for a POST that asks for a
        stream, which it relays through :meth:`_relay_stream`; this seam always
        buffers.
        """
        return self._handle_request(method, path, headers, body)

    def serve_one_request_with_headers_for_test(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, bytes, str | None, list[tuple[str, str]]]:
        """Like :meth:`serve_one_request_for_test`, also returning the relayed headers."""
        return self._handle_request_ex(method, path, headers, body)

    # ── Core request handler (shared with BaseHTTPRequestHandler) ────────────

    def _handle_request(
        self, method: str, path: str, headers: dict[str, str], body: bytes,
    ) -> tuple[int, bytes, str | None]:
        status, response_body, content_type, _headers = self._handle_request_ex(
            method, path, headers, body
        )
        return status, response_body, content_type

    def _handle_request_ex(
        self, method: str, path: str, headers: dict[str, str], body: bytes,
    ) -> tuple[int, bytes, str | None, list[tuple[str, str]]]:
        """:meth:`_handle_request` plus the upstream response headers to relay."""
        full_upstream = f"{self._upstream_url}{path if path.startswith('/') else '/' + path}"
        forward_headers = _filter_forwarded_headers(headers)

        # Non-POST: forward but don't record (these are not LLM calls).
        if method.upper() != "POST":
            try:
                resp = self._client.request(
                    method, full_upstream, headers=forward_headers, content=body or None,
                )
            except _not_forwarded() as exc:
                return 502, json.dumps({
                    "error": {"message": f"upstream unreachable: {failure_text(exc)}"}
                }).encode(), "application/json", []
            ct = resp.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
            return resp.status_code, resp.content, ct, _filter_response_headers(resp.headers)

        # POST: forward + record as model-call.
        flight = self._take_off(body, full_upstream)
        if flight is None:
            return self._stopped_answer()
        account = flight.account
        try:
            with account.forwarding():
                response = self._client.post(
                    full_upstream,
                    content=body,
                    headers=forward_headers,
                )
        except _not_forwarded() as exc:
            error_body = json.dumps({
                "error": {
                    "type": type(exc).__name__,
                    "message": f"upstream unreachable: {failure_text(exc)}",
                }
            }).encode()
            if not self._land(
                flight, response_body=b"", response_status=502,
                content_type="application/json", upstream_error=failure_text(exc),
            ):
                return self._stopped_answer()
            return 502, error_body, "application/json", account.headers()

        ct_header = response.headers.get("content-type", "application/json")
        content_type = ct_header.split(";")[0].strip()

        if not self._land(
            flight, response_body=response.content, response_status=response.status_code,
            content_type=content_type, upstream_error=None,
        ):
            return self._stopped_answer()
        return (
            response.status_code, response.content, content_type,
            _filter_response_headers(response.headers) + account.headers(),
        )

    def _relay_stream(
        self, path: str, headers: dict[str, str], body: bytes, sink: _ResponseSink,
    ) -> None:
        """Forward a POST that asked for a stream, relaying an SSE answer as it arrives.

        Any other answer (a JSON error, say) is read whole and sent with its length,
        as :meth:`_handle_request_ex` does. Exactly one record is written once the
        request has been sent upstream, after the stream ends and before the client
        is told it is complete; a failure to record never cuts the client's stream.
        """
        import httpx

        full_upstream = f"{self._upstream_url}{path if path.startswith('/') else '/' + path}"
        flight = self._take_off(body, full_upstream)
        if flight is None:
            self._send_stopped(sink)
            return
        status = 502
        content_type = "application/json"
        relayed_headers: list[tuple[str, str]] = []
        client_gone = False
        failure: Exception | None = None
        account = flight.account
        try:
            with account.forwarding(), self._client.stream(
                "POST", full_upstream, content=body,
                headers=_filter_forwarded_headers(headers),
            ) as response:
                status = response.status_code
                content_type = (
                    response.headers.get("content-type", "application/json").split(";")[0].strip()
                )
                relayed_headers = _filter_response_headers(response.headers)
                if content_type != "text/event-stream":
                    flight.relayed.append(response.read())
                else:
                    try:
                        if flight.begin(sink, status, content_type, relayed_headers):
                            for piece in _iter_stream(response):
                                if not flight.pass_on(piece, sink):
                                    return  # stopped, and recorded as far as it got
                    except OSError:
                        # The client hung up (or stopped reading past the write
                        # timeout): leaving the block closes the upstream stream
                        # instead of draining it.
                        client_gone = True
        except httpx.HTTPError as exc:
            failure = exc
        except Exception as exc:  # noqa: BLE001 - recorded and logged, never silent
            failure = exc
            _log.warning("api-proxy: stream relay to %s failed: %s: %s",
                         full_upstream.split("?", 1)[0].split("#", 1)[0],
                         type(exc).__name__, failure_text(exc))
        failed_with = failure_text(failure) if failure is not None else None
        streaming = flight.streaming  # False also when a stop came before the stream began

        if failure is not None and not streaming:
            if not self._land(
                flight, response_body=b"", response_status=502,
                content_type="application/json", upstream_error=failed_with,
            ):
                self._send_stopped(sink)
                return
            prefix = (
                "upstream unreachable" if isinstance(failure, httpx.HTTPError)
                else "upstream request failed"
            )
            error_body = json.dumps({
                "error": {"type": type(failure).__name__, "message": f"{prefix}: {failed_with}"}
            }).encode()
            sink.start(502, "application/json", account.headers(), len(error_body))
            sink.write(error_body)
            return

        response_body = b"".join(flight.relayed)
        cut_short = streaming and (failure is not None or client_gone)
        if not self._land(
            flight, response_body=response_body, response_status=status,
            content_type=content_type, upstream_error=failed_with,
            stream_complete=False if cut_short else None,
        ):
            if not streaming:
                self._send_stopped(sink)
            return
        if not streaming:
            sink.start(
                status, content_type, relayed_headers + account.headers(), len(response_body)
            )
            sink.write(response_body)
        elif not cut_short:
            sink.end()

    # ── Calls under way ──────────────────────────────────────────────────────

    def _take_off(self, body: bytes, url: str) -> _Flight | None:
        """Note a call about to be forwarded. ``None`` once the proxy is stopped:
        nothing would record it any more, so it must not be sent."""
        with self._flight_lock:
            if self._stopped:
                return None
            flight = _Flight(body, url, _Account(self._accounts, url))
            self._flights[id(flight)] = flight
            return flight

    def _land(self, flight: _Flight, **fields: Any) -> bool:
        """Record a finished call. False when a stop has recorded it already: the client
        must not get an answer that the record says never came."""
        with flight.passing:
            mine = flight.claim()
            if mine:
                self._record_flight(flight, **fields)
        with self._flight_lock:
            self._flights.pop(id(flight), None)
        return mine

    def _record_flight(self, flight: _Flight, **fields: Any) -> None:
        self._record_safely(
            request_body=flight.request_body, request_url=flight.request_url,
            started_at=flight.started_at, duration_ms=flight.duration_ms(),
            account=flight.account, **fields,
        )

    def _record_in_flight(self) -> None:
        """Record every call still open when the proxy is stopped: a stream as far as the
        client has it, another call as ``NoResponse``."""
        deadline = time.monotonic() + STOP_DRAIN_SECONDS
        with self._flight_lock:
            self._stopped = True
            flights = list(self._flights.values())
        # All at once, before the first is recorded: a claimed stream sends nothing more,
        # while one that went on would grow, and slow down the recording of the others.
        claimed = [(flight, flight.claim()) for flight in flights]
        # The calls whose own thread is recording them come last: they have the most time.
        for flight, mine in sorted(claimed, key=lambda item: not item[1]):
            # Bounded: a client that takes no bytes must not hold up the stop.
            got = flight.passing.acquire(timeout=max(0.0, deadline - time.monotonic()))
            try:
                if not mine:
                    if not got:
                        _log.warning("api-proxy: a call was still being recorded at exit")
                elif flight.streaming:
                    self._record_flight(
                        flight, response_body=b"".join(flight.relayed),
                        response_status=flight.status,
                        content_type="text/event-stream", upstream_error=None,
                        stream_complete=False,
                    )
                else:
                    self._record_flight(
                        flight, response_body=b"", response_status=503,
                        content_type="application/json", upstream_error=_STOPPED,
                        error_type="NoResponse",
                    )
            finally:
                if got:
                    flight.passing.release()

    @staticmethod
    def _stopped_answer() -> tuple[int, bytes, str, list[tuple[str, str]]]:
        body = json.dumps({"error": {"type": "NoResponse", "message": _STOPPED}}).encode()
        return 503, body, "application/json", []

    def _send_stopped(self, sink: _ResponseSink) -> None:
        status, body, content_type, headers = self._stopped_answer()
        sink.start(status, content_type, headers, len(body))
        sink.write(body)

    def _record_safely(self, **fields: Any) -> None:
        """:meth:`_record_call`, logged instead of raised: recording never breaks the relay."""
        try:
            self._record_call(**fields)
        except Exception as exc:  # noqa: BLE001 - logged; the client's response comes first
            _log.warning("api-proxy: could not record a call: %r", exc)

    # ── Recording ────────────────────────────────────────────────────────────

    def _record_call(
        self,
        *,
        request_body: bytes,
        request_url: str,
        response_body: bytes,
        response_status: int,
        content_type: str,
        started_at: str,
        duration_ms: int,
        upstream_error: str | None,
        error_type: str = "UpstreamError",
        stream_complete: bool | None = None,
        account: _Account | None = None,
    ) -> None:
        """Build and persist one model-calls.jsonl record.

        ``stream_complete=False`` flags a relayed stream that did not run to its end
        (the upstream failed part-way, or the client hung up); the record holds what
        reached the client. A token-count request writes nothing. *account* is released
        once the record is written; one that was not written stays counted as missing.
        """
        if _counts_tokens(request_url):
            return

        try:
            body_dict: dict[str, Any] = json.loads(request_body) if request_body else {}
        except (ValueError, RecursionError):
            body_dict = {}
        if not isinstance(body_dict, dict):
            body_dict = {}

        gen_ai_system = self._registry.gen_ai_system(request_url)
        ollama = _proxied_ollama_surface(
            request_url, gen_ai_system, body_dict, response_body, response_status)
        if ollama is not None:
            gen_ai_system = "ollama"
        # Status reflects the upstream HTTP status, not just the proxy's.
        status = "error" if upstream_error or response_status >= 300 else "success"

        record = build_record_envelope(
            model_call_id=account.call_id if account is not None else new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started_at,
            finished_at=_now(),
            duration_ms=duration_ms,
            status=status,
        )
        # Reuses the full wire-level extraction: registry + adapter + semconv.
        if ollama is None:
            record.update(extract_request_attributes(
                body_dict, url=request_url, gen_ai_system=gen_ai_system,
            ))
        else:
            record.update(extract_request_attributes(
                ollama_request_body(body_dict, ollama), url=request_url,
                gen_ai_system=gen_ai_system, operation_name=operation_name(ollama),
            ))
        # api-proxy-specific extensions (parallel to MCP-proxy extensions).
        # The base envelope from extract_request_attributes does not include
        # an extensions block, so we add it here.
        record.setdefault("extensions", {})
        ext: dict[str, Any] = record["extensions"]
        ext["io.novafabric.capture_method"] = "api-proxy"
        ext["io.novafabric.transport_kind"] = "http"
        # Streaming responses (v0.6.5): walk the SSE delta stream,
        # synthesize a merged response envelope (content concatenation,
        # tool_calls accumulation, usage extraction), and treat the result
        # as if it were a non-streaming response for record purposes.
        # The client is sent the original bytes unmodified (relayed as they
        # arrived, or buffered) — this merge only affects what we record.
        merged: dict[str, Any] = {}
        if content_type == "text/event-stream":
            ext["io.novafabric.streaming"] = {
                "streamed": True,
                "chunk_count": _count_sse_events(response_body),
            }
        if _endpoint_path(request_url).endswith("/responses"):
            try:
                _record_responses_reply(record, content_type, response_body)
            except Exception as exc:  # noqa: BLE001 - the call is still recorded
                _log.warning("api-proxy: could not read a Responses reply: %r", exc)
        elif ollama is not None:
            try:
                _record_ollama_reply(record, ollama, body_dict, response_body,
                                     response_status, upstream_error)
            except Exception as exc:  # noqa: BLE001 - the call is still recorded
                _log.warning("api-proxy: could not read an Ollama reply: %r", exc)
        elif content_type == "text/event-stream":
            try:
                merged = _merge_streaming_response(response_body, gen_ai_system)
            except Exception:
                merged = {}
            error = _stream_error(response_body)
            if error is not None:
                record["status"] = "error"
                record["error"] = error
        else:
            # Non-streaming: the body already has the shape the stream merge
            # produces. An unreadable body leaves the record without a reply.
            try:
                parsed = json.loads(response_body) if response_body else {}
            except (ValueError, RecursionError):
                parsed = {}
            if isinstance(parsed, dict):
                merged = parsed
        if merged:
            response_id = merged.get("id")
            if isinstance(response_id, str) and response_id:
                record["gen_ai.response.id"] = response_id
            response_model = merged.get("model")
            if isinstance(response_model, str) and response_model:
                record["gen_ai.response.model"] = response_model
            # OpenAI shape uses 'choices'; Anthropic shape uses 'content'
            # + 'stop_reason'. Normalize both into gen_ai.response.choices.
            choices = merged.get("choices")
            if isinstance(choices, list):
                choices = [c for c in choices if isinstance(c, dict)]
                # The delta merge accumulates OpenAI's nested wire shape
                # ({id, function: {name, arguments}}); the record carries the
                # canonical Message.tool_calls shape {id, name, arguments: object}
                # -- the same one the SDK hooks write (issue #12).
                dropped = 0
                refusals: list[list[Any]] = []
                other_calls: list[list[Any]] = []
                for c in choices:
                    message_obj = c.get("message") if isinstance(c, dict) else None
                    if isinstance(message_obj, dict):
                        # Not a ``Message`` field (null on every other reply).
                        refusal = message_obj.pop("refusal", None)
                        if isinstance(refusal, str) and refusal:
                            refusals.append([c.get("index", 0), refusal])
                    if isinstance(message_obj, dict) and "tool_calls" in message_obj:
                        other_calls.extend(
                            [c.get("index", 0), call]
                            for call in openai_custom_calls(message_obj)
                        )
                        refs, n_dropped = openai_tool_call_refs_with_dropped(message_obj)
                        dropped += n_dropped
                        if refs:
                            message_obj["tool_calls"] = refs
                        else:
                            del message_obj["tool_calls"]
                note_dropped_tool_calls(record, dropped)
                note_other_tool_calls(record, other_calls)
                if refusals:
                    record["extensions"][REFUSAL_EXT] = refusals
                raw_finishes: list[str] = []
                finish_reasons: list[str] = []
                for c in choices:
                    finish = c.get("finish_reason")
                    canonical = canonical_finish_reason("openai", finish)
                    if isinstance(finish, str) and canonical is not None:
                        c["finish_reason"] = canonical
                        raw_finishes.append(finish)
                        finish_reasons.append(canonical)
                record["gen_ai.response.choices"] = choices
                if finish_reasons:
                    record["gen_ai.response.finish_reasons"] = finish_reasons
                    # Replay pairs them with the choices by position: all or none.
                    if len(finish_reasons) == len(choices):
                        attach_provider_finish_reasons(record, raw_finishes, finish_reasons)
            elif "content" in merged:
                # Anthropic-shape merged response: synthesize a choices array
                # in the canonical model-call shape so consumers see one form
                # regardless of which provider was captured.
                content_blocks = merged.get("content")
                if not isinstance(content_blocks, list):
                    content_blocks = []
                # Concatenate text blocks into a single content string;
                # tool_use blocks become canonical Message.tool_calls.
                text_parts = [
                    block["text"]
                    for block in content_blocks
                    if isinstance(block, dict)
                    and block.get("type") == "text"
                    and isinstance(block.get("text"), str)
                ]
                tool_calls, dropped = anthropic_tool_call_refs_with_dropped(content_blocks)
                note_dropped_tool_calls(record, dropped)
                stop_reason = merged.get("stop_reason")
                raw_stop = stop_reason if isinstance(stop_reason, str) and stop_reason else None
                message: dict[str, Any] = {
                    "role": "assistant",
                    "content": "".join(text_parts) if text_parts else None,
                }
                if tool_calls:
                    message["tool_calls"] = tool_calls
                canonical_stop = (
                    canonical_finish_reason("anthropic", raw_stop) if raw_stop else None
                )
                synthesized_choice: dict[str, Any] = {
                    "index": 0,
                    "message": message,
                    "finish_reason": canonical_stop,
                }
                record["gen_ai.response.choices"] = [synthesized_choice]
                if raw_stop and canonical_stop:
                    record["gen_ai.response.finish_reasons"] = [canonical_stop]
                    attach_provider_finish_reasons(record, [raw_stop], [canonical_stop])
            usage = merged.get("usage")
            if isinstance(usage, dict):
                # OpenAI uses prompt_tokens/completion_tokens; Anthropic
                # uses input_tokens/output_tokens directly.
                if isinstance(usage.get("prompt_tokens"), int):
                    record["gen_ai.usage.input_tokens"] = usage["prompt_tokens"]
                elif isinstance(usage.get("input_tokens"), int):
                    record["gen_ai.usage.input_tokens"] = usage["input_tokens"]
                if isinstance(usage.get("completion_tokens"), int):
                    record["gen_ai.usage.output_tokens"] = usage["completion_tokens"]
                elif isinstance(usage.get("output_tokens"), int):
                    record["gen_ai.usage.output_tokens"] = usage["output_tokens"]
                # ADR-0132: cache and reasoning counts, which the two scalars lose.
                openai_names = "prompt_tokens" in usage or "completion_tokens" in usage
                read = usage_from_openai if openai_names else usage_from_anthropic
                record["nova.usage"] = read(usage) or {}
        # Gemini replies name neither ``model`` nor ``usage``; read them as the wire
        # hooks do.
        if gen_ai_system in ("gcp.gemini", "gcp.vertex_ai") and response_status < 400:
            apply_usage(
                record, [response_body.decode("utf-8", errors="replace")], url=request_url)
        if upstream_error:
            record["error"] = {
                "type": error_type,
                "message": upstream_error,
                "traceback_ref": None,
            }
        if stream_complete is False:
            mark_broken_reply(record)

        try:
            self._writer.append_model_call(record)
            if account is not None:
                account.release()
        except Exception as exc:  # noqa: BLE001 - logged; the proxy goes on
            _log.warning("api-proxy: could not write the record of a call: %r", exc)

    # ── Server loop ──────────────────────────────────────────────────────────

    def run(self) -> int:
        """Bind the listener and serve until shutdown signal.

        Returns the exit code: 0 on a clean shutdown, ``128 + signal`` after SIGINT,
        SIGTERM or SIGHUP, which first records the calls still open. Blocks the
        calling thread.
        """
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        proxy_self = self

        class _Handler(QuietHangUp, BaseHTTPRequestHandler):
            def _serve(self, method: str) -> None:
                refusal = browser_refusal(
                    self.headers, proxy_self._listen_host, proxy_self._allowed_hosts
                )
                if refusal is not None:
                    _log.warning("api-proxy: refused a request: %s", refusal)
                    self.send_error(403, refusal)
                    return
                body = read_request_body(self)
                if body is None:
                    return
                # Convert headers to a plain dict (Message-like → dict[str,str]).
                hdrs = {str(k): str(v) for k, v in self.headers.items()}
                if method == "POST" and _asks_for_stream(self.path, body):
                    proxy_self._relay_stream(
                        self.path, hdrs, body,
                        _HandlerSink(self, write_timeout_s=proxy_self._upstream_timeout_s),
                    )
                    return
                status, response_body, content_type, extra = proxy_self._handle_request_ex(
                    method, self.path, hdrs, body,
                )
                self.send_response(status)
                for name, value in extra:
                    self.send_header(name, value)
                if content_type:
                    self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                if response_body:
                    self.wfile.write(response_body)

            def do_POST(self) -> None:  # noqa: N802 — stdlib API
                self._serve("POST")

            def do_GET(self) -> None:  # noqa: N802 — stdlib API
                self._serve("GET")

            def do_DELETE(self) -> None:  # noqa: N802 — stdlib API
                self._serve("DELETE")

            def do_PUT(self) -> None:  # noqa: N802 — stdlib API
                self._serve("PUT")

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: N802
                # Silence stdlib's per-request stderr logging.
                return

        with ThreadingHTTPServer((self._listen_host, self._listen_port), _Handler) as srv:
            self._server = srv
            try:
                with StopSignals() as signals:
                    code = signals.serve(srv)
                    if signals.received:
                        self._record_in_flight()
            finally:
                self._client.close()
        return code
