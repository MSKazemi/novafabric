"""In-process dispatchers for mocked replay (ADR-0300, ADR-0304).

Installed into the replayed Python process by the ``sitecustomize.py`` the replay
engine writes (see :func:`install_from_env`):

* :class:`MockModelDispatcher` serves recorded model responses on the supported
  surfaces (``SERVED_MODEL_SURFACES``: OpenAI Chat Completions and Responses
  API, Anthropic Messages -- sync and async, with and without ``stream=True``,
  and the ``messages.stream()`` helper, ``SERVED_STREAM_HELPERS``)
  and guards the unsupported ones (``UNSUPPORTED_MODEL_SURFACES``) so they
  cannot silently go live. A recorded call that FAILED is served by raising the
  same SDK exception class at its position (``_model_errors``, issue #16) --
  after the delivered chunks when it was raised mid-stream; a Responses API
  response the SDK *returned* with ``status: failed`` is returned as recorded;
  it also answers Ollama ``/api/chat`` / ``/api/generate`` requests at the
  ``httpx``/``httpx2`` transport (``_ollama_serve``, ADR-0320, experimental) and
  AWS Bedrock ``Converse`` / ``ConverseStream`` requests at ``urllib3``'s
  ``HTTPConnectionPool.urlopen`` (``_bedrock_serve``, experimental);
* :class:`MockToolDispatcher` serves recorded tool results on the intercepted
  tool surfaces: MCP ``tools/call`` through ``mcp.ClientSession.call_tool``
  (ADR-0300), functions the workload declared with
  ``novafabric.capture.record.tool`` (ADR-0306, experimental) -- served before
  the function body runs -- and Google ADK tools through the NovaFabric ADK tool
  plugin (ADR-0306 slice 3, experimental).

Every action is appended to an event log the engine reads afterwards. Under the
default ``fail`` divergence policy a call with no recorded answer raises a
:class:`~novafabric.replay._errors.ReplayDivergenceError` subclass; under the
opt-in ``warn`` policy (``nova replay --permissive``) the pre-ADR-0300 behaviour
is kept -- an empty model response, live unsupported model surfaces -- and the
divergence is still recorded; an unmatched tool call runs live only if the
operator's safety-ladder flags permit its class, and never against a
``replay.yaml`` ``allow: false`` override (ADR-0306).
"""

from __future__ import annotations

import builtins
import contextvars
import functools
import importlib
import importlib.abc
import importlib.util
import inspect
import json
import logging
import os
import sys
import threading
import types
import weakref
from collections import deque
from collections.abc import Callable, Generator, Iterator, Sequence
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

from novafabric.capture import _tool_codec
from novafabric.capture.file_effects import install_replay_write_observer
from novafabric.capture.hooks._aiohttp_wire import full_url, is_websocket, request_body
from novafabric.capture.hooks._bedrock import model_path as bedrock_model_path
from novafabric.capture.hooks._finish_reason import OPENAI_COMPATIBLE_FINISH_REASONS
from novafabric.capture.hooks._mcp import (
    MCP_INPUT_REQUIRED,
    MCP_INPUT_REQUIRED_RESULT_TYPE,
    MCP_TASK_CREATED,
    MCP_TASK_RESULT_TYPE,
    MCP_TOOL_ERROR,
    MCPHook,
    _note_identity,
    numbered_init,
    session_ordinal,
)
from novafabric.capture.hooks._reply_blocks import (
    CONTENT_BLOCKS_NOT_RECORDED_EXT,
    served_reply_blocks,
)
from novafabric.capture.hooks._sdk_streams import (
    REFUSAL_EXT,
    RESPONSE_STATUS_EXT,
    RESPONSE_TRUNCATED_EXT,
    STREAM_ERROR_EVENT_EXT,
    is_raw_response_call,
)
from novafabric.capture.hooks._stream_body import eventstream_signature, ndjson_signature
from novafabric.capture.hooks._stream_fragments import (
    chat_chunk_kind,
    messages_event_kind,
    responses_event_kind,
)
from novafabric.replay._aiohttp_serve import SERVED_AIOHTTP_SURFACE, served_client_response
from novafabric.replay._bedrock_serve import (
    BEDROCK_QUEUES,
    SERVED_URLLIB3_SURFACE,
    ServedHttp,
    recorded_bedrock_hosts,
    served_response,
    unservable_reason,
)
from novafabric.replay._bedrock_serve import request_json as bedrock_request_json
from novafabric.replay._bedrock_serve import request_queue as bedrock_request_queue
from novafabric.replay._child_observer import (
    ConnectCounter,
    NativeLibraryObserver,
    NativeTransportObserver,
    SocketPathObserver,
    observe_connect,
    start_tree_observation,
)
from novafabric.replay._client_transport import (
    COUNTED_LIVE,
    SERVED_CLIENT_SURFACES,
    TRANSPORT_FOR_URL,
    covered,
    handled_upstream,
    is_handled_upstream,
    serving_transport,
)
from novafabric.replay._contract import (
    ECHO_DIFFERS,
    ECHO_NO_COUNTERPART,
    ECHO_NOT_RECORDED,
    ECHO_NOT_SENT,
    MODEL_SURFACES,
    QUEUE_PROVIDER,
    TOOL_SURFACE_ADK,
    TOOL_SURFACE_LANGCHAIN,
    TOOL_SURFACE_MCP,
    TOOL_SURFACE_OPENAI_AGENTS,
    TOOL_SURFACE_PYDANTIC_AI,
    TOOL_SURFACE_PYTHON,
    ReplayEventLog,
    ToolCallMatcher,
    comparable_server,
    interceptable_tool_calls,
    model_queue_key,
    model_queues,
    nested_boundary_ids,
    nested_within,
    normalized_arg_hash,
    not_servable_reason,
    recorded_provider_order,
    records_async_and_streamed_calls,
    request_messages,
    tool_result_messages,
    tool_surface,
)
from novafabric.replay._deployed_agent import block_remote_agent_clients
from novafabric.replay._errors import (
    ReplayDivergenceError,
    ReplayHubLookupUnservedError,
    ReplayModelRequestMismatchError,
    ReplayOrderMismatchError,
    ReplayProviderMismatchError,
    ReplayQueueExhaustedError,
    ReplayRecordedErrorUnreconstructableError,
    ReplayRecordedModelError,
    ReplayRecordedToolError,
    ReplayRecordMalformedError,
    ReplayStreamMismatchError,
    ReplayToolRecordNotServableError,
    ReplayToolUnmatchedError,
    ReplayUndeclaredToolError,
    ReplayUnhookedLibraryError,
    ReplayUnrecordedModelCallError,
    ReplayUnsupportedSurfaceError,
    ReplayWireRequestMismatchError,
)
from novafabric.replay._flags import LADDER_FLAG, ladder_flag
from novafabric.replay._hub_lookup import (
    HUB_HOST,
    HUB_LOOKUP_TARGET,
    HUB_SIDE_REQUEST_TARGET,
    SIDE_REQUEST_BODY,
    SIDE_REQUEST_STATUS,
    is_hub_agent_registry_request,
    is_hub_model_lookup,
)
from novafabric.replay._live_reach import observe_live_reach
from novafabric.replay._model_errors import (
    UnreconstructableError,
    is_recorded_model_error,
    is_returned_failed_response,
    raised_mid_stream,
    rebuild_sdk_error,
    recorded_error_type,
)
from novafabric.replay._ollama_serve import (
    SERVED_TRANSPORT_SURFACES,
    encode_objects,
    line_style,
    ollama_response_objects,
    recorded_ollama_hosts,
    request_json,
    request_queue,
)
from novafabric.replay._policy import (
    INSTALL_REQUIRED_ENV,
    LIVE_MODEL_CALLS_ENV,
    LIVE_MODEL_CALLS_REFUSE,
    SENDS_BLOCKED_ENV,
    TOOL_POLICY_ENV,
    decide_intercepted,
    gating_mutation_class,
)
from novafabric.replay._process_observer import ProcessObserver
from novafabric.replay._recorded_pack import pack_of
from novafabric.replay._request_compare import (
    ECHO_REWRITTEN,
    REQUEST_CHANGES_ENV,
    REQUEST_CHANGES_FAIL,
    REQUEST_CHECK_REWRITTEN,
    SWAPPED_REQUEST_EVENT,
    TIME_ONLY_OUTCOME,
    RecordedRequests,
    compare_request,
    compared_messages,
    describe_difference,
    differs_only_in_time,
    rewritten_at_capture,
)
from novafabric.replay._servability import (
    UNKNOWN_SYSTEM,
    is_metadata_call,
    made_by_stream_helper,
    not_servable_by_system,
)
from novafabric.replay._stream_bytes import StreamPlan, body_outcome, stream_state
from novafabric.replay._tool_call_outcomes import AFTER_DIVERGENCE
from novafabric.replay._undeclared_tools import (
    ANSWERED_EVENT,
    ASKED_EVENT,
    is_handoff_answer,
    only_tool_allowed,
    tools_offered,
)
from novafabric.replay._unrecorded_model_call import (
    MODEL_API_SURFACE,
    MODEL_BODY_SURFACE,
    UNRECORDED_MODEL_SURFACE,
    json_rpc_exempts,
    model_api_path,
    model_host,
    recorded_model_hosts,
    recorded_model_systems,
    registry_model_system,
    sends_model_request,
    unrecorded_model_call_divergence,
)
from novafabric.replay._wire_serve import (
    GENERIC_WIRE_QUEUE,
    WireResponse,
    recorded_streamed,
    request_mismatch,
)
from novafabric.replay._wire_serve import httpx_response as _wire_transport_response
from novafabric.replay._wire_serve import recorded_chunks as wire_recorded_chunks
from novafabric.replay._wire_serve import served_response as wire_served_response
from novafabric.replay._wire_serve import unservable_reason as wire_unservable_reason
from novafabric.replay._wire_tool_calls import gemini_results, wire_tool_calls

logger = logging.getLogger(__name__)

#: Exit status of a strict replay whose dispatcher could not be installed: the
#: process is stopped before the workload runs, because running it would send
#: every model call to the network under a "mocked" label.
REPLAY_DISPATCHER_UNAVAILABLE_EXIT = 86

#: Set to ``1`` by the engine for ``--refuse-undeclared``: a served model reply that
#: asks for a tool the capsule holds no result for is refused when it is served.
REFUSE_UNDECLARED_ENV = "NOVAFABRIC_REPLAY_REFUSE_UNDECLARED"


def undeclared_tool_calls(
    stored: dict[str, Any], recorded: frozenset[str]
) -> list[dict[str, Any]]:
    """The tool calls (``id``, ``name``) of a recorded model reply that *recorded* lacks.

    The reply is in the stored (provider-neutral) form every SDK surface is built
    from: ``gen_ai.response.choices[].message.tool_calls[].name``. A generic-wire
    record is served as the body the provider sent, so there the body is read.
    """
    if model_queue_key(stored) == GENERIC_WIRE_QUEUE:
        asked = wire_tool_calls(wire_recorded_chunks(stored))
        return [call for call in asked if call["name"] not in recorded]
    calls: list[dict[str, Any]] = []
    for choice in _choices(stored):
        message = choice.get("message")
        refs = message.get("tool_calls") if isinstance(message, dict) else None
        for ref in refs if isinstance(refs, list) else []:
            if not isinstance(ref, dict) or not isinstance(ref.get("name"), str):
                continue
            if ref["name"] and ref["name"] not in recorded:
                calls.append({"id": ref.get("id"), "name": ref["name"]})
    return calls


def undeclared_tool_names(stored: dict[str, Any], recorded: frozenset[str]) -> list[str]:
    """The names of :func:`undeclared_tool_calls`, each once."""
    return list(dict.fromkeys(c["name"] for c in undeclared_tool_calls(stored, recorded)))


#: Provider-finish-reason extension written at capture (issue #12).
_PROVIDER_FINISH_REASONS_EXT = "io.novafabric.provider_finish_reasons"

#: Model API surfaces mocked replay serves from the capsule (ADR-0304). Each is
#: (replay queue, module, class, attribute, async). A served ``create`` honours
#: ``stream=True`` by replaying the recorded response as a chunk/event stream.
SERVED_MODEL_SURFACES: tuple[tuple[str, str, str, str, bool], ...] = (
    ("openai", "openai.resources.chat.completions", "Completions", "create", False),
    ("openai", "openai.resources.chat.completions", "AsyncCompletions", "create", True),
    ("openai.responses", "openai.resources.responses", "Responses", "create", False),
    ("openai.responses", "openai.resources.responses", "AsyncResponses", "create", True),
    ("anthropic", "anthropic.resources.messages", "Messages", "create", False),
    ("anthropic", "anthropic.resources.messages", "AsyncMessages", "create", True),
)

#: The Anthropic ``messages.stream()`` helper, served as the SDK's own stream
#: manager over the recorded events (queue ``anthropic``, as ``create``). Only a
#: capsule that recorded a helper call is served; any other is refused as an
#: unsupported surface. Each is (module, class, attribute, async, surface).
SERVED_STREAM_HELPERS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("anthropic.resources.messages", "Messages", "stream", False,
     "anthropic.messages.stream"),
    ("anthropic.resources.messages", "AsyncMessages", "stream", True,
     "anthropic.messages.stream (async)"),
)

#: Model API surfaces mocked replay does NOT serve. Strict replay refuses them;
#: permissive replay lets them run live and counts them. Each entry is
#: (provider, module, class, attribute, human-readable surface).
UNSUPPORTED_MODEL_SURFACES: tuple[tuple[str, str, str, str, str], ...] = (
    ("openai", "openai.resources.chat.completions", "Completions", "parse",
     "openai.chat.completions.parse (structured outputs)"),
    ("openai", "openai.resources.chat.completions", "AsyncCompletions", "parse",
     "openai.chat.completions.parse (async)"),
    ("openai", "openai.resources.responses", "Responses", "parse",
     "openai.responses.parse (Responses API)"),
    ("openai", "openai.resources.responses", "AsyncResponses", "parse",
     "openai.responses.parse (Responses API, async)"),
    ("openai", "openai.resources.completions", "Completions", "create",
     "openai.completions.create (legacy text completions)"),
    ("openai", "openai.resources.completions", "AsyncCompletions", "create",
     "openai.completions.create (legacy text completions, async)"),
    ("anthropic", "anthropic.resources.beta.messages", "Messages", "create",
     "anthropic.beta.messages.create"),
    ("anthropic", "anthropic.resources.beta.messages", "AsyncMessages", "create",
     "anthropic.beta.messages.create (async)"),
    ("anthropic", "anthropic.resources.beta.messages", "Messages", "stream",
     "anthropic.beta.messages.stream"),
    ("anthropic", "anthropic.resources.beta.messages", "AsyncMessages", "stream",
     "anthropic.beta.messages.stream (async)"),
)


# ── response reconstruction ──────────────────────────────────────────────────


def _arg_hash(arguments: Any) -> str:
    """Kept for callers of the pre-ADR-0300 name; see ``normalized_arg_hash``."""
    return normalized_arg_hash(arguments)


def _arguments_json(arguments: Any) -> str:
    # Inverse of capture's parsing: an argument string the model emitted as
    # invalid JSON was kept under "_unparsed" and is served back verbatim.
    if isinstance(arguments, dict) and set(arguments) == {"_unparsed"}:
        return str(arguments["_unparsed"])
    return json.dumps(arguments if isinstance(arguments, dict) else {})


def _well_formed_ref(ref: Any) -> bool:
    return isinstance(ref, dict) and isinstance(ref.get("name"), str) and bool(ref["name"])


def _warn_truncated(surface: str, idx: int, record: dict[str, Any]) -> None:
    """Say so when the reply about to be served is only the start of the recorded one."""
    extensions = record.get("extensions")
    reason = extensions.get(RESPONSE_TRUNCATED_EXT) if isinstance(extensions, dict) else None
    if reason:
        logger.warning(
            "novafabric replay: the served reply of %s call #%d is incomplete: %s",
            surface, idx + 1, reason,
        )


def _malformed_tool_call_refs(stored: dict[str, Any]) -> int:
    """Stored tool-call entries replay cannot rebuild (no ``name``)."""
    count = 0
    for choice in stored.get("gen_ai.response.choices") or []:
        message = choice.get("message", {}) if isinstance(choice, dict) else {}
        refs = message.get("tool_calls") if isinstance(message, dict) else None
        if isinstance(refs, list):
            count += sum(1 for ref in refs if not _well_formed_ref(ref))
    return count


def _namespace(value: Any) -> Any:
    """Plain attribute objects for a JSON-shaped value (no SDK available)."""
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: _namespace(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_namespace(v) for v in value]
    return value


def _construct(sdk: str, module: str, type_name: str, data: dict[str, Any]) -> Any:
    """Build the SDK's own response type when the SDK is importable.

    Uses the SDK's ``construct_type`` -- what the SDK itself uses to parse a
    response body, without validation -- so helpers that rely on real types
    (``Response.output_text``, stream accumulators) work. Falls back to plain
    attribute objects.
    """
    try:
        models = importlib.import_module(f"{sdk}._models")
        type_ = getattr(importlib.import_module(module), type_name)
        return models.construct_type(type_=type_, value=data)
    except Exception:  # noqa: BLE001 -- no SDK / a different SDK layout
        return _namespace(data)


def _choices(stored: dict[str, Any]) -> list[dict[str, Any]]:
    raw = stored.get("gen_ai.response.choices")
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def _delivered_finish(choice: dict[str, Any]) -> str | None:
    """The finish reason a recorded choice holds; ``None`` when the provider
    delivered none (``finish_reason: null``, or a record without the key).
    Replay never substitutes one."""
    finish = choice.get("finish_reason")
    return finish if isinstance(finish, str) and finish else None


def _openai_finish(stored: dict[str, Any], position: int, choice: dict[str, Any]) -> str | None:
    """:func:`_delivered_finish`, spelled as the provider sent it where capture mapped an
    OpenAI-compatible provider's own value onto the schema enum."""
    finish = _delivered_finish(choice)
    ext = stored.get("extensions")
    raw = ext.get(_PROVIDER_FINISH_REASONS_EXT) if isinstance(ext, dict) else None
    if finish is not None and isinstance(raw, list) and position < len(raw):
        own = raw[position]
        if isinstance(own, str) and OPENAI_COMPATIBLE_FINISH_REASONS.get(own) == finish:
            return own
    return finish


def _unfinished(stored: dict[str, Any]) -> bool:
    """A record of a stream that never delivered a finish reason for some choice:
    its closing events were never delivered either, so none is served."""
    return any(_delivered_finish(c) is None for c in _choices(stored))


def _openai_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]] | None:
    refs = message.get("tool_calls")
    if not isinstance(refs, list) or not refs:
        return None
    calls = [
        {
            "id": ref.get("id", ""),
            "type": "function",
            "function": {
                "name": ref["name"],
                "arguments": _arguments_json(ref.get("arguments")),
            },
        }
        for ref in refs
        if _well_formed_ref(ref)
    ]
    return calls or None


def _recorded_refusals(stored: dict[str, Any]) -> dict[int, str]:
    """``choice index -> refusal text`` as capture recorded it (``REFUSAL_EXT``)."""
    ext = stored.get("extensions")
    raw = ext.get(REFUSAL_EXT) if isinstance(ext, dict) else None
    return {
        entry[0]: entry[1]
        for entry in (raw if isinstance(raw, list) else [])
        if isinstance(entry, list) and len(entry) == 2
        and isinstance(entry[0], int) and isinstance(entry[1], str)
    }


def _openai_chat_payload(stored: dict[str, Any]) -> dict[str, Any]:
    """The Chat Completion body a recorded call stands for.

    Recorded values only, except ``created``, which capture does not record: it
    is ``0``, as in the streamed chunks (``created: 0``) and Responses
    (``created_at: 0``), so the served object validates (``model_dump`` →
    ``model_validate`` round-trips).
    """
    choices = []
    refusals = _recorded_refusals(stored)
    for position, c in enumerate(stored.get("gen_ai.response.choices", [])):
        message = c.get("message", {})
        choices.append({
            "index": c.get("index", 0),
            "message": {
                "role": message.get("role", "assistant"),
                "content": message.get("content", ""),
                "tool_calls": _openai_tool_calls(message),
            },
            "finish_reason": _openai_finish(stored, position, c),
        })
        refusal = refusals.get(c.get("index", 0))
        if refusal is not None:
            choices[-1]["message"]["refusal"] = refusal
    prompt = stored.get("gen_ai.usage.input_tokens", 0)
    completion = stored.get("gen_ai.usage.output_tokens", 0)
    return {
        "id": stored.get("gen_ai.response.id", "replay-mocked"),
        "object": "chat.completion",
        "created": 0,
        "model": stored.get("gen_ai.response.model", ""),
        "choices": choices,
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


def _mock_openai_response(stored: dict[str, Any]) -> Any:
    # The SDK's own ChatCompletion: code that checks isinstance (the Agents SDK's
    # OpenAIChatCompletionsModel) or calls model_dump() works on a served call.
    return _construct(
        "openai", "openai.types.chat", "ChatCompletion", _openai_chat_payload(stored)
    )


def _openai_chat_chunks(
    stored: dict[str, Any], *, include_usage: bool, partial: bool = False,
    plan: StreamPlan | None = None,
) -> list[Any]:
    """A recorded Chat Completions response as the chunk stream ``stream=True`` yields.

    Per choice: the role and content, then each tool call (id and name with the
    first of its arguments), cut as *plan* recorded (a capsule without the
    fragments: one delta for the content, one per tool call), then the finish
    reason. A usage chunk
    (``choices: []``) closes the stream when the request asked for it.
    ``partial`` (a stream that raised part-way): the delivered content only --
    no finish-reason or usage chunk, which capture cannot tell were delivered.
    A choice recorded without a finish reason gets no finish-reason chunk, and
    then no usage chunk is served (the provider sends it last).
    """
    base = {
        "id": stored.get("gen_ai.response.id", "replay-mocked"),
        "object": "chat.completion.chunk",
        "created": 0,
        "model": stored.get("gen_ai.response.model", ""),
    }
    plan = plan if plan is not None else StreamPlan(stored)
    chunks: list[dict[str, Any]] = []

    def emit(index: int, delta: dict[str, Any]) -> None:
        chunks.append({**base, "choices": [
            {"index": index, "delta": delta, "finish_reason": None}
        ]})

    refusals = _recorded_refusals(stored)
    for choice_position, c in enumerate(_choices(stored)):
        index = int(c.get("index", 0) or 0)
        message = c.get("message") if isinstance(c.get("message"), dict) else {}
        assert isinstance(message, dict)
        delta: dict[str, Any] = {"role": message.get("role", "assistant")}
        content = message.get("content")
        refs = [r for r in message.get("tool_calls") or [] if _well_formed_ref(r)]
        pieces = plan.pieces(index, None, content) if isinstance(content, str) else []
        arrived = plan.role_chunk(index)
        #: The role goes out with the first tool call chunk, as it arrived.
        joined = arrived == "tool" and not pieces and bool(refs)
        if pieces and arrived is None:
            delta["content"], pieces = pieces[0], pieces[1:]
        if not joined:
            emit(index, delta)
        for piece in pieces:
            emit(index, {"content": piece})
        if index in refusals:
            # One delta: capture does not record where a refusal was cut.
            emit(index, {"refusal": refusals[index]})
        for position, ref in enumerate(refs):
            arguments = plan.arguments(index, position, ref.get("arguments"))
            if arguments is None:
                arguments = _arguments_json(ref.get("arguments"))
            pieces = plan.pieces(index, position, arguments) or [""]
            head: dict[str, Any] = {"tool_calls": [{
                "index": position,
                "id": ref.get("id", ""),
                "type": "function",
                "function": {"name": ref["name"], "arguments": pieces[0]},
            }]}
            emit(index, {**delta, **head} if joined and position == 0 else head)
            for piece in pieces[1:]:
                emit(index, {"tool_calls": [
                    {"index": position, "function": {"arguments": piece}}
                ]})
        finish = _openai_finish(stored, choice_position, c)
        if not partial and finish is not None:
            chunks.append({**base, "choices": [{
                "index": index, "delta": {}, "finish_reason": finish,
            }]})
    if include_usage and not partial and not _unfinished(stored):
        prompt = int(stored.get("gen_ai.usage.input_tokens", 0) or 0)
        completion = int(stored.get("gen_ai.usage.output_tokens", 0) or 0)
        chunks.append({**base, "choices": [], "usage": {
            "prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion,
        }})
    built = [
        _construct("openai", "openai.types.chat", "ChatCompletionChunk", chunk)
        for chunk in chunks
    ]
    plan.served_chunks(chat_chunk_kind, built)
    return built


def _responses_payload(stored: dict[str, Any]) -> dict[str, Any]:
    """The Responses API ``Response`` body a recorded call stands for (ADR-0304)."""
    rid = str(stored.get("gen_ai.response.id", "resp_replay_mocked"))
    choices = _choices(stored)
    message = choices[0].get("message") if choices else {}
    message = message if isinstance(message, dict) else {}
    finish = _delivered_finish(choices[0]) if choices else "stop"
    output: list[dict[str, Any]] = []
    if isinstance(message.get("content"), str):
        output.append({
            "type": "message",
            "id": f"msg_{rid}",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": message["content"], "annotations": []}],
        })
    for ref in message.get("tool_calls") or []:
        if _well_formed_ref(ref):
            call_id = str(ref.get("id", ""))
            output.append({
                "type": "function_call",
                "id": f"fc_{call_id}",
                "call_id": call_id,
                "name": ref["name"],
                "arguments": _arguments_json(ref.get("arguments")),
                "status": "completed",
            })
    prompt = int(stored.get("gen_ai.usage.input_tokens", 0) or 0)
    completion = int(stored.get("gen_ai.usage.output_tokens", 0) or 0)
    ext = stored.get("extensions")
    recorded = ext.get(RESPONSE_STATUS_EXT) if isinstance(ext, dict) else None
    if isinstance(recorded, dict) and isinstance(recorded.get("status"), str):
        # The provider's own status, incomplete_details and error (issue #16).
        status: dict[str, Any] = {
            "status": recorded["status"],
            "incomplete_details": recorded.get("incomplete_details"),
            "error": recorded.get("error"),
        }
    else:
        # Captured before the status was recorded: inferred from the finish reason.
        incomplete = {"length": "max_output_tokens", "content_filter": "content_filter"}
        status = {
            "status": "incomplete" if finish in incomplete else "completed",
            "incomplete_details": (
                {"reason": incomplete[finish]} if finish in incomplete else None
            ),
            "error": None,
        }
    return {
        "id": rid,
        "object": "response",
        "created_at": 0,
        "model": stored.get("gen_ai.response.model", ""),
        **status,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": prompt,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": completion,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": prompt + completion,
        },
    }


def _mock_responses_response(stored: dict[str, Any]) -> Any:
    payload = _responses_payload(stored)
    built = _construct("openai", "openai.types.responses", "Response", payload)
    if isinstance(built, types.SimpleNamespace):
        built.output_text = "".join(
            part.text
            for item in built.output if getattr(item, "type", None) == "message"
            for part in item.content if getattr(part, "type", None) == "output_text"
        )
    return built


#: The terminal stream event for each final ``Response.status`` (the three
#: events ``OpenAIResponsesStreamAccumulator`` folds as final).
_RESPONSES_TERMINAL_EVENT = {
    "completed": "response.completed",
    "incomplete": "response.incomplete",
    "failed": "response.failed",
}


def _responses_events(
    stored: dict[str, Any], *, partial: bool = False, plan: StreamPlan | None = None
) -> list[Any]:
    """A recorded Responses API call as the event stream ``stream=True`` yields.

    ``response.created`` → per output item: ``output_item.added``, its content
    (text or arguments deltas, cut as *plan* recorded) and ``output_item.done`` →
    ``response.completed`` (or ``response.incomplete`` / ``response.failed``)
    carrying the full response. ``partial`` (a stream that raised part-way, or
    that never delivered a terminal event): a text item stops after its delta --
    capture cannot tell whether its done events were delivered -- and there is
    no terminal event. A function call is only folded at capture from its
    ``output_item.done``, so it is complete. Where capture recorded the order of
    the events, they are served in that order instead
    (:func:`_in_delivered_order`). An ``error`` event the stream
    delivered (``io.novafabric.stream_error_event``) is served verbatim after the
    delivered events, before any terminal event.
    """
    payload = _responses_payload(stored)
    plan = plan if plan is not None else StreamPlan(stored)
    message = _choices(stored)[0].get("message") if _choices(stored) else None
    refs = [
        r for r in (message.get("tool_calls") if isinstance(message, dict) else None) or []
        if _well_formed_ref(r)
    ]
    calls = [item for item in payload["output"] if item["type"] == "function_call"]
    for position, (item, ref) in enumerate(zip(calls, refs, strict=True)):
        arguments = plan.arguments(0, position, ref.get("arguments"))
        if arguments is not None:
            item["arguments"] = arguments
    tool = iter(range(len(calls)))  # position among the recorded tool calls
    events: list[dict[str, Any]] = [{
        "type": "response.created",
        "response": {**payload, "status": "in_progress", "output": [],
                     "incomplete_details": None},
    }]
    if plan.in_progress:
        events.append({**events[0], "type": "response.in_progress"})
    #: Events the generated sequence leaves out of a stream that did not finish.
    closing: list[dict[str, Any]] = []
    for index, item in enumerate(payload["output"]):
        if item["type"] == "message":
            text = item["content"][0]["text"]
            empty = {**item, "status": "in_progress", "content": []}
            part = {"type": "output_text", "text": "", "annotations": []}
            events += [
                {"type": "response.output_item.added",
                 "output_index": index, "item": empty},
                {"type": "response.content_part.added",
                 "item_id": item["id"], "output_index": index, "content_index": 0,
                 "part": part},
            ]
            events += [
                {"type": "response.output_text.delta",
                 "item_id": item["id"], "output_index": index, "content_index": 0,
                 "delta": piece, "logprobs": []}
                for piece in plan.pieces(0, None, text)
            ]
            done = [
                {"type": "response.output_text.done",
                 "item_id": item["id"], "output_index": index, "content_index": 0,
                 "text": text, "logprobs": []},
                {"type": "response.content_part.done",
                 "item_id": item["id"], "output_index": index, "content_index": 0,
                 "part": {**part, "text": text}},
                {"type": "response.output_item.done", "output_index": index, "item": item},
            ]
            events += done
            if partial:
                closing += done
        else:
            position = next(tool)
            events += [
                {"type": "response.output_item.added",
                 "output_index": index,
                 "item": {**item, "arguments": "", "status": "in_progress"}},
            ]
            events += [
                {"type": "response.function_call_arguments.delta", "item_id": item["id"],
                 "output_index": index, "delta": piece}
                for piece in plan.pieces(0, position, item["arguments"])
            ]
            events += [
                {"type": "response.function_call_arguments.done", "item_id": item["id"],
                 "output_index": index, "name": item["name"],
                 "arguments": item["arguments"]},
                {"type": "response.output_item.done", "output_index": index, "item": item},
            ]
    error_event = _recorded_error_event(stored)
    if error_event is not None:
        events.append(error_event)
    final = _RESPONSES_TERMINAL_EVENT.get(payload["status"], "response.completed")
    events.append({"type": final, "response": payload})
    if partial:
        closing.append(events[-1])

    ordered = _in_delivered_order(events, plan.event_order)
    if ordered is None:
        ordered = [e for e in events if not any(e is left for left in closing)]
    else:
        first_call = len(payload["output"]) - len(calls)
        plan.served_in([
            (0, None if e["type"] == "response.output_text.delta"
             else e["output_index"] - first_call, len(e["delta"]))
            for e in ordered if e["type"].endswith(".delta")
        ])
    events = []
    for position, event in enumerate(ordered):
        # An error event keeps its recorded number, unless that would run
        # backwards: the served events before it are never more.
        recorded = event.get("sequence_number")
        events.append({**event, "sequence_number": (
            recorded if isinstance(recorded, int) and not isinstance(recorded, bool)
            and recorded >= position else position
        )})
    built = [
        _construct("openai", "openai.types.responses", "ResponseStreamEvent", event)
        for event in events
    ]
    plan.served_chunks(responses_event_kind, built)
    return built


def _in_delivered_order(
    events: list[dict[str, Any]], order: list[tuple[str, int | None, int]] | None
) -> list[dict[str, Any]] | None:
    """The rebuilt *events* in the recorded *order*, without those not delivered.

    ``None`` when there is no order, or the record cannot fill it: an event it
    names was not rebuilt, or a rebuilt delta would be left unsent (a reply that
    was redacted since, for example).
    """
    if not order:
        return None
    queues: dict[tuple[str, int | None], deque[dict[str, Any]]] = {}
    for event in events:
        queues.setdefault((event["type"], event.get("output_index")), deque()).append(event)
    ordered: list[dict[str, Any]] = []
    for kind, index, count in order:
        queue = queues.get((kind, index))
        if queue is None or not 0 < count <= len(queue):
            return None
        ordered.extend(queue.popleft() for _ in range(count))
    if any(queue for (kind, _), queue in queues.items() if kind.endswith(".delta")):
        return None
    return ordered


def _recorded_error_event(stored: dict[str, Any]) -> dict[str, Any] | None:
    """The Responses ``error`` event capture recorded verbatim, if servable."""
    ext = stored.get("extensions")
    event = ext.get(STREAM_ERROR_EVENT_EXT) if isinstance(ext, dict) else None
    if isinstance(event, dict) and isinstance(event.get("message"), str):
        return {**event, "type": "error"}
    return None


# A record carries the schema's finish-reason enum (model-call.schema.json); an
# Anthropic client expects Anthropic's own stop_reason vocabulary.
_ANTHROPIC_STOP_REASON = {
    "tool_calls": "tool_use",
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
}


def _anthropic_stop_reason(stored: dict[str, Any], finish_reason: str | None) -> str | None:
    # None: the stream delivered no stop_reason, and none is served.
    if finish_reason is None:
        return None
    # Capture keeps Anthropic's raw value additively (issue #12); serve exactly
    # that when present, so e.g. stop_sequence is not flattened to end_turn.
    ext = stored.get("extensions")
    if isinstance(ext, dict):
        raw = ext.get(_PROVIDER_FINISH_REASONS_EXT)
        if isinstance(raw, list) and raw and isinstance(raw[0], str):
            return raw[0]
    return _ANTHROPIC_STOP_REASON.get(finish_reason, finish_reason)


def _anthropic_payload(stored: dict[str, Any]) -> dict[str, Any]:
    """The Messages API ``Message`` body a recorded call stands for."""
    choices = stored.get("gen_ai.response.choices", [])
    message = choices[0].get("message", {}) if choices else {}
    content_text = message.get("content", "") or ""
    finish_reason = _delivered_finish(choices[0]) if choices else "end_turn"
    blocks: list[dict[str, Any]] = []
    if content_text:
        blocks.append({"type": "text", "text": content_text})
    for ref in message.get("tool_calls") or []:
        if _well_formed_ref(ref):
            arguments = ref.get("arguments")
            blocks.append({
                "type": "tool_use",
                "id": ref.get("id", ""),
                "name": ref["name"],
                "input": arguments if isinstance(arguments, dict) else {},
            })
    kept, _ = served_reply_blocks(stored)
    for offset, (at, block) in enumerate(kept):
        blocks.insert(min(at + offset, len(blocks)), dict(block))
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return {
        "id": stored.get("gen_ai.response.id", "replay-mocked"),
        "type": "message",
        "role": "assistant",
        "model": stored.get("gen_ai.response.model", ""),
        "content": blocks,
        "stop_reason": _anthropic_stop_reason(stored, finish_reason),
        "usage": {
            "input_tokens": stored.get("gen_ai.usage.input_tokens", 0),
            "output_tokens": stored.get("gen_ai.usage.output_tokens", 0),
        },
    }


def _mock_anthropic_response(stored: dict[str, Any]) -> Any:
    # The SDK's own Message (isinstance checks, model_dump()); attribute objects
    # without the SDK.
    extensions = stored.get("extensions")
    missing = extensions.get(CONTENT_BLOCKS_NOT_RECORDED_EXT) if extensions else None
    if missing:
        logger.warning(
            "novafabric replay: the served reply is incomplete: the capsule did not "
            "record these blocks of it: %s",
            ", ".join(f"{kind} x{count}" for kind, count in sorted(missing.items())),
        )
    _, refused = served_reply_blocks(stored)
    if refused:
        logger.warning(
            "novafabric replay: the served reply is incomplete: these blocks of it are "
            "not served: %s",
            "; ".join(f"{kind}: {reason}" for kind, reason in refused),
        )
    payload = _anthropic_payload(stored)
    built = _construct("anthropic", "anthropic.types", "Message", payload)
    if isinstance(built, types.SimpleNamespace):
        # A tool_use block's input is a JSON object (a dict in the SDK too),
        # not an attribute object.
        for block, raw in zip(built.content, payload["content"], strict=True):
            if "input" in raw:
                block.input = raw["input"]
    return built


def _kept_block_events(block: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A kept block as its ``content_block_start`` value and the deltas after it."""
    if block["type"] == "thinking":
        deltas = [
            {"type": f"{name}_delta", name: block[name]}
            for name in ("thinking", "signature") if block.get(name)
        ]
        return {**block, "thinking": "", "signature": ""}, deltas
    arguments = block.get("input")
    if isinstance(arguments, dict) and arguments:
        delta = {"type": "input_json_delta", "partial_json": _arguments_json(arguments)}
        return {**block, "input": {}}, [delta]
    return block, []


def _anthropic_events(
    stored: dict[str, Any], *, partial: bool = False, plan: StreamPlan | None = None
) -> list[Any]:
    """A recorded Messages call as the raw event stream ``stream=True`` yields.

    ``partial`` (a stream that raised part-way): the blocks that carry
    delivered content, each closed except the last (blocks stream one after
    another), and no ``message_delta`` / ``message_stop``.
    """
    plan = plan if plan is not None else StreamPlan(stored)
    message = _mock_anthropic_response(stored)
    # The served blocks as recorded, in the order of ``message.content``.
    blocks = list(_anthropic_payload(stored)["content"])
    position = -1  # of the tool_use block among the recorded tool calls
    if partial:
        blocks = [b for b in blocks if b["type"] != "text" or b["text"]]
    events: list[dict[str, Any]] = [{
        "type": "message_start",
        "message": {
            "id": message.id, "type": "message", "role": "assistant",
            "model": message.model, "content": [], "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": message.usage.input_tokens, "output_tokens": 0},
        },
    }]
    for index, block in enumerate(blocks):
        deltas: list[dict[str, Any]]
        if block["type"] == "tool_use":
            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
            # An argument string cut off mid-stream was kept verbatim under
            # "_unparsed"; _arguments_json serves it back as it was delivered.
            has_content = bool(block["input"])
            position += 1
            arguments = plan.arguments(0, position, block["input"])
            if arguments is None:
                arguments = _arguments_json(block["input"])
            deltas = [{"type": "input_json_delta", "partial_json": piece}
                      for piece in plan.pieces(0, position, arguments)]
        elif block["type"] == "text":
            start = {"type": "text", "text": ""}
            has_content = bool(block["text"])
            deltas = [{"type": "text_delta", "text": piece}
                      for piece in plan.pieces(0, None, block["text"])]
        else:
            start, deltas = _kept_block_events(block)
            has_content = bool(deltas)
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        if has_content or not partial:
            events += [
                {"type": "content_block_delta", "index": index, "delta": delta}
                for delta in deltas
            ]
        if not partial or index < len(blocks) - 1:
            events.append({"type": "content_block_stop", "index": index})
    if not partial:
        events += [
            {"type": "message_delta",
             "delta": {"stop_reason": message.stop_reason, "stop_sequence": None},
             "usage": {"output_tokens": message.usage.output_tokens}},
            {"type": "message_stop"},
        ]
    built = [
        _construct("anthropic", "anthropic.types", "RawMessageStreamEvent", event)
        for event in events
    ]
    plan.served_chunks(messages_event_kind, built)
    return built


class _NoHTTPResponse:
    """Stands in for the HTTP response of a served stream: there is none.

    SDK stream helpers (``chat.completions.stream()``, ``responses.stream()``)
    close the underlying response when they finish; closing this does nothing.
    """

    status_code = 200
    headers: dict[str, str] = {}
    request = None

    def close(self) -> None:
        return None

    async def aclose(self) -> None:
        return None


class _RecordedItems:
    """The recorded chunks of a served stream, then the recorded error if any.

    ``error``: the exception the recorded stream raised after those chunks
    (issue #16); raised once, when the consumer asks for the next chunk. A
    stream closed before then never raises it.
    """

    def __init__(self, items: list[Any], error: BaseException | None = None) -> None:
        self._iterator: Iterator[Any] = iter(items)
        self._error = error

    def next_item(self) -> Any:
        try:
            return next(self._iterator)
        except StopIteration:
            error, self._error = self._error, None
            if error is not None:
                raise error from None
            raise

    def clear(self) -> None:
        self._iterator = iter(())
        self._error = None


class _ReplayStream:
    """What a served ``stream=True`` call returns: the recorded chunks, in order."""

    response = _NoHTTPResponse()

    def __init__(self, items: list[Any], error: BaseException | None = None) -> None:
        self._items = _RecordedItems(items, error)

    def __iter__(self) -> _ReplayStream:
        return self

    def __next__(self) -> Any:
        return self._items.next_item()

    def __enter__(self) -> _ReplayStream:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._items.clear()


class _AsyncReplayStream:
    """The async counterpart of :class:`_ReplayStream`."""

    response = _NoHTTPResponse()

    def __init__(self, items: list[Any], error: BaseException | None = None) -> None:
        self._items = _RecordedItems(items, error)

    def __aiter__(self) -> _AsyncReplayStream:
        return self

    async def __anext__(self) -> Any:
        try:
            return self._items.next_item()
        except StopIteration:
            raise StopAsyncIteration from None

    async def __aenter__(self) -> _AsyncReplayStream:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        self._items.clear()


def _bedrock_sent(body: dict[str, Any], url: str) -> dict[str, Any]:
    """The Converse request as compared: Bedrock names the model in the URL."""
    parsed = bedrock_model_path(url)
    return {**body, "model": parsed[0]} if parsed is not None else body


def _include_usage(kwargs: dict[str, Any]) -> bool:
    options = kwargs.get("stream_options")
    return isinstance(options, dict) and bool(options.get("include_usage"))


def build_served_response(
    queue: str, stored: dict[str, Any], *, stream: bool, asynchronous: bool,
    kwargs: dict[str, Any] | None = None, error: BaseException | None = None,
    plan: StreamPlan | None = None,
) -> Any:
    """The object a served call returns: a response, or a recorded stream.

    ``error`` (streamed only): the recorded stream raised part-way (issue #16).
    The stream then delivers what capture recorded as delivered -- nothing when
    it raised before the first chunk -- with no closing or terminal event, and
    raises ``error`` when the consumer asks for more. A record without a finish
    reason (the stream never delivered one) is served the same way, minus the
    exception: its closing events were never delivered.
    """
    if not stream:
        if queue == "openai.responses":
            return _mock_responses_response(stored)
        if queue == "anthropic":
            return _mock_anthropic_response(stored)
        return _mock_openai_response(stored)
    partial = error is not None
    streaming = stored.get("nova.streaming")
    if partial and isinstance(streaming, dict) and not streaming.get("chunk_count"):
        items: list[Any] = []
        if plan is not None:
            plan.served_chunks(str, items)
    elif queue == "openai.responses":
        items = _responses_events(stored, partial=partial or _unfinished(stored), plan=plan)
    elif queue == "anthropic":
        items = _anthropic_events(stored, partial=partial or _unfinished(stored), plan=plan)
    else:
        items = _openai_chat_chunks(
            stored, include_usage=_include_usage(kwargs or {}), partial=partial, plan=plan,
        )
    if asynchronous:
        return _AsyncReplayStream(items, error)
    return _ReplayStream(items, error)


def _transport_response(
    module_name: str, served: tuple[list[bytes], bool], request: Any
) -> Any:
    """The ``Response`` a patched httpx/httpx2 transport returns for a served
    Ollama call (ADR-0320): status 200, the recorded body as NDJSON lines (one
    stream chunk per line) or one JSON body."""
    chunks, ndjson = served
    module = importlib.import_module(module_name)

    class _ServedBody(module.SyncByteStream, module.AsyncByteStream):  # type: ignore[misc, name-defined]
        def __iter__(self) -> Iterator[bytes]:
            yield from chunks

        async def __aiter__(self) -> Any:
            for chunk in chunks:
                yield chunk

    headers = {
        "content-type": "application/x-ndjson" if ndjson
        else "application/json; charset=utf-8",
    }
    if not ndjson:
        headers["content-length"] = str(sum(len(c) for c in chunks))
    return module.Response(200, headers=headers, stream=_ServedBody(), request=request)


def _urllib3_url(pool: Any, url: str) -> str:
    """The full URL of a ``HTTPConnectionPool.urlopen`` request (as capture builds it)."""
    from novafabric.capture.hooks._urllib3 import _build_url

    return _build_url(pool, url)


def _urlopen_arguments(
    original: Any, pool: Any, method: Any, url: Any, args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> dict[str, Any]:
    """``urlopen``'s arguments by name (urllib3 calls itself back positionally)."""
    try:
        bound = inspect.signature(original).bind(pool, method, url, *args, **kwargs)
    except (TypeError, ValueError):
        return dict(kwargs)
    named = dict(bound.arguments)
    named.update(named.pop("response_kw", None) or {})
    return named


def _cut_urllib3_class(chunks: list[bytes], reason: str) -> type:
    """``HTTPResponse`` for a body that is only the start of the reply: a read past it
    raises as a broken connection does. urllib3's own ``read(amt)`` fills *amt* to the
    end of the body and closes, which would end a cut reply like a whole one.

    ``read(amt)`` fills *amt* as on the network, across recorded pieces: the pieces are
    cut at character boundaries, not where the reads of the captured run ended.
    ``read1`` and ``stream`` hand out one recorded piece at a time, completed to *amt* when
    the captured read ended inside a character."""
    from urllib3 import HTTPResponse
    from urllib3.exceptions import ProtocolError

    left = deque(chunk for chunk in chunks if chunk)

    class _CutResponse(HTTPResponse):
        def _nf_take(self, amt: int | None) -> bytes:
            if amt == 0:
                return b""
            if not left:
                raise ProtocolError(reason)
            piece = left.popleft()
            short = 0 if amt is None else amt - len(piece)
            if short > 0 and left:
                # The captured read filled *amt* and ended inside a character, which was
                # recorded at the start of the next piece: fewer bytes short than it is wide.
                lead = left[0][0]
                width = 1 if lead < 0x80 else 2 if lead < 0xE0 else 3 if lead < 0xF0 else 4
                if short < width:
                    piece, left[0] = piece + left[0][:short], left[0][short:]
            if amt is not None and 0 < amt < len(piece):
                left.appendleft(piece[amt:])
                return piece[:amt]
            return piece

        def read(self, amt: int | None = None, *args: Any, **kwargs: Any) -> bytes:
            if amt is None or amt < 0:  # everything, which nobody recorded
                raise ProtocolError(reason)
            pieces = [self._nf_take(amt)]
            wanted = amt - len(pieces[0])
            while wanted > 0 and left:
                pieces.append(self._nf_take(wanted))
                wanted -= len(pieces[-1])
            return b"".join(pieces)

        def read1(self, amt: int | None = None, *args: Any, **kwargs: Any) -> bytes:
            return self._nf_take(amt)

        def stream(
            self, amt: int | None = 2**16, decode_content: bool | None = None
        ) -> Generator[bytes]:
            while amt != 0:
                yield self._nf_take(amt)

    return _CutResponse


def _urllib3_response(
    served: ServedHttp, named: dict[str, Any], method: str, url: str,
    response_class: type | None = None,
) -> Any:
    """A real ``urllib3.HTTPResponse`` over the served bytes, built the way the
    caller asked for it (``preload_content`` / ``decode_content``), so botocore's
    ``stream()`` / ``read()`` and its parsers run exactly as on a network body."""
    import io

    from urllib3 import HTTPResponse
    from urllib3._collections import HTTPHeaderDict

    headers = HTTPHeaderDict()
    for name, value in served.headers:
        headers.add(name, value)
    return (response_class or HTTPResponse)(
        body=io.BytesIO(served.body),
        headers=headers,
        status=served.status,
        version=11,
        reason=served.reason,
        preload_content=bool(named.get("preload_content", True)),
        decode_content=bool(named.get("decode_content", True)),
        enforce_content_length=bool(named.get("enforce_content_length", True)),
        request_method=method,
        request_url=url,
    )


#: Pre-ADR-0304 name: the non-streaming builder per provider queue.
_BUILDERS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "openai": _mock_openai_response,
    "openai.responses": _mock_responses_response,
    "anthropic": _mock_anthropic_response,
}


# ── shared plumbing ──────────────────────────────────────────────────────────


def _report_divergence(
    events: ReplayEventLog, policy: str, error: ReplayDivergenceError
) -> None:
    """Record a divergence; raise it under ``fail``, warn on stderr under ``warn``."""
    events.emit("divergence", policy=policy, **error.as_dict())
    if policy != "warn":
        raise error
    print(f"[novafabric] mocked replay (permissive): {error}", file=sys.stderr)


class _UnhookedImports(importlib.abc.MetaPathFinder):
    """Reports a library that replay could not import when it started, once an import
    of it succeeds. An import that still fails is left to fail as it would anyway."""

    def __init__(self, names: set[str], report: Callable[[str], None]) -> None:
        self._names = names
        self._report = report

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname not in self._names:
            return None
        for finder in sys.meta_path:
            find = None if finder is self else getattr(finder, "find_spec", None)
            spec = None if find is None else find(fullname, path, target)
            if spec is not None:
                self._report_once_loaded(fullname, spec.loader)
                return spec
        return None

    def _report_once_loaded(self, name: str, loader: Any) -> None:
        execute = getattr(loader, "exec_module", None)
        if execute is None:  # no way to see it finish: report it now
            self._report(name)
            return

        def exec_module(module: Any) -> None:
            execute(module)
            if module.__name__ == name and name in self._names:
                self._report(name)  # raises unless --permissive: still watched
                self._names.discard(name)

        loader.exec_module = exec_module


class _Patcher:
    """Patch class attributes and restore them exactly (own vs inherited)."""

    def __init__(self) -> None:
        self._saved: list[tuple[type, str, Any, bool]] = []
        #: Top-level names of the modules an import failed for.
        self.missing: set[str] = set()

    def patch(
        self, module_name: str, class_name: str, attr: str,
        factory: Callable[[Any], Any],
    ) -> bool:
        try:
            module = importlib.import_module(module_name)
            owner = getattr(module, class_name)
            original = getattr(owner, attr)
        except ImportError:
            self.missing.add(module_name.partition(".")[0])
            return False
        except AttributeError:
            return False
        had_own = attr in vars(owner)
        setattr(owner, attr, factory(original))
        self._saved.append((owner, attr, original, had_own))
        return True

    def restore(self) -> None:
        while self._saved:
            owner, attr, original, had_own = self._saved.pop()
            if had_own:
                setattr(owner, attr, original)
            else:
                try:
                    delattr(owner, attr)
                except AttributeError:
                    pass


# ── model calls ──────────────────────────────────────────────────────────────


class MockModelDispatcher:
    """Serve recorded model responses in recorded order.

    One queue per served surface (``_contract.model_queues``: OpenAI Chat
    Completions, OpenAI Responses API, Anthropic Messages), built from the
    servable records only. Sync and async calls to a surface share its queue,
    and ``stream=True`` replays the recorded response as a stream.
    ``divergence_policy="fail"`` (the default) raises on a call with no recorded
    answer; ``"warn"`` serves an empty response and warns, as replay did before
    ADR-0300.
    """

    def __init__(
        self,
        model_calls: list[dict[str, Any]],
        *,
        divergence_policy: str = "fail",
        events: ReplayEventLog | None = None,
        refuse_undeclared_tools: frozenset[str] | None = None,
        recorded_tool_names: frozenset[str] | None = None,
        contacted_urls: Sequence[str] = (),
    ) -> None:
        self._queues = model_queues(model_calls)
        #: ``--refuse-undeclared``: the tool names the capsule recorded. ``None`` keeps
        #: the default, where an undeclared call runs live as before.
        self._refuse_undeclared = refuse_undeclared_tools
        #: The same names, always: a served reply that asks for another one is
        #: reported, because that function runs live if the workload runs it.
        self._recorded_tool_names = recorded_tool_names
        #: The calls so reported and not answered yet: tool call id -> tool name, and
        #: whether the request that was answered with the call offered that tool.
        self._undeclared_open: dict[str, tuple[str, bool]] = {}
        #: The ids of the tool calls the recorded run sent a result back for.
        self._answered_at_capture = frozenset(
            call_id
            for record in (model_calls if isinstance(model_calls, list) else [])
            if isinstance(record, dict)
            for call_id in tool_result_messages(record.get("gen_ai.request.messages")) or ()
        )
        self._order = recorded_provider_order(model_calls)
        #: A capsule captured before ADR-0304 never recorded its async or
        #: streamed calls; serving one from the queue would hand it another
        #: call's record, so those calls stay refused (pre-0304 behaviour).
        self._legacy_capture = not records_async_and_streamed_calls(model_calls)
        self._stream_helper_recorded = any(made_by_stream_helper(r) for r in model_calls)
        self._index: dict[str, int] = dict.fromkeys(self._queues, 0)
        self._global_index = 0
        #: Held from reading a queue position to advancing it (:meth:`_queue_guard`).
        self._queue_lock = threading.RLock()
        self._queue_lock_pid = os.getpid()
        #: Global recorded position of each queue record (queue -> [position]).
        self._global_pos: dict[str, list[int]] = {q: [] for q in self._queues}
        for position, queue in enumerate(self._order):
            self._global_pos[queue].append(position)
        #: Records covered by a served nested ``record.tool`` boundary (ADR-0306
        #: slice 4): skipped, never served -- the boundary's body never ran.
        self._covered: dict[str, set[int]] = {q: set() for q in self._queues}
        self._global_covered: set[int] = set()
        #: Tool-result ids the D10 echo check already reported (each once).
        self._echo_seen: set[str] = set()
        self._policy = divergence_policy
        self._events = events or ReplayEventLog(None)
        self._patcher = _Patcher()
        self._late_imports: _UnhookedImports | None = None
        self.installed_surfaces: list[str] = []
        #: ADR-0320: hosts the capsule recorded Ollama calls to, and the URL
        #: registry (loaded at install) that classifies a transport request.
        self._ollama_hosts = recorded_ollama_hosts(
            [r for r in model_calls if isinstance(r, dict)]
        )
        #: Hosts the capsule recorded AWS Bedrock calls to (served at urllib3).
        self._bedrock_hosts = recorded_bedrock_hosts(
            [r for r in model_calls if isinstance(r, dict)]
        )
        self._registry: Any = None
        #: ADR-0324: the generic wire engine claims registry requests only when the
        #: capsule holds a servable generic-wire record (older capsules: unchanged).
        self._wire_active = bool(self._queues.get(GENERIC_WIRE_QUEUE))
        #: ADR-0319: the ``gen_ai.system`` of each recorded model call replay cannot
        #: serve. A request to one that no seam serves runs live, and is counted
        #: live where it is seen (:meth:`_count_unserved_live`).
        self._unserved_systems = frozenset(
            not_servable_by_system(model_calls if isinstance(model_calls, list) else [])
        ) - {UNKNOWN_SYSTEM}
        #: ``{host:port: gen_ai.system}`` of every endpoint the capsule recorded a
        #: model call to: a POST to one that no seam serves is a model call the
        #: capture never saw (:meth:`_count_unrecorded_live`). A redirect target has
        #: a network event and no model-call record, so *contacted_urls* count too,
        #: as ``unknown``. They queue no response.
        self._recorded_model_hosts = recorded_model_hosts([
            *(model_calls if isinstance(model_calls, list) else []),
            *({"endpoint": url} for url in contacted_urls),
        ])
        #: The providers (``gen_ai.system``) the capsule recorded calls for: a POST
        #: the URL registry classifies as one of them counts the same way.
        self._recorded_model_systems = recorded_model_systems(
            model_calls if isinstance(model_calls, list) else []
        )
        #: The capsule recorded a Hugging Face model call: a lookup of a model on the
        #: Hub is then not run live (:meth:`_refuse_hub_lookup`).
        self._refuses_hub_lookup = any(
            system.startswith("huggingface") for system in self._recorded_model_systems
        )
        #: The patched transport request methods (``HTTPTransport.handle_request``
        #: and friends): a client transport that resolves to one needs no wrapper.
        self._seam_functions: tuple[Any, ...] = ()
        #: A changed model request is a divergence (a mocked replay without
        #: ``--allow-request-changes``); otherwise it is only reported.
        self._request_changes_diverge = (
            os.environ.get(REQUEST_CHANGES_ENV) == REQUEST_CHANGES_FAIL
        )
        #: A served reply held values rewritten at capture, so later requests
        #: cannot be compared with the recorded ones.
        self._served_rewritten = False
        #: Per queue, built when a request first differs from its record.
        self._recorded_requests: dict[str, RecordedRequests] = {}
        #: ``(queue, position)`` of each request that differed from its record, and
        #: how: what is reported if a later request shows the two were exchanged.
        self._changed_requests: dict[tuple[str, int], tuple[list[str], str, str]] = {}
        #: ``(queue, position)`` already reported as swapped.
        self._reported_swaps: set[tuple[str, int]] = set()
        #: No model request without a recorded answer is sent: a strict replay, and
        #: an intervention without ``--permissive`` (whose policy stays ``warn``).
        self._refuses_live = divergence_policy != "warn" or (
            os.environ.get(LIVE_MODEL_CALLS_ENV) == LIVE_MODEL_CALLS_REFUSE
        )
        self._live_policy = "fail" if self._refuses_live else "warn"
        #: The sandbox lets no send out, so a call let through is blocked, not live.
        self._sends_blocked = os.environ.get(SENDS_BLOCKED_ENV) == "1"

    # Kept for introspection by existing callers/tests.
    @property
    def _openai_queue(self) -> list[dict[str, Any]]:
        return self._queues["openai"]

    @property
    def _anthropic_queue(self) -> list[dict[str, Any]]:
        return self._queues["anthropic"]

    @property
    def _openai_index(self) -> int:
        return self._index["openai"]

    @property
    def _anthropic_index(self) -> int:
        return self._index["anthropic"]

    def install(self) -> None:
        for queue, module_name, class_name, attr, is_async in SERVED_MODEL_SURFACES:
            if self._patcher.patch(
                module_name, class_name, attr,
                functools.partial(self._make_create, queue, is_async),
            ):
                label = f"{MODEL_SURFACES[queue]}{' (async)' if is_async else ''}"
                self.installed_surfaces.append(label)
        for module_name, class_name, attr, is_async, surface in SERVED_STREAM_HELPERS:
            if self._patcher.patch(
                module_name, class_name, attr,
                functools.partial(self._make_stream_helper, surface, is_async),
            ) and self._stream_helper_recorded:
                self.installed_surfaces.append(surface)
        for provider, module_name, class_name, attr, surface in UNSUPPORTED_MODEL_SURFACES:
            self._patcher.patch(
                module_name, class_name, attr,
                functools.partial(self._make_guard, provider, surface),
            )
        self._install_transports()
        self._watch_late_imports()

    def _watch_late_imports(self) -> None:
        """A library that could not be imported holds no patch. Report it if the
        workload imports it later: refused, or (``--permissive``) said and let run."""
        names = {name for name in self._patcher.missing if name not in sys.modules}
        if names:
            self._late_imports = _UnhookedImports(names, self._report_unhooked)
            sys.meta_path.insert(0, self._late_imports)

    def _report_unhooked(self, name: str) -> None:
        _report_divergence(self._events, self._live_policy, ReplayUnhookedLibraryError(
            f"{name} was not importable when replay started, so its calls are not "
            "intercepted; the workload imported it later: "
            + ("the import was refused; pass --permissive to allow it" if self._refuses_live
               else "its calls are not intercepted or counted (--permissive), and "
               "--hermetic blocks them" if self._sends_blocked
               else "its calls run live and are not counted (--permissive)"),
            library=name,
        ))

    def _install_transports(self) -> None:
        """ADR-0320: serve Ollama ``/api/chat`` / ``/api/generate`` at the httpx
        transport. A malformed explicit URL registry raises (install fails, and a
        strict replay stops before the workload runs)."""
        from novafabric.capture.hooks._url_registry import load_url_registry

        if self._registry is None:
            self._registry = load_url_registry()
        installed: set[str] = set()
        for module_name, class_name, attr, is_async in SERVED_TRANSPORT_SURFACES:
            if self._patcher.patch(
                module_name, class_name, attr,
                functools.partial(self._make_transport, module_name, is_async),
            ):
                installed.add(module_name)
                owner = getattr(importlib.import_module(module_name), class_name)
                self._seam_functions += (getattr(owner, attr),)
        clients: set[str] = set()
        for module_name, class_name, is_async in SERVED_CLIENT_SURFACES:
            if module_name in installed and self._patcher.patch(
                module_name, class_name, TRANSPORT_FOR_URL,
                functools.partial(self._make_transport_for_url, module_name, is_async),
            ):
                clients.add(module_name)
        for module_name in sorted(clients):
            # Named only when patched: a client library without ``_transport_for_url``
            # serves ``HTTPTransport`` clients only, and the report says so by omission.
            self.installed_surfaces.append(f"{module_name} client transports (any transport)")
        for module_name in sorted(installed):
            for queue in ("ollama.chat", "ollama.generate"):
                self.installed_surfaces.append(
                    f"{MODEL_SURFACES[queue]} ({module_name} transport)"
                )
        for module_name in sorted(installed):
            self.installed_surfaces.append(
                f"{MODEL_SURFACES[GENERIC_WIRE_QUEUE]} ({module_name} transport)"
            )
        module_name, class_name, attr = SERVED_URLLIB3_SURFACE
        if self._patcher.patch(module_name, class_name, attr, self._make_urlopen):
            for queue in BEDROCK_QUEUES:
                self.installed_surfaces.append(f"{MODEL_SURFACES[queue]} (urllib3 transport)")
            self.installed_surfaces.append(
                f"{MODEL_SURFACES[GENERIC_WIRE_QUEUE]} (urllib3 transport)"
            )
        # Always patched: a model request no record answers is judged here too. Named
        # as a serving surface only for a capsule that recorded model calls.
        if self._patcher.patch(*SERVED_AIOHTTP_SURFACE, self._make_aiohttp_request) and (
            self._wire_active or self._unserved_systems
            or self._recorded_model_hosts or self._recorded_model_systems
        ):
            self.installed_surfaces.append(
                f"{MODEL_SURFACES[GENERIC_WIRE_QUEUE]} (aiohttp transport)"
            )

    def _transport_queue(self, request: Any) -> str | None:
        """The Ollama queue a transport request is served from; ``None`` = live."""
        url = str(request.url)
        method = str(getattr(request, "method", "") or "")
        return request_queue(
            method, url, self._registry.gen_ai_system(url), self._ollama_hosts
        )

    def transport_target(self, request: Any) -> str | None:
        """The queue that claims an httpx request -- an Ollama queue, else the generic
        wire queue -- or ``None`` (pass through). A request replay already handled
        above this seam (``handled_upstream``) is never claimed again. A request
        passed through and counted live here (:meth:`_count_unserved_live`,
        :meth:`_count_unrecorded_live`) is answered ``COUNTED_LIVE``."""
        if is_handled_upstream():
            return None
        queue = self._transport_queue(request)
        if queue is not None:
            return queue
        url = str(request.url)
        if self._wire_claims(url):
            return GENERIC_WIRE_QUEUE
        if self._refuses_hub_lookup and is_hub_model_lookup(
            str(getattr(request, "method", "") or ""), url
        ):
            return HUB_LOOKUP_TARGET
        if self._refuses_hub_lookup and is_hub_agent_registry_request(
            str(getattr(request, "method", "") or ""), url
        ):
            return HUB_SIDE_REQUEST_TARGET
        def sent() -> Any:  # raises for a streaming body, which is then judged
            return request.content

        if self._count_unserved_live(url, sent) or self._count_unrecorded_live(
            str(getattr(request, "method", "") or ""), url, sent
        ):
            return COUNTED_LIVE
        return None

    def transport_answer(
        self, module_name: str, target: str, request: Any, content: bytes,
        *, asynchronous: bool,
    ) -> Any | None:
        """The served ``Response`` for a claimed request, or ``None`` when a tolerated
        divergence (``warn``) lets it run live (already counted)."""
        if target == HUB_LOOKUP_TARGET:
            self._refuse_hub_lookup(str(request.url))
            return None
        if target == HUB_SIDE_REQUEST_TARGET:
            return self._answer_hub_side_request(module_name, request)
        if target == GENERIC_WIRE_QUEUE:
            wire = self._serve_wire(
                str(request.method), str(request.url), content, asynchronous=asynchronous
            )
            return None if wire is None else _wire_transport_response(module_name, wire, request)
        served = self._serve_transport(target, request_json(content), asynchronous=asynchronous)
        return None if served is None else _transport_response(module_name, served, request)

    def _refuse_hub_lookup(self, url: str) -> None:
        """Refuse (fail) or let through live with a warning (warn) a lookup of a model on
        the Hugging Face Hub: no recorded answer exists for it, and a run that says it
        is mocked does not ask the Hub (``_hub_lookup``)."""
        _report_divergence(self._events, self._policy, ReplayHubLookupUnservedError(
            f"the lookup of a model on the Hugging Face Hub ({urlsplit(url).path}) has no "
            "recorded answer: capture records model calls, not Hub lookups; "
            + (self._let_through("running it live") if self._policy == "warn"
               else "refusing to send it"),
            provider="huggingface",
            host=HUB_HOST,
            path=urlsplit(url).path,
        ))

    def _answer_hub_side_request(self, module_name: str, request: Any) -> Any:
        """Answer a client's background Hub fetch with a local ``404``: it is no model call
        and no divergence, but a mocked replay opens no connection for it either. Reported
        as ``side_request_unserved`` (informational, ``_hub_lookup``), under any policy."""
        path = urlsplit(str(request.url)).path
        self._events.emit(
            "side_request_unserved", method=str(request.method), host=HUB_HOST, path=path,
            status=SIDE_REQUEST_STATUS,
        )
        module = importlib.import_module(module_name)
        return module.Response(
            SIDE_REQUEST_STATUS,
            headers={"content-type": "application/json"},
            content=SIDE_REQUEST_BODY,
            request=request,
        )

    def _make_transport(self, module_name: str, is_async: bool, original: Any) -> Any:
        dispatcher = self

        if is_async:

            @functools.wraps(original)
            async def handle_async_request(transport: Any, request: Any) -> Any:
                target = dispatcher.transport_target(request)
                if target not in (None, COUNTED_LIVE):
                    response = dispatcher.transport_answer(
                        module_name, target, request, await request.aread(), asynchronous=True
                    )
                    if response is not None:
                        return response
                return await original(transport, request)

            return handle_async_request

        @functools.wraps(original)
        def handle_request(transport: Any, request: Any) -> Any:
            target = dispatcher.transport_target(request)
            if target not in (None, COUNTED_LIVE):
                response = dispatcher.transport_answer(
                    module_name, target, request, request.read(), asynchronous=False
                )
                if response is not None:
                    return response
            return original(transport, request)

        return handle_request

    def _make_transport_for_url(self, module_name: str, is_async: bool, original: Any) -> Any:
        """ADR-0324 amendment: a client whose transport is not a serving seam itself
        (``MockTransport``, a delegating ``BaseTransport``, an ``HTTPTransport``
        subclass overriding ``handle_request``) gets that transport wrapped, so its
        model calls are served -- or refused, or counted live -- like any other."""
        dispatcher = self

        @functools.wraps(original)
        def transport_for_url(client: Any, url: Any) -> Any:
            transport = original(client, url)
            if covered(transport, dispatcher._seam_functions, asynchronous=is_async):
                return transport
            return serving_transport(module_name, transport, dispatcher, asynchronous=is_async)

        return transport_for_url

    def _serve_transport(
        self, queue: str, body: dict[str, Any], *, asynchronous: bool
    ) -> tuple[list[bytes], bool] | None:
        """The served body chunks and whether they are NDJSON, or ``None`` when a
        tolerated divergence (``warn``) lets the request go live."""
        stream = body.get("stream") is not False
        record, error = self._take(
            queue, stream=stream, asynchronous=asynchronous, request=body
        )
        if error is not None:  # a recorded failure is never served as a success
            raise error
        if not record:
            self._send_unanswered(queue)
            return None
        objects = ollama_response_objects(queue, record, stream=stream)
        chunks = encode_objects(objects, stream=stream, style=line_style(record))
        if stream:
            self._note_body(queue, record, ndjson_signature(b"".join(chunks)))
        return chunks, stream

    def _make_aiohttp_request(self, original: Any) -> Any:
        """Serve generic-wire calls made through an ``aiohttp`` session."""
        dispatcher = self

        @functools.wraps(original)
        async def _request(session: Any, method: Any, str_or_url: Any, **kwargs: Any) -> Any:
            claimed = dispatcher._aiohttp_claim(session, str(method), str_or_url, kwargs)
            if claimed is not None:
                url, body = claimed
                wire = dispatcher._serve_wire(str(method), url, body, asynchronous=True)
                if wire is not None:
                    return await served_client_response(
                        session, str(method), url, wire, kwargs
                    )
            return await original(session, method, str_or_url, **kwargs)

        return _request

    def _aiohttp_claim(
        self, session: Any, method: str, str_or_url: Any, kwargs: dict[str, Any]
    ) -> tuple[str, Any] | None:
        """``(URL, body)`` of an aiohttp request the generic engine serves, or
        ``None`` (pass through, counted like an unclaimed httpx request). A call
        aiohttp itself would reject passes through and consumes nothing."""
        if is_handled_upstream() or getattr(session, "closed", False) or (
            kwargs.get("data") is not None and kwargs.get("json") is not None
        ):
            return None
        url = full_url(session, str_or_url, kwargs.get("params"))
        if is_websocket(kwargs) or not self._wire_claims(url):
            def sent() -> Any:
                readable, body = request_body(session, kwargs)
                return body if readable else None

            if not self._count_unserved_live(url, sent):
                self._count_unrecorded_live(method, url, sent)
            return None
        readable, body = request_body(session, kwargs)
        # A body that cannot be read matches no recorded request.
        return url, body if readable else object()

    def _bedrock_queue(self, pool: Any, method: Any, url: Any) -> tuple[str, str] | None:
        """``(queue, full URL)`` of a urllib3 request served from the capsule, or
        ``None`` (pass through). Never raises: an unclassifiable request goes live
        exactly as it would without the dispatcher."""
        try:
            full_url = _urllib3_url(pool, str(url))
            queue = bedrock_request_queue(
                str(method or ""), full_url, self._registry.gen_ai_system(full_url),
                self._bedrock_hosts,
            )
        except Exception:  # noqa: BLE001
            return None
        return (queue, full_url) if queue is not None else None

    def _make_urlopen(self, original: Any) -> Any:
        dispatcher = self

        @functools.wraps(original)
        def urlopen(pool: Any, method: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
            target = dispatcher._bedrock_queue(pool, method, url)
            if target is None:
                wire_url = dispatcher._wire_urllib3_url(pool, url)
                if wire_url is not None:
                    named = _urlopen_arguments(original, pool, method, url, args, kwargs)
                    wire = dispatcher._serve_wire(
                        str(method or ""), wire_url, named.get("body"), asynchronous=False
                    )
                    if wire is not None:
                        return _urllib3_response(
                            ServedHttp(wire.status, wire.reason, wire.framed_headers(),
                                       wire.body),
                            named, str(method), wire_url,
                            None if wire.complete
                            else _cut_urllib3_class(wire.chunks, wire.cut_reason),
                        )
                else:
                    try:
                        sent_to = _urllib3_url(pool, str(url))
                    except Exception:  # noqa: BLE001 -- the path is still judged
                        sent_to = str(url)
                    def sent() -> Any:
                        named = _urlopen_arguments(original, pool, method, url, args, kwargs)
                        return named.get("body")

                    if not dispatcher._count_unserved_live(sent_to, sent):
                        dispatcher._count_unrecorded_live(str(method or ""), sent_to, sent)
                return original(pool, method, url, *args, **kwargs)
            queue, full_url = target
            named = _urlopen_arguments(original, pool, method, url, args, kwargs)
            served = dispatcher._serve_bedrock(
                queue, bedrock_request_json(named.get("body")), full_url
            )
            if served is None:
                return original(pool, method, url, *args, **kwargs)
            return _urllib3_response(served, named, str(method), full_url)

        return urlopen

    def _serve_bedrock(
        self, queue: str, body: dict[str, Any], url: str = ""
    ) -> ServedHttp | None:
        """The served HTTP response, or ``None`` when a tolerated divergence
        (``warn``) lets the request go live."""
        record, error = self._take(
            queue, stream=queue == BEDROCK_QUEUES[1], asynchronous=False,
            request=_bedrock_sent(body, url), unservable=unservable_reason,
        )
        if error is not None:  # a recorded failure is never served as a success
            raise error
        if not record:
            self._send_unanswered(queue)
            return None
        served = served_response(queue, record)
        if queue == BEDROCK_QUEUES[1] and served.status == 200:
            self._note_body(queue, record, eventstream_signature(served.body))
        return served

    def _note_body(
        self, queue: str, record: dict[str, Any], served: dict[str, str] | None
    ) -> None:
        """Say whether a stream served as a body is the recorded bytes."""
        self._events.emit(
            "stream_served", queue=queue, bytes=body_outcome(record, served),
            model_call_id=record.get("model_call_id"),
        )

    # ── generic wire calls (ADR-0324) ────────────────────────────────────

    def _wire_claims(self, url: str) -> bool:
        """The generic engine serves this request: the capsule holds generic-wire
        records and the URL is a registry model host. Never raises."""
        if not self._wire_active:
            return False
        try:
            return bool(self._registry.is_known(url))
        except Exception:  # noqa: BLE001 -- an unclassifiable request is not claimed
            return False

    def _count_unserved_live(
        self, url: str, sent: Callable[[], Any] = lambda: None
    ) -> bool:
        """Count a request no seam serves as a live model call when it goes to a
        ``gen_ai.system`` whose recorded calls replay cannot serve (ADR-0319): a
        generic-wire record captured without its response, an Ollama ``/api/embed``.
        Under ``--permissive`` such a call runs live; before, it reached only
        ``model_calls_not_servable`` -- a count of the recording, not of what was sent
        (c09, ``model_calls_live_undercount``). Every request is counted, retries
        included; a metadata request (Ollama ``/api/tags``, the Bedrock control
        plane) runs no model and is not. A request already counted above this seam
        (``handled_upstream``) is never counted again. Whether it was counted.
        Raises, and nothing is sent, when this replay sends no unanswered call."""
        if not self._unserved_systems or is_handled_upstream():
            return False
        try:
            system = str(self._registry.gen_ai_system(url))
            if system not in self._unserved_systems or is_metadata_call(
                {"gen_ai.system": system, "endpoint": url}
            ):
                return False
        except Exception:  # noqa: BLE001 -- the path is judged next
            return False
        if json_rpc_exempts(model_api_path(url), sent):
            return False
        self._send_unanswered(GENERIC_WIRE_QUEUE, system=system)
        return True

    def _send_unanswered(self, queue: str, **details: Any) -> None:
        """Before a call on a served surface that no record answers goes out: refuse it,
        or count it live under ``--permissive``."""
        if self._refuses_live:
            _report_divergence(self._events, "fail", ReplayUnrecordedModelCallError(
                f"a call to {MODEL_SURFACES[queue]} has no recorded answer in the "
                "capsule and was refused and not sent; "
                + ("--permissive lets the workload go on, but --hermetic still blocks the call"
                   if self._sends_blocked else "pass --permissive to send it"),
                provider=QUEUE_PROVIDER[queue],
                surface=MODEL_SURFACES[queue],
            ))
        self._emit_let_through(
            provider=QUEUE_PROVIDER[queue], surface=MODEL_SURFACES[queue], **details
        )

    def _let_through(self, live: str) -> str:
        """What a message says of a call that was not refused."""
        return "let through, but blocked by --hermetic" if self._sends_blocked else live

    def _emit_let_through(self, **fields: Any) -> None:
        """Record one such call: ``model_live``, marked when nothing could be sent."""
        if self._sends_blocked:
            fields["blocked"] = True
        self._events.emit("model_live", **fields)

    def _count_unrecorded_live(
        self, method: str, url: str, sent: Callable[[], Any] = lambda: None
    ) -> bool:
        """The rule for a POST no seam served (``_unrecorded_model_call``): one to a
        model-API path, to a host the capsule or the URL registry ties to a recorded
        provider, or with a model request as its body, is the divergence
        ``unrecorded_model_call``. It is refused (raises, nothing is sent) unless
        ``--permissive``, which prints it, counts it live and lets it run. Whether it was
        counted. *sent* reads the request body (raises for one that would have to be
        consumed)."""
        if is_handled_upstream() or method.upper() != "POST":
            return False
        path = model_api_path(url)
        host = system = None
        try:
            host = model_host(url)
            if host is not None:
                system = self._recorded_model_hosts.get(host)
                if system is None and self._recorded_model_systems:
                    named = registry_model_system(self._registry, url)
                    system = named if named in self._recorded_model_systems else None
            if path is None and system is not None and is_metadata_call(
                {"gen_ai.system": system, "endpoint": url}
            ):
                return False
        except Exception:  # noqa: BLE001 -- the path alone still decides
            system = None
        by_body = system is None and path is None
        if by_body:
            if not sends_model_request(sent):
                return False
        elif json_rpc_exempts(path, sent):
            return False
        divergence = unrecorded_model_call_divergence(
            divergence_policy=self._live_policy, host=host or "an unreadable host",
            method=method, path=path, blocked=self._sends_blocked, by_body=by_body,
        )
        _report_divergence(self._events, self._live_policy, ReplayUnrecordedModelCallError(
            divergence["message"], host=divergence["host"],
        ))
        self._emit_let_through(
            provider=system or QUEUE_PROVIDER[GENERIC_WIRE_QUEUE],
            surface=(
                UNRECORDED_MODEL_SURFACE if system
                else MODEL_BODY_SURFACE if by_body else MODEL_API_SURFACE
            ),
            system=system, host=host, unrecorded=True,
        )
        return True

    def _wire_urllib3_url(self, pool: Any, url: Any) -> str | None:
        if not self._wire_active:
            return None
        try:
            full_url = _urllib3_url(pool, str(url))
        except Exception:  # noqa: BLE001
            return None
        return full_url if self._wire_claims(full_url) else None

    def _serve_wire(
        self, method: str, url: str, body: Any, *, asynchronous: bool
    ) -> WireResponse | None:
        """The recorded response for this request, or ``None`` when a tolerated
        divergence (``warn``) lets it go live. Raises under ``fail``."""
        queue = GENERIC_WIRE_QUEUE
        provider = QUEUE_PROVIDER[queue]
        surface = MODEL_SURFACES[queue]
        payload = body if isinstance(body, (bytes, bytearray, str)) or body is None else None
        system = str(self._registry.gen_ai_system(url))
        with self._queue_guard():  # the check and the take: one record
            records = self._queues[queue]
            self._skip_covered(queue)
            idx = self._index[queue]
            stream = False
            if idx < len(records):
                record = records[idx]
                stream = recorded_streamed(record)
                if payload is None and body is not None:
                    differs: dict[str, Any] | None = {
                        "method": method.upper(), "system": system, "path": "",
                        "differs": ["body"],
                    }
                else:
                    differs = request_mismatch(
                        record, method=method, url=url,
                        body=bytes(payload) if isinstance(payload, bytearray) else payload,
                        system=system,
                    )
                if differs is not None:
                    error_type = ReplayWireRequestMismatchError
                    _report_divergence(self._events, self._live_policy, error_type(
                        f"call #{idx + 1} to {surface} ({differs['method']} {system} "
                        f"{differs['path']}) differs from the recorded request "
                        f"({', '.join(differs['differs'])} differ"
                        f"{'s' if len(differs['differs']) == 1 else ''}); "
                        + ("refusing to serve it" if self._refuses_live
                           else self._let_through("running the call live")),
                        provider=provider,
                        call_index=idx,
                        model_call_id=record.get("model_call_id"),
                        **differs,
                    ))
                    self._index[queue] += 1
                    self._global_index += 1
                    self._emit_let_through(provider=provider, surface=surface, system=system)
                    return None
            record, error = self._take(
                queue, stream=stream, asynchronous=asynchronous,
                request=request_json(
                    payload.encode() if isinstance(payload, str) else bytes(payload or b"")
                ) or None,
                unservable=wire_unservable_reason,
            )
        if error is not None:  # never the case for a wire record; fail closed anyway
            raise error
        if not record:
            self._send_unanswered(queue, system=system)
            return None
        return wire_served_response(record)

    def uninstall(self) -> None:
        if self._late_imports in sys.meta_path:
            sys.meta_path.remove(self._late_imports)
        self._late_imports = None
        self._patcher.restore()
        self._seam_functions = ()
        self.installed_surfaces = []

    def _make_create(self, queue: str, is_async: bool, original: Any) -> Any:
        dispatcher = self
        provider = QUEUE_PROVIDER[queue]

        if is_async:

            @functools.wraps(original)
            async def mock_create_async(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                refused = dispatcher._refusal(queue, kwargs, asynchronous=True)
                if refused:
                    dispatcher._unsupported(provider, refused)
                    with handled_upstream():  # counted here, never again on the wire
                        return await original(inner_self, *args, **kwargs)
                return dispatcher._serve(queue, kwargs, asynchronous=True)

            return mock_create_async

        @functools.wraps(original)
        def mock_create(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            refused = dispatcher._refusal(queue, kwargs, asynchronous=False)
            if refused:
                dispatcher._unsupported(provider, refused)
                with handled_upstream():  # counted here, never again on the wire
                    return original(inner_self, *args, **kwargs)
            return dispatcher._serve(queue, kwargs, asynchronous=False)

        return mock_create

    def _make_stream_helper(self, surface: str, is_async: bool, original: Any) -> Any:
        """``messages.stream()`` served as the SDK's own manager; the recorded
        answer is taken when the manager is entered, where the request was made."""
        guard = self._make_guard("anthropic", surface, original)
        name = "AsyncMessageStreamManager" if is_async else "MessageStreamManager"
        try:
            streaming = importlib.import_module("anthropic.lib.streaming")
            manager = getattr(streaming, name)
        except (ImportError, AttributeError):
            return guard
        if not self._stream_helper_recorded:
            return guard
        dispatcher = self

        @functools.wraps(original)
        def mock_stream(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            if args:  # keyword-only: the SDK's to reject
                return guard(inner_self, *args, **kwargs)

            def serve() -> Any:
                return dispatcher._serve(
                    "anthropic", {**kwargs, "stream": True}, asynchronous=is_async
                )

            async def serve_async() -> Any:
                return serve()

            output_format = kwargs.get(
                "output_format", getattr(importlib.import_module("anthropic"), "NOT_GIVEN", None)
            )
            return manager(serve_async() if is_async else serve, output_format=output_format)

        return mock_stream

    def _make_guard(self, provider: str, surface: str, original: Any) -> Any:
        dispatcher = self
        if inspect.iscoroutinefunction(original):

            @functools.wraps(original)
            async def async_guard(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                dispatcher._unsupported(provider, surface)
                with handled_upstream():
                    return await original(inner_self, *args, **kwargs)

            return async_guard

        @functools.wraps(original)
        def guard(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            dispatcher._unsupported(provider, surface)
            with handled_upstream():
                return original(inner_self, *args, **kwargs)

        return guard

    def _unsupported(self, provider: str, surface: str) -> None:
        """Refuse, or (``--permissive``) let through live and count it."""
        _report_divergence(self._events, self._live_policy, ReplayUnsupportedSurfaceError(
            f"{surface} is not served by mocked replay; "
            + ("refused" if self._refuses_live else self._let_through("running it live")),
            provider=provider,
            surface=surface,
        ))
        self._emit_let_through(provider=provider, surface=surface)

    def _refusal(
        self, queue: str, kwargs: dict[str, Any], *, asynchronous: bool
    ) -> str | None:
        """The unsupported surface this call is on, or ``None`` if it is served."""
        surface = MODEL_SURFACES[queue]
        if is_raw_response_call(kwargs):
            return f"{surface} via with_raw_response / with_streaming_response"
        stream = bool(kwargs.get("stream"))
        if self._legacy_capture and (asynchronous or stream):
            how = " and ".join(
                [w for w, on in (("async", asynchronous), ("stream=True", stream)) if on]
            )
            return (
                f"{surface} ({how}) -- this capsule was captured before async and "
                "streamed calls were recorded (ADR-0304); re-capture to serve them"
            )
        return None

    def cover_nested(self, boundary_ids: set[str]) -> int:
        """Skip, without serving, every not-yet-served record written inside one of
        *boundary_ids* (ADR-0306 slice 4). Returns how many were covered.

        Called when a nested ``record.tool`` boundary is served: its body never
        runs, so the model calls it made at capture are never requested. Each
        is reported as ``model_covered``, so it is neither served nor left over.
        """
        count = 0
        with self._queue_guard():
            for queue, records in self._queues.items():
                covered = self._covered[queue]
                for idx in range(self._index[queue], len(records)):
                    record = records[idx]
                    within = nested_within(record)
                    if idx in covered or within not in boundary_ids:
                        continue
                    covered.add(idx)
                    self._global_covered.add(self._global_pos[queue][idx])
                    count += 1
                    self._events.emit(
                        "model_covered",
                        provider=QUEUE_PROVIDER[queue],
                        queue=queue,
                        call_index=idx,
                        model_call_id=record.get("model_call_id"),
                        within_tool_call_id=within,
                    )
        return count

    def _queue_guard(self) -> threading.RLock:
        """The lock on the reply queues: parallel calls must not share a position."""
        if self._queue_lock_pid != os.getpid():  # a fork can copy it held
            self._queue_lock, self._queue_lock_pid = threading.RLock(), os.getpid()
        return self._queue_lock

    def _skip_covered(self, queue: str) -> None:
        covered = self._covered[queue]
        while self._index[queue] in covered:
            self._index[queue] += 1
        while self._global_index in self._global_covered:
            self._global_index += 1

    def _check_echo(
        self, queue: str, idx: int, record: dict[str, Any], request: dict[str, Any]
    ) -> None:
        """The D10 echo check (ADR-0306 slice 4): report-only, never raises.

        Compares each tool result this request sends back to the model with the
        one recorded in the request at the same served position, paired by
        ``tool_call_id``, by a digest over the secret-redacted value. A
        difference means the workload's own (undeclared) function returned
        something else than at capture. Each id is reported once -- at the
        first request that carries it -- and no value ever reaches the event
        log. A capsule that kept no request messages reports ``not_checked``,
        never ``matched``.
        """
        try:
            live = tool_result_messages(compared_messages(queue, request_messages(request)))
            if live is None:  # no readable message list: nothing to say either way
                return
            recorded_messages = tool_result_messages(
                compared_messages(queue, record.get("gen_ai.request.messages"))
            )
            recorded = recorded_messages or {}
            rewritten = self._served_rewritten or rewritten_at_capture(record)[0]
            pack = pack_of(record)
            if not any(cid not in self._echo_seen for cid in (*live, *recorded)):
                return
            base = {
                "queue": queue,
                "surface": MODEL_SURFACES[queue],
                "call_index": idx,
                "model_call_id": record.get("model_call_id"),
            }
            for cid, value in live.items():
                if cid in self._echo_seen:
                    continue
                self._echo_seen.add(cid)
                if recorded_messages is None:
                    outcome, reason = "not_checked", ECHO_NOT_RECORDED
                elif rewritten:
                    outcome, reason = "not_checked", ECHO_REWRITTEN
                elif cid not in recorded:
                    outcome, reason = "not_checked", ECHO_NO_COUNTERPART
                elif _tool_codec.echo_digest(value, pack=pack) == _tool_codec.echo_digest(
                    recorded[cid], pack=pack
                ):
                    outcome, reason = "matched", None
                else:
                    outcome, reason = "mismatched", ECHO_DIFFERS
                self._events.emit(
                    "tool_result_echo", tool_call_id=cid, outcome=outcome,
                    **({"reason": reason} if reason else {}), **base,
                )
            for cid in recorded:
                if cid in live or cid in self._echo_seen or rewritten:
                    continue
                self._echo_seen.add(cid)
                self._events.emit(
                    "tool_result_echo", tool_call_id=cid, outcome="mismatched",
                    reason=ECHO_NOT_SENT,
                    **base,
                )
        except Exception:  # noqa: BLE001 -- a report-only check never breaks a replay
            pass

    def _note_asked(
        self, queue: str, record: dict[str, Any], request: dict[str, Any] | None,
        calls: list[dict[str, Any]],
    ) -> None:
        """Report the calls of a served reply that the capsule holds no result for.
        Which of them ran is decided from what the workload sends next."""
        only, offered = only_tool_allowed(request), tools_offered(request)
        for call in calls:
            if isinstance(call["id"], str) and call["id"]:
                self._undeclared_open[call["id"]] = (call["name"], call["name"] in offered)
        self._events.emit(
            ASKED_EVENT, queue=queue,
            tool_names=list(dict.fromkeys(c["name"] for c in calls)),
            # Answered at capture: a function, not a way to ask for structured output.
            calls=[
                {**c, "output_only": c["name"] == only
                 and str(c["id"]) not in self._answered_at_capture}
                for c in calls
            ],
            model_call_id=record.get("model_call_id"),
        )

    def _note_answers(self, request: dict[str, Any]) -> None:
        """Report each undeclared call this request sends a result back for: the workload
        answered it, because replay did not. Once per call; the result is not logged."""
        if not self._undeclared_open:
            return
        try:
            results = tool_result_messages(request_messages(request)) or {}
            for call_id, value in {**results, **gemini_results(request)}.items():
                asked = self._undeclared_open.pop(call_id, None)
                if asked is not None:
                    name, offered = asked
                    self._events.emit(
                        ANSWERED_EVENT, tool_call_id=call_id, tool_name=name,
                        handoff=offered and is_handoff_answer(name, value),
                    )
        except Exception:  # noqa: BLE001 -- a report never breaks a replay
            pass

    def _check_request(
        self, queue: str, idx: int, record: dict[str, Any], request: dict[str, Any]
    ) -> None:
        """Report whether this request is the recorded one; a changed one is also
        the divergence ``model_request_mismatch`` (issue #697). Never raises and
        never changes what is served; no message value reaches the log."""
        reason = None
        try:
            rewritten, reply_rewritten = rewritten_at_capture(record)
            # A generic-wire request is only served after it matched (ADR-0324).
            if queue == GENERIC_WIRE_QUEUE:
                fields: list[str] | None = []
            elif rewritten or self._served_rewritten:
                fields, reason = None, REQUEST_CHECK_REWRITTEN
            else:
                fields = compare_request(record, request, queue)
            self._served_rewritten = self._served_rewritten or reply_rewritten
        except Exception:  # noqa: BLE001 -- a request check never breaks a replay
            fields = None
        outcome = "not_checked" if fields is None else "mismatched" if fields else "matched"
        swapped = uncertain = False
        ring: list[int] = []
        recorded = None
        try:
            if fields:
                recorded = self._recorded_requests.get(queue)
                if recorded is None:
                    recorded = RecordedRequests(self._queues[queue], queue)
                    self._recorded_requests[queue] = recorded
                swapped = recorded.swapped(idx, request)
                ring = recorded.exchanged(idx, request)
                swapped = swapped or bool(ring)
        except Exception:  # noqa: BLE001 -- no evidence of a swap
            pass
        try:
            # The exact request of another record outranks "only the clock moved".
            if fields and not swapped and differs_only_in_time(record, request, queue, fields):
                outcome = TIME_ONLY_OUTCOME
                uncertain = recorded is not None and recorded.may_be_swapped(idx)
        except Exception:  # noqa: BLE001 -- then it stays a mismatch
            pass
        self._events.emit(
            "model_request", outcome=outcome, surface=MODEL_SURFACES[queue],
            call_index=idx, model_call_id=record.get("model_call_id"),
            **({"fields": fields} if fields else {}),
            **({"reason": reason} if reason else {}),
            **({"swapped": True} if swapped else {}),
            **({"uncertain": True} if uncertain and not swapped else {}),
        )
        if not fields:
            return
        try:
            detail = describe_difference(record, request, queue, fields)
        except Exception:  # noqa: BLE001 -- the divergence is reported without detail
            detail = f"{', '.join(fields)} differ"
        self._changed_requests[(queue, idx)] = (fields, detail, outcome)
        if swapped:
            self._reported_swaps.add((queue, idx))
        for earlier in ring:
            self._report_earlier_swap(queue, earlier)
        if outcome == "mismatched" and self._request_changes_diverge:
            self._report_request_change(queue, idx, record, detail, fields, swapped)

    def _report_earlier_swap(self, queue: str, idx: int) -> None:
        """A request already reported (as matching apart from times, or as a change)
        turns out to have been exchanged with a later one."""
        if (queue, idx) in self._reported_swaps or (queue, idx) not in self._changed_requests:
            return
        self._reported_swaps.add((queue, idx))
        record = self._queues[queue][idx]
        fields, detail, outcome = self._changed_requests[(queue, idx)]
        self._events.emit(
            SWAPPED_REQUEST_EVENT, surface=MODEL_SURFACES[queue], call_index=idx,
            model_call_id=record.get("model_call_id"),
        )
        # A mismatch was already reported as one; a time-only difference was not.
        if outcome != "mismatched" and self._request_changes_diverge:
            self._report_request_change(queue, idx, record, detail, fields, True)

    def _report_request_change(
        self, queue: str, idx: int, record: dict[str, Any], detail: str,
        fields: list[str], swapped: bool,
    ) -> None:
        surface = MODEL_SURFACES[queue]
        if swapped:
            detail += (
                "; the request is exactly that of another recorded call, and the two "
                "finished in the other order than they were made, so their replies "
                "appear swapped"
            )
        error = ReplayModelRequestMismatchError(
            f"call #{idx + 1} to {surface} differs from the recorded request: {detail}; "
            "the recorded response was served; pass --allow-request-changes if the "
            "change is intended",
            provider=QUEUE_PROVIDER[queue],
            surface=surface,
            call_index=idx,
            model_call_id=record.get("model_call_id"),
            fields=fields,
        )
        self._events.emit("divergence", policy=self._policy, **error.as_dict())
        if self._policy == "warn":
            print(f"[novafabric] mocked replay (permissive): {error}", file=sys.stderr)

    def _serve(self, queue: str, kwargs: dict[str, Any], *, asynchronous: bool) -> Any:
        stream = bool(kwargs.get("stream"))
        record, error = self._take(
            queue, stream=stream, asynchronous=asynchronous, request=kwargs
        )
        if record and self._refuse_undeclared is not None:
            self._refuse_undeclared_reply(queue, record)
        plan = StreamPlan(record) if stream and record else None
        response = build_served_response(
            queue, record, stream=stream, asynchronous=asynchronous, kwargs=kwargs,
            error=error, plan=plan,
        )
        if plan is not None:
            self._events.emit(
                "stream_served", queue=queue, bytes=plan.outcome(),
                model_call_id=record.get("model_call_id"),
            )
        return response

    def _refuse_undeclared_reply(self, queue: str, record: dict[str, Any]) -> None:
        """Raise, before the reply is served, if it asks for an undeclared tool.

        The workload gets no tool call, so the function never runs. Raised whatever
        the divergence policy: the flag is an explicit refusal.
        """
        assert self._refuse_undeclared is not None
        names = undeclared_tool_names(record, self._refuse_undeclared)
        if not names:
            return
        error = ReplayUndeclaredToolError(
            f"the recorded {QUEUE_PROVIDER[queue]} reply asks for "
            f"{', '.join(repr(n) for n in names)}, which the capsule holds no recorded "
            "result for; the function was not run (--refuse-undeclared)",
            tool_names=names,
            provider=QUEUE_PROVIDER[queue],
            model_call_id=record.get("model_call_id"),
        )
        self._events.emit("divergence", policy=self._policy, **error.as_dict())
        raise error

    def _next_response(self, queue: str) -> Any:
        """Serve the next recorded response, non-streaming (pre-ADR-0304 entry)."""
        return build_served_response(
            queue, self._next_record(queue), stream=False, asynchronous=False
        )

    def _next_record(
        self, queue: str, *, stream: bool = False, asynchronous: bool = False
    ) -> dict[str, Any]:
        """The next recorded response on ``queue`` (see :meth:`_take`); raises
        the recorded SDK exception when the recorded call failed."""
        record, error = self._take(queue, stream=stream, asynchronous=asynchronous)
        if error is not None:
            raise error
        return record

    def _take(
        self, queue: str, *, stream: bool = False, asynchronous: bool = False,
        request: dict[str, Any] | None = None,
        unservable: Callable[[dict[str, Any]], str | None] | None = None,
    ) -> tuple[dict[str, Any], BaseException | None]:
        """:meth:`_take_next` as one step: no other thread reads the same position."""
        with self._queue_guard():
            return self._take_next(
                queue, stream=stream, asynchronous=asynchronous, request=request,
                unservable=unservable,
            )

    def _take_next(
        self, queue: str, *, stream: bool, asynchronous: bool,
        request: dict[str, Any] | None,
        unservable: Callable[[dict[str, Any]], str | None] | None,
    ) -> tuple[dict[str, Any], BaseException | None]:
        """The next recorded response on ``queue``; ``{}`` once a divergence is
        tolerated (``warn``). Raises under ``fail``, and for a queue with nothing left
        in any replay that sends no unanswered call: an empty reply made up for an
        intervention would decide its outcome.

        When the recorded call at this position FAILED, this raises the
        recorded SDK exception instead of returning (see
        :meth:`_recorded_exception`) -- except for a ``stream=True`` call whose
        recorded stream raised part-way: the record is returned with the
        exception, to be raised after its delivered chunks. A Responses API
        response the SDK returned with ``status: failed``, or a Responses
        stream that delivered an ``error`` event, is served as recorded, never
        raised (issue #16; ADR-0304 follow-on).

        ``unservable(record)``: why the surface cannot serve this record back (a
        reason, or ``None``), checked before the record is consumed. Under ``fail``
        the call is refused (``malformed_recorded_response``) and the record stays
        queued; under ``warn`` its position is consumed and ``{}`` is returned, so
        the caller runs the call live."""
        provider = QUEUE_PROVIDER[queue]
        surface = MODEL_SURFACES[queue]
        records = self._queues[queue]
        self._skip_covered(queue)
        idx = self._index[queue]
        if idx >= len(records):
            self._index[queue] += 1
            others = {
                q: len(r) - self._index[q]
                for q, r in self._queues.items()
                if q != queue and self._index[q] < len(r)
            }
            cls = ReplayProviderMismatchError if others else ReplayQueueExhaustedError
            detail = (
                f"; recorded responses remain unconsumed for "
                f"{sorted(MODEL_SURFACES[q] for q in others)}"
                if others else ""
            )
            _report_divergence(self._events, self._live_policy, cls(
                f"no recorded {provider} response left for call #{idx + 1} to "
                f"{surface} (capsule recorded {len(records)}){detail}"
                + ("" if self._refuses_live else "; serving an empty response"),
                provider=provider,
                call_index=idx,
                recorded_queue_length=len(records),
                surface=surface,
            ))
            return {}, None
        position = self._global_index
        if position < len(self._order) and self._order[position] != queue:
            expected = self._order[position]
            _report_divergence(self._events, self._policy, ReplayOrderMismatchError(
                f"call #{position + 1} went to {surface}; the capsule recorded "
                f"{MODEL_SURFACES[expected]} at that position",
                provider=provider,
                expected_provider=QUEUE_PROVIDER[expected],
                surface=surface,
                expected_surface=MODEL_SURFACES[expected],
                global_call_index=position,
            ))
        record = records[idx]
        if request is not None:
            self._note_answers(request)
            self._check_echo(queue, idx, record, request)
            self._check_request(queue, idx, record, request)
        if is_recorded_model_error(record) and not is_returned_failed_response(record):
            exc = self._recorded_exception(
                queue, idx, record, stream=stream, asynchronous=asynchronous
            )
            if stream and raised_mid_stream(record):
                _warn_truncated(surface, idx, record)
                return record, exc
            raise exc
        malformed = _malformed_tool_call_refs(record)
        if malformed:
            _report_divergence(self._events, self._policy, ReplayRecordMalformedError(
                f"recorded {surface} response #{idx + 1} has {malformed} tool-call "
                "entr" + ("y" if malformed == 1 else "ies") + " without a name; "
                + ("served without them" if self._policy == "warn" else "refusing to serve it"),
                provider=provider,
                call_index=idx,
                model_call_id=record.get("model_call_id"),
            ))
        reason = unservable(record) if unservable is not None else None
        if reason is not None:
            _report_divergence(self._events, self._policy, ReplayRecordMalformedError(
                f"recorded {surface} response #{idx + 1} cannot be served: {reason}; "
                + ("refusing to serve it" if self._refuses_live
                   else self._let_through("running the call live")),
                provider=provider,
                call_index=idx,
                model_call_id=record.get("model_call_id"),
            ))
            self._index[queue] += 1
            self._global_index += 1
            return {}, None
        # A generic-wire request is matched and served by the record's own framing.
        recorded = stream_state(record)
        if (queue != GENERIC_WIRE_QUEUE and _choices(record)
                and recorded is not None and recorded != stream):
            asked, got = ("a stream", "a response") if stream else ("a response", "a stream")
            _report_divergence(self._events, self._policy, ReplayStreamMismatchError(
                f"call #{idx + 1} to {surface} asks for {asked}; the recorded call "
                f"returned {got}; "
                + ("serving it as asked" if self._policy == "warn" else "refusing to serve it"),
                provider=provider,
                call_index=idx,
                model_call_id=record.get("model_call_id"),
            ))
        self._index[queue] += 1
        self._global_index += 1
        self._events.emit(
            "model_served",
            provider=provider,
            queue=queue,
            call_index=idx,
            model_call_id=record.get("model_call_id"),
            stream=stream,
            asynchronous=asynchronous,
        )
        _warn_truncated(surface, idx, record)
        if self._recorded_tool_names is not None:
            calls = undeclared_tool_calls(record, self._recorded_tool_names)
            if calls:
                self._note_asked(queue, record, request, calls)
        return record, None

    def _recorded_exception(
        self, queue: str, idx: int, record: dict[str, Any], *,
        stream: bool, asynchronous: bool,
    ) -> BaseException:
        """The exception the recorded call raised, to raise at this position.

        Built with the SDK's own class from the record's
        ``io.novafabric.sdk_error`` detail (``_model_errors``). When it cannot
        be rebuilt faithfully the call is refused (``fail``: the divergence is
        raised here, before any chunk is served, and the record is not
        consumed, as for a malformed response) or, under ``warn``, a
        :class:`ReplayRecordedModelError` stand-in with the recorded type and
        message is returned. Consumes the record otherwise.
        """
        provider = QUEUE_PROVIDER[queue]
        surface = MODEL_SURFACES[queue]
        error_type = recorded_error_type(record)
        faithful = True
        try:
            exc: BaseException = rebuild_sdk_error(record)
        except UnreconstructableError as why:
            refusal = ReplayRecordedErrorUnreconstructableError(
                f"recorded {surface} call #{idx + 1} failed with "
                f"{error_type or 'an error'}, which mocked replay cannot raise "
                f"faithfully: {why}; "
                + ("raising a stand-in ReplayRecordedModelError"
                   if self._policy == "warn" else "refusing the call"),
                provider=provider,
                call_index=idx,
                model_call_id=record.get("model_call_id"),
                error_type=error_type,
                reason=str(why),
                surface=surface,
            )
            _report_divergence(self._events, self._policy, refusal)
            error = record.get("error")
            message = str(error.get("message", "")) if isinstance(error, dict) else ""
            exc = ReplayRecordedModelError(error_type, message)
            faithful = False
        self._index[queue] += 1
        self._global_index += 1
        self._events.emit(
            "model_served",
            provider=provider,
            queue=queue,
            call_index=idx,
            model_call_id=record.get("model_call_id"),
            stream=stream,
            asynchronous=asynchronous,
            recorded_error=error_type or type(exc).__name__,
            faithful=faithful,
        )
        return exc


# ── tool calls ───────────────────────────────────────────────────────────────


def _mcp_sdk_error(rpc_error: dict[str, Any]) -> Exception | None:
    """The exception the installed MCP SDK raises for *rpc_error*, so the workload's
    own ``except`` catches it: ``MCPError`` in 2.x, ``McpError`` in 1.x. ``None``
    without an SDK that has either."""
    code = int(rpc_error.get("code", -32603))
    message = str(rpc_error.get("message", ""))
    data = rpc_error.get("data")
    try:
        exceptions: Any = importlib.import_module("mcp.shared.exceptions")
        if hasattr(exceptions, "MCPError"):
            error = exceptions.MCPError(code, message, data)
        else:
            from mcp.types import ErrorData

            error = exceptions.McpError(ErrorData(code=code, message=message, data=data))
    except (ImportError, AttributeError):
        return None
    return error if isinstance(error, Exception) else None


def _raise_recorded_tool_error(record: dict[str, Any], envelope: Any) -> NoReturn:
    rpc_error = envelope.get("error") if isinstance(envelope, dict) else None
    if isinstance(rpc_error, dict):
        sdk_error = _mcp_sdk_error(rpc_error)
        if sdk_error is not None:
            raise sdk_error
        raise ReplayRecordedToolError("McpError", str(rpc_error.get("message", "")))
    raw_error = record.get("error")
    error: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
    raise ReplayRecordedToolError(
        str(error.get("type", "")), str(error.get("message", "recorded tool call failed"))
    )


def _mcp_unfinished_from(
    model_name: str, payload: dict[str, Any], record: dict[str, Any], envelope: Any
) -> Any:
    """A recorded answer that does not finish the call, as the SDK returned it.

    *model_name* is the SDK's model of it: ``InputRequiredResult`` for
    ``input_required``, ``CreateTaskResult`` for ``task``. An SDK without it accepts
    such an answer only when it is also a valid ``CallToolResult``; otherwise the
    original caller got no result, so none is invented here.
    """
    try:
        import mcp.types as mcp_types

        model = getattr(mcp_types, model_name, None) or mcp_types.CallToolResult
        return model.model_validate(payload)
    except Exception:  # noqa: BLE001 -- not buildable by this SDK: fail as recorded
        _raise_recorded_tool_error(record, envelope)


def _mcp_result_from_record(record: dict[str, Any]) -> Any:
    """Rebuild the ``CallToolResult`` a recorded MCP ``tools/call`` returned.

    The JSON-RPC response envelope (verbatim under ``nova mcp-proxy``) is
    preferred over the hook's serialized ``result``.
    """
    raw_mcp = record.get("mcp")
    mcp: dict[str, Any] = raw_mcp if isinstance(raw_mcp, dict) else {}
    envelope = mcp.get("response_envelope")
    payload: Any = None
    if isinstance(envelope, dict) and isinstance(envelope.get("result"), dict):
        payload = envelope["result"]
    elif isinstance(record.get("result"), dict):
        payload = record["result"]
    # A tool the server reported failing (``isError: true``) is recorded as an error,
    # but the original call *returned* that result: serve it, do not raise.
    raw_error = record.get("error")
    error_type = raw_error.get("type") if isinstance(raw_error, dict) else None
    # Likewise an ``input_required`` round or a task handle: the call returned it.
    for unfinished, result_type, model_name in (
        (MCP_INPUT_REQUIRED, MCP_INPUT_REQUIRED_RESULT_TYPE, "InputRequiredResult"),
        (MCP_TASK_CREATED, MCP_TASK_RESULT_TYPE, "CreateTaskResult"),
    ):
        if (
            error_type == unfinished and isinstance(payload, dict)
            and payload.get("resultType") == result_type
        ):
            return _mcp_unfinished_from(model_name, payload, record, envelope)
    tool_reported = (
        error_type == MCP_TOOL_ERROR
        and isinstance(payload, dict) and payload.get("isError") is True
    )
    if (record.get("status") not in (None, "success") and not tool_reported) or (
        isinstance(envelope, dict) and "error" in envelope
    ):
        _raise_recorded_tool_error(record, envelope)
    payload = payload or {"content": []}
    try:
        from mcp.types import CallToolResult

        return CallToolResult.model_validate(payload)
    except Exception:  # noqa: BLE001 -- lossy record or no mcp SDK: rebuild by attribute
        content = [
            types.SimpleNamespace(**item) if isinstance(item, dict) else item
            for item in payload.get("content") or []
        ]
        return _unvalidated_call_tool_result(
            content, bool(payload.get("isError", False)), payload.get("structuredContent")
        )


def _unvalidated_call_tool_result(content: list[Any], is_error: bool, structured: Any) -> Any:
    """A recorded result the SDK's own model refuses, as an instance of that model: the
    2.x ``Client`` accepts nothing else, and names the attributes ``is_error`` and
    ``structured_content`` where 1.x has the wire names."""
    values = {"content": content, "isError": is_error, "structuredContent": structured}
    try:
        from mcp.types import CallToolResult
    except ImportError:
        return types.SimpleNamespace(**values, meta=None)
    names = {field.alias or name: name for name, field in CallToolResult.model_fields.items()}
    return CallToolResult.model_construct(**{names.get(k, k): v for k, v in values.items()})


#: Env var carrying the mutation classes the operator's ladder flags permit
#: (``ReplayFlags.permits``), comma-separated; absent means ``none`` only.
TOOL_LADDER_ENV = "NOVAFABRIC_REPLAY_TOOL_LADDER"

#: The ladder flag that permits each mutation class (ADR-0012).
_LADDER_FLAG: dict[str, str] = LADDER_FLAG


def _ladder_from_env() -> frozenset[str]:
    raw = os.environ.get(TOOL_LADDER_ENV, "")
    classes = {c.strip() for c in raw.split(",") if c.strip()}
    return frozenset(classes | {"none"})


def _overrides_from_env() -> dict[str, bool]:
    """The ``replay.yaml`` override table the engine resolved (ADR-0306 D8):
    tool name -> ``allow``. Absent means no override. A table that cannot be
    read raises, so a strict replay (or one with an ``allow: false`` override)
    stops before the workload runs rather than enforce nothing."""
    path = os.environ.get(TOOL_POLICY_ENV, "")
    if not path:
        return {}
    table = json.loads(Path(path).read_text())
    overrides = table.get("overrides") if isinstance(table, dict) else None
    if not isinstance(overrides, dict):
        raise ValueError(f"{TOOL_POLICY_ENV}: no 'overrides' table")
    out: dict[str, bool] = {}
    for name, entry in overrides.items():
        allow = entry.get("allow") if isinstance(entry, dict) else None
        if not isinstance(allow, bool):
            raise ValueError(f"{TOOL_POLICY_ENV}: override {name!r} has no boolean 'allow'")
        out[str(name)] = allow
    return out


def _override_label(override: bool | None) -> str | None:
    return None if override is None else ("allow" if override else "deny")


def _divergence_outcome(
    *, live: bool, policy: str, override: bool | None, gating: str, permitted: bool,
    subject: str,
) -> str:
    """Why a diverging call ran live or was refused, for its error message."""
    if live:
        return (
            f"running {subject} live (--permissive; mutation_class {gating!r} is "
            "permitted by the operator's ladder flag)"
        )
    if override is False:
        return (
            f"{subject} was not run: replay.yaml tool_overrides `allow: false` -- "
            "never run live, even under --permissive"
        )
    if policy != "warn":
        return f"{subject} was not run"
    note = (
        "; replay.yaml `allow: true` is not honoured without it"
        if override is True and not permitted else ""
    )
    return (
        f"{subject} was not run: under --permissive an unmatched call runs live "
        f"only when the operator's ladder flag permits mutation_class {gating!r} "
        f"({ladder_flag(gating)}){note}"
    )


def _recorded_python_exception(record: dict[str, Any]) -> Exception:
    """The exception a recorded ``record.tool`` failure is re-raised as (ADR-0306 D4).

    The recorded class is used only when capture marked it as living in
    ``builtins`` **and** ``getattr(builtins, type)`` is an ``Exception``
    subclass -- never ``BaseException``, so a capsule cannot raise
    ``SystemExit`` or ``KeyboardInterrupt`` into the workload, and nothing is
    ever imported by name. Anything else is ``ReplayRecordedToolError``.
    """
    raw_error = record.get("error")
    error: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
    type_name = str(error.get("type", ""))
    message = str(error.get("message", ""))
    ext = record.get("extensions")
    if isinstance(ext, dict) and ext.get(_tool_codec.EXCEPTION_BUILTIN_EXT) is True:
        cls = getattr(builtins, type_name, None) if type_name.isidentifier() else None
        if isinstance(cls, type) and issubclass(cls, Exception):
            try:
                return cls(message)
            except Exception:  # noqa: BLE001 -- needs other constructor args
                pass
    return ReplayRecordedToolError(type_name, message or "recorded tool call failed")


class _PythonToolServer:
    """Serves ``record.tool`` calls from python-surface records (ADR-0306 D5-D7).

    Registered as the façade's tool handler, so a decorated call asks it
    *before* the function body runs. Its matcher holds python-surface records
    only: a python record never answers an MCP call, and the reverse.
    """

    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        divergence_policy: str,
        events: ReplayEventLog,
        permitted: frozenset[str],
        overrides: dict[str, bool] | None = None,
        on_served: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._matcher = ToolCallMatcher(records)
        self._policy = divergence_policy
        self._events = events
        self._permitted = permitted
        self._overrides = dict(overrides or {})
        #: Called with each served record before its value is returned, so the
        #: records nested inside it are covered (ADR-0306 slice 4).
        self._on_served = on_served

    def call(
        self, spec: Any, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any:
        served, value = self._resolve(spec, args, kwargs)
        return value if served else fn(*args, **kwargs)

    async def call_async(
        self, spec: Any, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any:
        served, value = self._resolve(spec, args, kwargs)
        return value if served else await fn(*args, **kwargs)

    def _resolve(
        self, spec: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> tuple[bool, Any]:
        """``(True, value)`` to serve, ``(False, None)`` to run the body live;
        raises to refuse (a divergence) or to replay a recorded failure."""
        # A call that does not bind raises the TypeError the function itself
        # would raise -- before its body could run.
        call = _tool_codec.canonical_call(spec.signature, spec.ignore, args, kwargs)
        override = self._overrides.get(spec.name)
        mutation_class = str(spec.mutation_class)
        if override is True and mutation_class in self._permitted:
            # ADR-0306 D8: `allow: true` from the capsule plus the operator's
            # ladder flag -- re-execute. A matching record is consumed (it was
            # asked for), so leftover accounting stays exact; nothing is served.
            consumed = call.not_canonical is None and self._matcher.match_digest(
                None, spec.name, self._matcher.digest(call.arguments),
                raw_digest=call.raw_digest,
            ).record is not None
            self._events.emit(
                "tool_live", tool_name=spec.name, surface=TOOL_SURFACE_PYTHON,
                mutation_class=mutation_class, override="allow", consumed=consumed,
            )
            return False, None
        if call.not_canonical is not None:
            return self._diverge(
                spec, ReplayToolRecordNotServableError, None,
                "cannot be matched", call.not_canonical, consumed=False,
            )
        digest = str(call.digest)
        match = self._matcher.match_digest(
            None, spec.name, self._matcher.digest(call.arguments), raw_digest=call.raw_digest
        )
        if match.record is None:
            return self._diverge(
                spec, ReplayToolUnmatchedError, digest,
                "has no unconsumed recorded result", str(match.reason),
            )
        reason = not_servable_reason(match.record)
        if reason is not None:
            return self._diverge(
                spec, ReplayToolRecordNotServableError, digest,
                "matched a recorded call that cannot be served", reason, consumed=True,
            )
        self._events.emit(
            "tool_mocked",
            tool_name=spec.name,
            record_id=match.record.get("tool_call_id"),
            how=match.how,
            surface=TOOL_SURFACE_PYTHON,
        )
        if self._on_served is not None:
            self._on_served(match.record)
        if match.record.get("status", "success") != "success":
            raise _recorded_python_exception(match.record)
        ok, value = _tool_codec.decode_result(match.record)
        if not ok:  # a slice-1 nested-only record: servable since slice 4, value kept
            result = match.record.get("result")
            value = result.get("value") if isinstance(result, dict) else None
        return True, value

    def _diverge(
        self, spec: Any, error_cls: type[ReplayDivergenceError], digest: str | None,
        what: str, reason: str, **extra: Any,
    ) -> tuple[bool, Any]:
        mutation_class = str(spec.mutation_class)
        override = self._overrides.get(spec.name)
        permitted = mutation_class in self._permitted
        live = decide_intercepted(
            override=override, servable_match=False, permitted=permitted,
            permissive=self._policy == "warn",
        ) == "live"
        outcome = _divergence_outcome(
            live=live, policy=self._policy, override=override,
            gating=mutation_class, permitted=permitted, subject="the function body",
        )
        label = _override_label(override)
        if label is not None:
            extra["override"] = label
        error = error_cls(
            f"{TOOL_SURFACE_PYTHON}({spec.name!r}) {what}: {reason}; {outcome}",
            tool_name=spec.name,
            arguments_hash=digest,
            reason=reason,
            surface=TOOL_SURFACE_PYTHON,
            mutation_class=mutation_class,
            **extra,
        )
        _report_divergence(self._events, self._policy, error)  # raises under ``fail``
        if live:
            self._events.emit(
                "tool_live", tool_name=spec.name, surface=TOOL_SURFACE_PYTHON,
                mutation_class=mutation_class, **{AFTER_DIVERGENCE: True},
            )
            return False, None
        self._events.emit(
            "tool_refused", tool_name=spec.name, surface=TOOL_SURFACE_PYTHON,
            mutation_class=mutation_class, **{AFTER_DIVERGENCE: True},
            **({"override": label} if label is not None else {}),
        )
        raise error


#: Set while a ``call_tool`` the dispatcher let run live is running, so the
#: ``tools/call`` it sends through the lower methods is not judged twice.
_CALL_TOOL_LIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_replay_call_tool_live", default=False
)


class MockToolDispatcher:
    """Serve recorded tool results, one-to-one (ADR-0300, ADR-0306).

    Two surfaces, each with its own matcher (a record answers only calls on the
    surface it was recorded on):

    * MCP ``tools/call`` through a patch of ``mcp.ClientSession.call_tool``; a
      ``tools/call`` sent with the SDK's ``send_request`` (or, in 2.x, ``request``)
      instead is never served (capture records ``call_tool`` only) and is refused
      like any unmatched call;
    * ``record.tool`` functions through a server registered with the façade
      (ADR-0306, experimental), asked before the function body runs;
    * Google ADK tools through a server registered with the ADK tool seam
      (``adapters._adk_tool_seam``; ADR-0306 slice 3, experimental), asked by
      the NovaFabric ADK tool plugin's ``before_tool_callback``;
    * OpenAI Agents SDK, LangChain and Pydantic AI tools through servers registered
      with their seams in the same way (experimental).

    A call with no unconsumed record is refused under ``fail`` -- the live tool
    is never executed. Under ``warn`` an unmatched call runs live only if the
    operator's ladder flags permit its mutation class -- the declared one for
    ``record.tool``, always ``unknown`` for MCP (ADR-0306 D7, Q3).

    ``overrides`` is the ``replay.yaml`` table (tool name -> ``allow``), applied
    on every surface through ``_policy.decide_intercepted`` (ADR-0306 D8):
    ``allow: false`` refuses an unmatched call even under ``warn``; ``allow:
    true`` re-executes a call only when the ladder permits its class.
    """

    def __init__(
        self,
        tool_calls: list[dict[str, Any]],
        *,
        divergence_policy: str = "fail",
        events: ReplayEventLog | None = None,
        permitted_mutation_classes: frozenset[str] = frozenset({"none"}),
        overrides: dict[str, bool] | None = None,
        model_dispatcher: MockModelDispatcher | None = None,
    ) -> None:
        intercepted = interceptable_tool_calls(tool_calls)
        #: Every tool record, interceptable or not: nesting is a tree over all of
        #: them (a boundary nested in a boundary nested in ...).
        self._all_tool_calls = [r for r in tool_calls if isinstance(r, dict)]
        self._model = model_dispatcher
        self._matcher = ToolCallMatcher(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_MCP]
        )
        #: MCP sessions that are entered and not left.
        self._open_sessions: weakref.WeakSet[Any] = weakref.WeakSet()
        self._policy = divergence_policy
        self._events = events or ReplayEventLog(None)
        self._permitted = permitted_mutation_classes
        self._overrides = dict(overrides or {})
        self._python = _PythonToolServer(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_PYTHON],
            divergence_policy=divergence_policy,
            events=self._events,
            permitted=permitted_mutation_classes,
            overrides=self._overrides,
            on_served=self._cover_nested,
        )
        from novafabric.replay._adk_tool_server import AdkToolServer

        self._adk = AdkToolServer(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_ADK],
            divergence_policy=divergence_policy,
            events=self._events,
            permitted=permitted_mutation_classes,
            overrides=self._overrides,
            # ADR-0306 r3c: a served ADK tool (an AgentTool) covers its body's calls.
            on_served=self._cover_nested,
        )
        from novafabric.replay._oai_tool_server import OaiToolServer

        self._oai = OaiToolServer(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_OPENAI_AGENTS],
            divergence_policy=divergence_policy,
            events=self._events,
            permitted=permitted_mutation_classes,
            overrides=self._overrides,
            # ADR-0306 r3c: a served Agents SDK tool (Agent.as_tool) covers its body's calls.
            on_served=self._cover_nested,
        )
        from novafabric.replay._langchain_tool_server import LangChainToolServer

        self._langchain = LangChainToolServer(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_LANGCHAIN],
            divergence_policy=divergence_policy,
            events=self._events,
            permitted=permitted_mutation_classes,
            overrides=self._overrides,
            # ADR-0306 r3b: a served sub-agent tool covers what its body did.
            on_served=self._cover_nested,
        )
        from novafabric.replay._pydantic_ai_tool_server import PydanticAiToolServer

        self._pydantic_ai = PydanticAiToolServer(
            [r for r in intercepted if tool_surface(r) == TOOL_SURFACE_PYDANTIC_AI],
            divergence_policy=divergence_policy,
            events=self._events,
            permitted=permitted_mutation_classes,
            overrides=self._overrides,
            on_served=self._cover_nested,
        )
        self._previous_adk_handler: Any = None
        self._previous_oai_handler: Any = None
        self._previous_langchain_handler: Any = None
        self._previous_pydantic_ai_handler: Any = None
        self._previous_handler: Any = None
        self._handler_registered = False
        self._patcher = _Patcher()
        self.installed_surfaces: list[str] = []

    def _cover_nested(self, record: dict[str, Any]) -> None:
        """Consume as covered every record written inside a served boundary.

        ADR-0306 slice 4 (D3's nested coverage): a served ``record.tool``
        boundary -- or a served framework tool whose body made calls (a sub-agent
        tool: LangChain since r3b, ADK and the Agents SDK since r3c) -- never
        runs its body, so the model calls, MCP calls,
        framework tool calls and inner boundaries it made at capture are never
        requested. Records marked
        ``within_tool_call_id`` (transitively) are consumed as ``covered``
        instead of being reported unconsumed. A nested call capture could not
        mark (made from a raw thread) stays unconsumed: the replay fails closed.
        """
        ext = record.get("extensions")
        nested = ext.get(_tool_codec.NESTED_RECORDS_EXT) if isinstance(ext, dict) else None
        boundary = record.get("tool_call_id")
        if type(nested) is not int or nested <= 0 or not isinstance(boundary, str):
            return
        ids = nested_boundary_ids(boundary, self._all_tool_calls)
        covers: tuple[tuple[str, Callable[[set[str]], list[dict[str, Any]]]], ...] = (
            (TOOL_SURFACE_MCP, self._matcher.cover),
            (TOOL_SURFACE_PYTHON, self._python._matcher.cover),
            (TOOL_SURFACE_ADK, self._adk.cover),
            (TOOL_SURFACE_OPENAI_AGENTS, self._oai.cover),
            (TOOL_SURFACE_LANGCHAIN, self._langchain.cover),
            (TOOL_SURFACE_PYDANTIC_AI, self._pydantic_ai.cover),
        )
        for surface, cover in covers:
            for rec in cover(ids):
                self._events.emit(
                    "tool_covered", tool_name=rec.get("tool_name"),
                    record_id=rec.get("tool_call_id"), surface=surface,
                    within_tool_call_id=nested_within(rec),
                )
        if self._model is not None:
            self._model.cover_nested(ids)

    def lookup(
        self, tool_call_id: str | None, tool_name: str, arguments: Any
    ) -> dict[str, Any] | None:
        """Match and CONSUME one recorded MCP call; ``None`` when unmatched."""
        return self._matcher.match(tool_call_id, tool_name, arguments).record

    def install(self) -> None:
        if self._patcher.patch(
            "mcp.client.session", "ClientSession", "call_tool", self._make_call_tool
        ):
            self.installed_surfaces.append(TOOL_SURFACE_MCP)
            # Numbered as capture numbers them: the order the program connects in.
            self._patcher.patch("mcp.client.session", "ClientSession", "__init__", numbered_init)
            self._patcher.patch(
                "mcp.client.session", "ClientSession", "__aenter__", self._make_enter
            )
            self._patcher.patch(
                "mcp.client.session", "ClientSession", "__aexit__", self._make_exit
            )
            # Where a session learns which server it talks to (``initialize``, or a
            # listing in the protocol without a handshake).
            for method in ("initialize", "list_tools"):
                self._patcher.patch(
                    "mcp.client.session", "ClientSession", method, self._make_identity_note
                )
            # Below call_tool. ``send_request`` is defined on ``BaseSession`` in the 1.x
            # SDK and on ``ClientSession`` in 2.x, which has no ``mcp.shared.session``;
            # ``request`` came with a later 2.x and does not go through ``send_request``.
            session = importlib.import_module("mcp.client.session").ClientSession
            owner = next((c for c in session.__mro__ if "send_request" in vars(c)), session)
            self._patcher.patch(
                owner.__module__, owner.__name__, "send_request", self._make_send_request
            )
            self._patcher.patch(
                "mcp.client.session", "ClientSession", "request", self._make_request
            )
        from novafabric.adapters import (
            _adk_tool_seam,
            _langchain_tool_seam,
            _oai_tool_seam,
            _pydantic_ai_tool_seam,
        )
        from novafabric.capture import record

        self._previous_handler = record._set_tool_handler(self._python)
        self._previous_adk_handler = _adk_tool_seam._set_handler(self._adk)
        self._previous_oai_handler = _oai_tool_seam._set_handler(self._oai)
        self._previous_langchain_handler = _langchain_tool_seam._set_handler(self._langchain)
        self._previous_pydantic_ai_handler = _pydantic_ai_tool_seam._set_handler(
            self._pydantic_ai
        )
        # LangChain and Agents SDK tools the workload did not pass through
        # wrap_tools reach the same servers, gated as `unknown` (ADR-0306 r3
        # amendment): served when recorded, never run live uncounted.
        _langchain_tool_seam.install_observer()
        _oai_tool_seam.install_observer()
        self._handler_registered = True
        self.installed_surfaces.append(TOOL_SURFACE_PYTHON)
        self.installed_surfaces.append(TOOL_SURFACE_ADK)
        self.installed_surfaces.append(TOOL_SURFACE_OPENAI_AGENTS)
        self.installed_surfaces.append(TOOL_SURFACE_LANGCHAIN)
        self.installed_surfaces.append(TOOL_SURFACE_PYDANTIC_AI)

    def uninstall(self) -> None:
        self._patcher.restore()
        if self._handler_registered:
            from novafabric.adapters import (
                _adk_tool_seam,
                _langchain_tool_seam,
                _oai_tool_seam,
                _pydantic_ai_tool_seam,
            )
            from novafabric.capture import record

            if record._get_tool_handler() is self._python:
                record._set_tool_handler(self._previous_handler)
            if _adk_tool_seam._get_handler() is self._adk:
                _adk_tool_seam._set_handler(self._previous_adk_handler)
            if _oai_tool_seam._get_handler() is self._oai:
                _oai_tool_seam._set_handler(self._previous_oai_handler)
            if _langchain_tool_seam._get_handler() is self._langchain:
                _langchain_tool_seam._set_handler(self._previous_langchain_handler)
            if _pydantic_ai_tool_seam._get_handler() is self._pydantic_ai:
                _pydantic_ai_tool_seam._set_handler(self._previous_pydantic_ai_handler)
            _langchain_tool_seam.uninstall_observer()
            _oai_tool_seam.uninstall_observer()
            self._previous_handler = None
            self._previous_adk_handler = None
            self._previous_oai_handler = None
            self._previous_langchain_handler = None
            self._previous_pydantic_ai_handler = None
            self._handler_registered = False
        self.installed_surfaces = []

    def _make_identity_note(self, original: Any) -> Any:
        @functools.wraps(original)
        async def noted(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            result = await original(inner_self, *args, **kwargs)
            try:
                _note_identity(inner_self, result.model_dump(mode="json", by_alias=True))
            except Exception:  # noqa: BLE001 -- the workload gets its answer regardless
                pass  # the server stays unnamed, and the result says it was not checked
            return result

        return noted

    @staticmethod
    def _server_of(session: Any) -> str | None:
        """The name of the server *session* talks to, read as capture reads it."""
        try:
            return comparable_server(MCPHook._server_attr(session, "server_name", ""))
        except Exception:  # noqa: BLE001 -- unnamed: reported as not checked
            return None

    @staticmethod
    def _version_of(session: Any) -> str | None:
        """The version the server of *session* reports, read as capture reads it."""
        try:
            return MCPHook._server_attr(session, "server_version", "") or None
        except Exception:  # noqa: BLE001 -- unknown: nothing to compare
            return None

    def _make_enter(self, original: Any) -> Any:
        @functools.wraps(original)
        async def entered(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            result = await original(inner_self, *args, **kwargs)
            self._open_sessions.add(inner_self)
            return result

        return entered

    def _make_exit(self, original: Any) -> Any:
        @functools.wraps(original)
        async def left(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            self._open_sessions.discard(inner_self)
            return await original(inner_self, *args, **kwargs)

        return left

    def _has_twin(self, session: Any, server: str | None) -> bool:
        """Is another open session connected to a server of the same name, or of none?"""
        return any(
            other is not session and self._server_of(other) == server
            for other in list(self._open_sessions)
        )

    def _make_call_tool(self, original: Any) -> Any:
        dispatcher = self

        @functools.wraps(original)
        async def mocked_call_tool(
            inner_self: Any, name: str, arguments: dict[str, Any] | None = None,
            *args: Any, **kwargs: Any,
        ) -> Any:
            return await dispatcher._call(original, inner_self, name, arguments, args, kwargs)

        return mocked_call_tool

    def _make_send_request(self, original: Any) -> Any:
        dispatcher = self

        @functools.wraps(original)
        async def mocked_send_request(
            inner_self: Any, request: Any, *args: Any, **kwargs: Any
        ) -> Any:
            message = getattr(request, "root", request)
            if getattr(message, "method", None) == "tools/call" and not _CALL_TOOL_LIVE.get():
                params = getattr(message, "params", None)
                dispatcher._unserved_request(
                    str(getattr(params, "name", "?")), getattr(params, "arguments", None)
                )
            return await original(inner_self, request, *args, **kwargs)

        return mocked_send_request

    def _make_request(self, original: Any) -> Any:
        dispatcher = self

        @functools.wraps(original)
        async def mocked_request(
            inner_self: Any, method: Any, params: Any, *args: Any, **kwargs: Any
        ) -> Any:
            if getattr(method, "name", None) == "tools/call" and not _CALL_TOOL_LIVE.get():
                # The caller chooses the params model, so read it by attribute or key.
                get = params.get if isinstance(params, dict) else functools.partial(
                    getattr, params
                )
                dispatcher._unserved_request(str(get("name", "?")), get("arguments", None))
            return await original(inner_self, method, params, *args, **kwargs)

        return mocked_request

    def _unserved_request(self, name: str, arguments: Any) -> None:
        """A ``tools/call`` sent below ``call_tool``: nothing was recorded for it, so
        it is never served and no record is consumed. Returns when it may run live
        (an ``allow`` override or ``--permissive``, with the ladder flag); raises
        otherwise."""
        override = self._overrides.get(name)
        gating = gating_mutation_class(TOOL_SURFACE_MCP, "unknown")
        permitted = gating in self._permitted
        fields: dict[str, Any] = {
            "tool_name": name, "surface": TOOL_SURFACE_MCP, "mutation_class": gating,
        }
        if override is True and permitted:
            self._events.emit("tool_live", override="allow", **fields)
            return
        live = decide_intercepted(
            override=override, servable_match=False, permitted=permitted,
            permissive=self._policy == "warn",
        ) == "live"
        label = _override_label(override)
        reason = (
            "it was sent with send_request or request, below ClientSession.call_tool, and "
            "mocked replay records and serves call_tool only"
        )
        error = ReplayToolUnmatchedError(
            f"{TOOL_SURFACE_MCP}({name!r}) has no recorded result: {reason}; "
            + _divergence_outcome(
                live=live, policy=self._policy, override=override, gating=gating,
                permitted=permitted, subject="the live tool",
            ),
            tool_name=name,
            arguments_hash=_tool_codec.redacted_arguments_digest(arguments),
            reason=reason,
            surface=TOOL_SURFACE_MCP,
            mutation_class=gating,
            **({"override": label} if label is not None else {}),
        )
        _report_divergence(self._events, self._policy, error)  # raises under ``fail``
        if live:
            self._events.emit("tool_live", **fields, **{AFTER_DIVERGENCE: True})
            return
        self._events.emit(
            "tool_refused", **fields, **{AFTER_DIVERGENCE: True},
            **({"override": label} if label is not None else {}),
        )
        raise error

    @staticmethod
    async def _run_live(original: Any, *args: Any, **kwargs: Any) -> Any:
        token = _CALL_TOOL_LIVE.set(True)
        try:
            return await original(*args, **kwargs)
        finally:
            _CALL_TOOL_LIVE.reset(token)

    async def _call(
        self, original: Any, inner_self: Any, name: str, arguments: Any,
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any:
        override = self._overrides.get(name)
        # ADR-0306 Q3: an MCP call carries no trustworthy class -- always `unknown`.
        gating = gating_mutation_class(TOOL_SURFACE_MCP, "unknown")
        permitted = gating in self._permitted
        server = self._server_of(inner_self)
        if override is True and permitted:
            # ADR-0306 D8: `allow: true` plus the operator's ladder flag --
            # re-execute; a matching record is consumed, never served.
            consumed = self._matcher.match(
                None, name, arguments, server=server
            ).record is not None
            self._events.emit(
                "tool_live", tool_name=name, surface=TOOL_SURFACE_MCP,
                mutation_class=gating, override="allow", consumed=consumed,
            )
            return await self._run_live(original, inner_self, name, arguments, *args, **kwargs)
        match = self._matcher.match(
            None, name, arguments, server=server, session=session_ordinal(inner_self),
            twin=self._has_twin(inner_self, server), version=self._version_of(inner_self),
        )
        unservable = (
            _tool_codec.unservable_tool_record_reason(match.record)
            if match.record is not None else None
        )
        if unservable is not None:
            # No recorded answer to serve, and running the tool is not the answer
            # either: refused under every divergence policy.
            refusal = ReplayToolRecordNotServableError(
                f"{TOOL_SURFACE_MCP}({name!r}) matched a recorded call that cannot be "
                f"served: {unservable}; the call was refused",
                tool_name=name,
                arguments_hash=_tool_codec.redacted_arguments_digest(arguments),
                reason=unservable,
                surface=TOOL_SURFACE_MCP,
                mutation_class=gating,
                consumed=True,
            )
            _report_divergence(self._events, self._policy, refusal)  # raises under ``fail``
            self._events.emit(
                "tool_refused", tool_name=name, surface=TOOL_SURFACE_MCP, mutation_class=gating,
                **{AFTER_DIVERGENCE: True},
            )
            raise refusal
        if match.record is not None:
            self._events.emit(
                "tool_mocked",
                tool_name=name,
                record_id=match.record.get("tool_call_id"),
                how=match.how,
                **({"server_unchecked": True} if match.server_unchecked else {}),
                **({"answer_uncertain": True} if match.answer_uncertain else {}),
            )
            return _mcp_result_from_record(match.record)
        live = decide_intercepted(
            override=override, servable_match=False, permitted=permitted,
            permissive=self._policy == "warn",
        ) == "live"
        label = _override_label(override)
        error = ReplayToolUnmatchedError(
            f"{TOOL_SURFACE_MCP}({name!r}) has no unconsumed recorded result: "
            f"{match.reason}; "
            + _divergence_outcome(
                live=live, policy=self._policy, override=override, gating=gating,
                permitted=permitted, subject="the live tool",
            ),
            tool_name=name,
            # D12.3: the redact-then-hash digest, never one of a raw secret.
            arguments_hash=_tool_codec.redacted_arguments_digest(arguments),
            reason=match.reason,
            surface=TOOL_SURFACE_MCP,
            mutation_class=gating,
            **({"override": label} if label is not None else {}),
        )
        _report_divergence(self._events, self._policy, error)  # raises under ``fail``
        if live:
            self._events.emit(
                "tool_live", tool_name=name, surface=TOOL_SURFACE_MCP, mutation_class=gating,
                **{AFTER_DIVERGENCE: True},
            )
            return await self._run_live(original, inner_self, name, arguments, *args, **kwargs)
        self._events.emit(
            "tool_refused", tool_name=name, surface=TOOL_SURFACE_MCP, mutation_class=gating,
            **{AFTER_DIVERGENCE: True},
            **({"override": label} if label is not None else {}),
        )
        raise error


# ── live network observation ─────────────────────────────────────────────────


#: Most ``network_live`` events one replayed process writes; beyond it a single
#: ``network_live_capped`` event says the count is a lower bound.
NETWORK_EVENT_CAP = 10_000


class NetworkObserver:
    """Report -- never block -- outbound connections the replayed process opens.

    Patches ``socket.socket.connect`` / ``connect_ex`` (the methods
    ``socket.create_connection``, ``httpx``/``requests`` and ``asyncio`` call)
    and logs one ``network_live`` event per IPv4/IPv6 connection attempt with its
    host and port -- never a payload -- before the call, then one
    ``network_connect_outcome`` with how it ended (``_child_observer.ConnectCounter``,
    ``observe_connect``). A mocked
    replay can therefore say whether anything outside the intercepted surfaces
    reached the network (ADR-0304); a strict one fails when it reached past loopback
    (``unserved_network``, ``_unserved_network``).
    Connections made by C extensions that bypass the Python ``socket`` methods,
    and by non-Python child processes, are not seen: the result says so
    (``network_observation_scope: python-process``) and counts the children
    (``_process_observer.ProcessObserver``, ADR-0319); Python children report
    their own connections (``_child_observer``), and those that do
    not are counted as ``child_processes_unobserved``.
    """

    def __init__(self, events: ReplayEventLog, *, cap: int = NETWORK_EVENT_CAP) -> None:
        self._counter = ConnectCounter(events, cap=cap)
        self._patcher = _Patcher()
        self._paths = SocketPathObserver(self._counter)

    def install(self) -> bool:
        installed = self._patcher.patch("socket", "socket", "connect", self._wrap)
        installed = self._patcher.patch("socket", "socket", "connect_ex", self._wrap) and installed
        if installed:
            # UDP sent without connect, a direct _socket.socket, an AF_UNIX connect.
            self._paths.install()
        return installed

    def uninstall(self) -> None:
        self._patcher.restore()
        self._paths.uninstall()

    def _wrap(self, original: Any) -> Any:
        # Each logged attempt also gets a `network_connect_outcome` event.
        return observe_connect(original, self._counter)

    def seen(self, sock: Any, address: Any) -> bool:
        return self._counter.seen(sock, address)


# ── subprocess entry point ───────────────────────────────────────────────────

#: Written by the engine beside the model queue: the URL of every recorded network event.
CONTACTED_URLS_FILE = "contacted_urls.json"


def _contacted_urls(model_path: Path) -> list[str]:
    path = model_path.with_name(CONTACTED_URLS_FILE)
    return list(json.loads(path.read_text())) if path.exists() else []


def install_from_env() -> None:
    """Install the dispatchers described by the engine's environment variables.

    Called from the generated ``sitecustomize.py``. A failure to install under
    the ``fail`` policy stops the process (exit
    ``REPLAY_DISPATCHER_UNAVAILABLE_EXIT``) before the workload runs.
    """
    model_path = os.environ.get("NOVAFABRIC_REPLAY_QUEUE_PATH", "")
    if not model_path:
        return
    events = ReplayEventLog(os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH") or None)
    policy = "warn" if os.environ.get("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY") == "warn" else "fail"
    # ADR-0306 D8: an `allow: false` override holds even under --permissive,
    # which it cannot do without the tool dispatcher -- so a failed install
    # stops the process whenever one is in force.
    install_required = (
        policy != "warn"
        or os.environ.get(INSTALL_REQUIRED_ENV) == "1"
        or os.environ.get(LIVE_MODEL_CALLS_ENV) == LIVE_MODEL_CALLS_REFUSE
    )
    try:
        # A remote agent has no recorded answer and a call would run it again, so its
        # clients refuse, under every divergence policy. First: under ``warn`` the
        # workload still runs when an install below fails.
        block_remote_agent_clients()
        model_calls = json.loads(Path(model_path).read_text())
        tool_path = os.environ.get("NOVAFABRIC_REPLAY_TOOL_QUEUE_PATH", "")
        recorded_tools = json.loads(Path(tool_path).read_text()) if tool_path else []
        recorded_names = frozenset(
            str(r["tool_name"])
            for r in recorded_tools
            if isinstance(r, dict) and r.get("tool_name")
        )
        refuse = os.environ.get(REFUSE_UNDECLARED_ENV) == "1"
        model_dispatcher = MockModelDispatcher(
            model_calls, divergence_policy=policy, events=events,
            refuse_undeclared_tools=recorded_names if refuse else None,
            recorded_tool_names=recorded_names,
            contacted_urls=_contacted_urls(Path(model_path)),
        )
        model_dispatcher.install()
        surfaces = list(model_dispatcher.installed_surfaces)
        if tool_path:
            tool_dispatcher = MockToolDispatcher(
                json.loads(Path(tool_path).read_text()),
                divergence_policy=policy,
                events=events,
                permitted_mutation_classes=_ladder_from_env(),
                overrides=_overrides_from_env(),
                model_dispatcher=model_dispatcher,
            )
            tool_dispatcher.install()
            surfaces.extend(tool_dispatcher.installed_surfaces)
        # What is neither served nor refused is named when the re-run reaches it.
        observe_live_reach(events)
        if NetworkObserver(events).install():
            events.emit("network_observer_installed")
        # Native transports connect in native code, which the observer above cannot see:
        # say when this process may have used one (the verdict is then never faithful).
        NativeTransportObserver(events).install()
        NativeLibraryObserver(events).install()
        # ADR-0319: the network observer sees this process only; say which
        # child processes it started, whose activity it cannot see.
        if ProcessObserver(events).install():
            events.emit("process_observer_installed")
        # ADR-0321 amendment: which files this process writes, so the fidelity
        # verdict compares the recorded files the replay wrote again.
        events_path = os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH")
        install_replay_write_observer(
            events.emit,
            skip_roots=[Path(events_path).parent] if events_path else [],
        )
        # ADR-0319: say this process is observed, and make the
        # Python children it starts report in -- even those whose environment
        # drops the replay's variables (an MCP stdio client does).
        start_tree_observation(events, observer="dispatcher")
        events.emit("installed", policy=policy, surfaces=surfaces)
    except Exception as exc:  # noqa: BLE001 -- reported, then fail-closed below
        events.emit("install_failed", error=f"{type(exc).__name__}: {exc}")
        print(f"[novafabric] mock dispatcher install failed: {exc}", file=sys.stderr)
        if install_required:
            os._exit(REPLAY_DISPATCHER_UNAVAILABLE_EXIT)
