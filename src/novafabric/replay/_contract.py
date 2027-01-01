"""The mocked-replay contract (ADR-0300).

One place that decides, for both the engine (counting) and the in-process
dispatchers (serving):

* which recorded model calls a dispatcher can serve, and on which surface;
* which recorded tool calls sit on an intercepted surface;
* how a replayed tool call is matched to a recorded one -- one-to-one, never
  reusing a record;
* how the dispatchers' event log is summarised into the counters a replay
  result reports.

Pure functions and small dataclasses only; no import-time IO.
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from novafabric._lines import split_lines
from novafabric._oneline import visible
from novafabric.capture import _tool_codec
from novafabric.capture._tool_codec import normalized_arg_hash as normalized_arg_hash
from novafabric.capture._tool_codec import redact_for_digest
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_STREAM_SURFACE,
    BEDROCK_CONVERSE_SURFACE,
    BEDROCK_SYSTEM,
)
from novafabric.capture.hooks._mcp import MCP_SESSION_EXT
from novafabric.capture.hooks._ollama import (
    OLLAMA_CHAT_SURFACE,
    OLLAMA_GENERATE_SURFACE,
)
from novafabric.capture.hooks._sdk_streams import (
    ANTHROPIC_MESSAGES_SURFACE,
    ANTHROPIC_RAW_SURFACE,
    API_SURFACE_EXT,
    OPENAI_CHAT_RAW_SURFACE,
    OPENAI_CHAT_SURFACE,
    OPENAI_RESPONSES_RAW_SURFACE,
    OPENAI_RESPONSES_SURFACE,
)
from novafabric.capture.hooks._wire_body import (
    GENERIC_WIRE_SURFACE,
    STREAM_FAILED_EXT,
    UNSERVED_SDK_SURFACES,
    UNSERVED_SURFACE_EXT,
    has_wire_response,
)
from novafabric.capture.record_roles import (
    ROLE_LOGICAL,
    classify_model_calls,
    is_api_proxy_record,
    is_transport_record,
)
from novafabric.mcp.exchanges import is_exchange_leg
from novafabric.replay._child_observer import (
    NAME_LOOKUP_EVENT,
    NATIVE_LIBRARIES_UNEXAMINED_EVENT,
    NATIVE_LIBRARY_EVENT,
    NATIVE_TRANSPORT_EVENT,
    NATIVE_TRANSPORTS,
    UNOBSERVED_PATH_EVENT,
    UNOBSERVED_PATHS,
)
from novafabric.replay._child_observer import EventLog as _ChildEventLog
from novafabric.replay._errors import ReplayUndeclaredToolError
from novafabric.replay._event_log_integrity import (
    SEQ_KEY,
    WRITER_KEY,
    incomplete_divergence,
    read_ledgers,
    read_replay_file,
    unreadable_log_entry,
)
from novafabric.replay._hub_lookup import MAX_LISTED_SIDE_REQUESTS
from novafabric.replay._launched_program import LaunchedProgram
from novafabric.replay._live_reach import LIVE_REACH_EVENT
from novafabric.replay._model_errors import is_recorded_model_error
from novafabric.replay._recorded_pack import cannot_be_repeated, pack_of
from novafabric.replay._undeclared_tools import (
    ANSWERED_EVENT,
    ASKED_EVENT,
    DECIDING_OUTCOMES,
    MAX_LISTED_UNDECLARED,
    UndeclaredTools,
)
from novafabric.replay._unserved_network import (
    MAX_LISTED_UNSERVED_DESTINATIONS,
    UNSERVED_NETWORK_AFTER_CAP_EVENT,
    is_loopback_host,
    policy_for,
    unserved_network_divergence,
)

#: Model API surfaces mocked replay serves from the capsule, keyed by replay
#: queue (``model_queue_key``). Each is served sync and async, with and without
#: ``stream=True`` (ADR-0304). Everything else is refused (strict) or runs live
#: (permissive) -- see ``UNSUPPORTED_MODEL_SURFACES`` in ``_dispatcher``.
MODEL_SURFACES: dict[str, str] = {
    "openai": "openai.chat.completions.create",
    "openai.responses": "openai.responses.create",
    "anthropic": "anthropic.messages.create",
    # ADR-0320 (experimental): served at the httpx transport, not an SDK method.
    OLLAMA_CHAT_SURFACE: "ollama /api/chat",
    OLLAMA_GENERATE_SURFACE: "ollama /api/generate",
    # Experimental: served at urllib3 (botocore's transport), not an SDK method.
    BEDROCK_CONVERSE_SURFACE: "aws.bedrock converse",
    BEDROCK_CONVERSE_STREAM_SURFACE: "aws.bedrock converse-stream",
    # ADR-0324 (experimental): any registry model host no dedicated server claims,
    # served at the httpx transport, urllib3 and aiohttp from the recorded response.
    GENERIC_WIRE_SURFACE: "generic wire (registry model hosts)",
}

#: The provider (``gen_ai.system``) behind each replay queue.
QUEUE_PROVIDER: dict[str, str] = {
    "openai": "openai",
    "openai.responses": "openai",
    "anthropic": "anthropic",
    OLLAMA_CHAT_SURFACE: "ollama",
    OLLAMA_GENERATE_SURFACE: "ollama",
    BEDROCK_CONVERSE_SURFACE: BEDROCK_SYSTEM,
    BEDROCK_CONVERSE_STREAM_SURFACE: BEDROCK_SYSTEM,
    GENERIC_WIRE_SURFACE: GENERIC_WIRE_SURFACE,
}

#: How each served model surface may be called during a mocked replay.
MODEL_CALL_MODES = "sync and async; stream=True and non-streaming"
#: The same for the surfaces served at the httpx transport (ADR-0320).
HTTP_MODEL_CALL_MODES = "httpx/httpx2 transport, sync and async; NDJSON-streamed and JSON"
_HTTP_QUEUES = frozenset({OLLAMA_CHAT_SURFACE, OLLAMA_GENERATE_SURFACE})
#: The same for the AWS Bedrock surfaces served at urllib3 (boto3 is sync only).
URLLIB3_MODEL_CALL_MODES = "urllib3 transport (boto3/botocore), sync; JSON and AWS event stream"
_URLLIB3_QUEUES = frozenset({BEDROCK_CONVERSE_SURFACE, BEDROCK_CONVERSE_STREAM_SURFACE})
#: The same for generic-wire calls (ADR-0324).
WIRE_MODEL_CALL_MODES = (
    "httpx/httpx2 transport (sync and async) and urllib3 (incl. requests); recorded bytes, "
    "buffered and streamed"
)
_WIRE_QUEUES = frozenset({GENERIC_WIRE_SURFACE})

#: The tool surfaces mocked replay intercepts (ADR-0300, ADR-0306).
TOOL_SURFACE_MCP = "mcp.ClientSession.call_tool"
TOOL_SURFACE_PYTHON = "novafabric.capture.record.tool"
#: Google ADK tools, through the NovaFabric ADK tool plugin's documented
#: ``before_tool_callback`` short-circuit (ADR-0306 slice 3, experimental).
TOOL_SURFACE_ADK = "google.adk.tools.BaseTool"
#: OpenAI Agents SDK function tools, through ``wrap_tools``' replacement of the
#: tool's ``on_invoke_tool`` (ADR-0306 slice 3, experimental; an undocumented seam).
TOOL_SURFACE_OPENAI_AGENTS = "agents.FunctionTool"
#: LangChain / LangGraph tools, through ``langchain_tools.wrap_tools``' generated
#: subclass of each tool (ADR-0306 slice 3, experimental; not a LangChain API).
TOOL_SURFACE_LANGCHAIN = "langchain_core.tools.BaseTool"
#: Pydantic AI function tools, through the ``WrapperToolset`` that
#: ``pydantic_ai.make_tool_capability`` puts around each leaf toolset (ADR-0306
#: slice 3, experimental).
TOOL_SURFACE_PYDANTIC_AI = "pydantic_ai.toolsets.FunctionToolset"
TOOL_SURFACES: tuple[str, ...] = (
    TOOL_SURFACE_MCP, TOOL_SURFACE_PYTHON, TOOL_SURFACE_ADK, TOOL_SURFACE_OPENAI_AGENTS,
    TOOL_SURFACE_LANGCHAIN, TOOL_SURFACE_PYDANTIC_AI,
)
#: Surfaces recorded with the ``record.tool`` codec (JSON results, digests).
CODEC_TOOL_SURFACES: tuple[str, ...] = (
    TOOL_SURFACE_PYTHON, TOOL_SURFACE_ADK, TOOL_SURFACE_OPENAI_AGENTS, TOOL_SURFACE_LANGCHAIN,
    TOOL_SURFACE_PYDANTIC_AI,
)

#: ``transport: "python"`` surface marker -> intercepted surface. Both use the
#: ``record.tool`` codec (JSON results, redact-then-hash argument digests).
_PYTHON_TRANSPORT_SURFACES: dict[str, str] = {
    _tool_codec.TOOL_SURFACE_PYTHON_FUNCTION: TOOL_SURFACE_PYTHON,
    _tool_codec.TOOL_SURFACE_ADK_TOOL: TOOL_SURFACE_ADK,
    _tool_codec.TOOL_SURFACE_OPENAI_AGENTS_TOOL: TOOL_SURFACE_OPENAI_AGENTS,
    _tool_codec.TOOL_SURFACE_LANGCHAIN_TOOL: TOOL_SURFACE_LANGCHAIN,
    _tool_codec.TOOL_SURFACE_PYDANTIC_AI_TOOL: TOOL_SURFACE_PYDANTIC_AI,
}

DivergencePolicy = Literal["fail", "warn"]

#: Most divergences listed individually in a result; the rest are counted.
MAX_LISTED_DIVERGENCES = 50

#: Most distinct (surface, tool name) pairs listed in ``tool_calls_live_by_tool``.
MAX_LISTED_LIVE_TOOLS = 50

#: Most distinct ``host:port`` network destinations listed in a result.
MAX_LISTED_NETWORK_DESTINATIONS = 20

#: What ``NetworkObserver`` sees (ADR-0319): sockets of the replayed Python
#: process -- and of Python children that load the replay dispatcher or the
#: child observer -- never those of a non-Python child process.
NETWORK_OBSERVATION_SCOPE = "python-process"
#: ``network_call_surface``: the calls the network count covers in those processes
#: (``socket.socket`` ``connect``/``connect_ex`` to an IPv4/IPv6 address). Stated
#: scope, not a detector: nothing else is seen.
NETWORK_CALL_SURFACE = "python-inet-connect"

#: ``network_connect_outcomes``: an attempt whose outcome was never logged.
CONNECT_OUTCOME_UNKNOWN = "unknown"

#: ``network_observation_coverage`` (ADR-0319): whether every process
#: of the replayed tree was observed. ``partial`` makes ``network_connections_live``
#: a lower bound; ``none`` means no network observer was installed at all.
COVERAGE_COMPLETE = "complete"
COVERAGE_PARTIAL = "partial"
COVERAGE_NONE = "none"

#: Most distinct child-process program names listed in a result.
MAX_LISTED_CHILD_PROCESSES = 10


# ── model calls ──────────────────────────────────────────────────────────────


#: API_SURFACE_EXT value of a raw-response call -> the queue of the parsed call.
_RAW_SURFACES = {
    ANTHROPIC_RAW_SURFACE: "anthropic",
    OPENAI_CHAT_RAW_SURFACE: "openai",
    OPENAI_RESPONSES_RAW_SURFACE: "openai.responses",
}


def refused_surface(record: Any) -> str | None:
    """The SDK method this call was made through, when the dispatcher refuses it
    (so no queue serves the record, whatever it holds), else ``None``.

    The name comes from a fixed list: a capsule cannot put its own text here.
    """
    ext = record.get("extensions") if isinstance(record, dict) else None
    if not isinstance(ext, dict):
        return None
    raw = ext.get(API_SURFACE_EXT)
    if isinstance(raw, str) and raw in _RAW_SURFACES:
        return (f"{MODEL_SURFACES[_RAW_SURFACES[raw]]} via with_raw_response / "
                "with_streaming_response")
    marked = ext.get(UNSERVED_SURFACE_EXT)
    if not isinstance(marked, str) or not marked:
        return None
    return marked if marked in UNSERVED_SDK_SURFACES else "an SDK method"


def model_queue_key(record: dict[str, Any]) -> str | None:
    """The replay queue a recorded model call belongs to, or ``None``.

    Chat Completions and Messages records carry no surface marker (every
    pre-ADR-0304 capsule); Responses API records carry
    ``extensions["io.novafabric.api_surface"] = "openai.responses"``. A record
    marked with any other surface is not servable.
    """
    if refused_surface(record) is not None:
        return None
    surface = _surface_marker(record)
    if surface == GENERIC_WIRE_SURFACE:  # ADR-0324: any gen_ai.system
        return GENERIC_WIRE_SURFACE
    system = record.get("gen_ai.system")
    # ``nova api-proxy`` answers a client replay does not intercept. Only its
    # Ollama upstream call can be served (at the proxy's own transport, ADR-0320);
    # an SDK queue would hold a record that nothing asks for.
    if is_api_proxy_record(record) and system != "ollama":
        return None
    if system not in ("openai", "anthropic", "ollama", BEDROCK_SYSTEM):
        return None
    if surface is None:
        # An unmarked Ollama or Bedrock record is a wire record captured before its
        # response was recorded (or a non-model endpoint such as /api/tags).
        return None if system in ("ollama", BEDROCK_SYSTEM) else str(system)
    return _MARKER_QUEUE.get((str(system), surface))


#: (gen_ai.system, API_SURFACE_EXT value) -> replay queue.
_MARKER_QUEUE: dict[tuple[str, str], str] = {
    ("openai", OPENAI_CHAT_SURFACE): "openai",
    ("openai", OPENAI_RESPONSES_SURFACE): "openai.responses",
    ("anthropic", ANTHROPIC_MESSAGES_SURFACE): "anthropic",
    ("ollama", OLLAMA_CHAT_SURFACE): OLLAMA_CHAT_SURFACE,
    ("ollama", OLLAMA_GENERATE_SURFACE): OLLAMA_GENERATE_SURFACE,
    (BEDROCK_SYSTEM, BEDROCK_CONVERSE_SURFACE): BEDROCK_CONVERSE_SURFACE,
    (BEDROCK_SYSTEM, BEDROCK_CONVERSE_STREAM_SURFACE): BEDROCK_CONVERSE_STREAM_SURFACE,
}


def _surface_marker(record: dict[str, Any]) -> str | None:
    ext = record.get("extensions")
    surface = ext.get(API_SURFACE_EXT) if isinstance(ext, dict) else None
    return surface if isinstance(surface, str) else None


def records_async_and_streamed_calls(model_calls: list[dict[str, Any]]) -> bool:
    """Whether the capsule was captured by hooks that record async and streamed
    calls (ADR-0304).

    Those hooks mark every record with its API surface. A capsule with servable
    records and no marker was captured before: its async and streamed calls
    were never recorded, so serving one from the queue would hand it a record
    that belonged to another call. Mocked replay refuses them for such a capsule,
    exactly as before ADR-0304. A capsule with no servable record is not legacy:
    any call simply finds its queue empty.
    """
    # Only the SDK surfaces ever had unrecorded async/streamed calls; an Ollama
    # (ADR-0320) or Bedrock record is always marked and says nothing about them.
    servable = [
        r for r in served_model_records(model_calls)
        if model_queue_key(r) not in _HTTP_QUEUES | _URLLIB3_QUEUES | _WIRE_QUEUES
    ]
    return not servable or any(_surface_marker(r) is not None for r in servable)


def is_replayable_model_call(record: dict[str, Any]) -> bool:
    """A record a dispatcher can serve: an intercepted surface, a successful
    call, and at least one recorded choice.

    This excludes, by construction, the wire-level duplicate that the
    ``httpx`` hook writes beside every SDK-level record (it carries
    ``gen_ai.response.choices: []``, and since ADR-0305 is marked
    ``extensions["io.novafabric.record_role"]: "transport"``), error records,
    and calls whose response was never recorded (e.g. captured before ADR-0304
    on an async or streamed path). A future serving rule that relaxes the
    status or choices test must keep the transport test: a transport record is
    an HTTP attempt, never a call to serve.
    """
    if is_transport_record(record):
        return False
    queue = model_queue_key(record)
    if queue is None:
        return False
    if queue == GENERIC_WIRE_SURFACE:
        # ADR-0324: the recorded bytes are served as recorded, an HTTP error included.
        return has_wire_response(record)
    if record.get("status", "success") != "success":
        return False
    choices = record.get("gen_ai.response.choices")
    return isinstance(choices, list) and len(choices) > 0


def is_replayable_model_error(record: dict[str, Any]) -> bool:
    """A recorded model call that FAILED and holds a queue position (issue #16).

    An intercepted surface, not a transport record, a non-success status and an
    ``error`` block -- the SDK hook's record of a call that raised. Mocked replay
    raises the recorded exception at that position (``_model_errors``), or fails
    closed when it cannot rebuild it. A wire record carries an ``error`` block only
    for a response body that broke part-way, is marked so, and is not a position;
    an HTTP attempt the SDK retried is never one either; whole-
    capsule classification (:func:`served_model_records`) additionally drops
    records ADR-0305's legacy fallback identifies as transport.
    """
    if is_transport_record(record):
        return False
    if model_queue_key(record) in (None, GENERIC_WIRE_SURFACE):
        return False
    if (record.get("extensions") or {}).get(STREAM_FAILED_EXT) is True:
        return False
    return is_recorded_model_error(record)


def served_model_records(model_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records that hold a replay queue position, in recorded order.

    Successful records with a response (:func:`is_replayable_model_call`) and
    failed SDK calls (:func:`is_replayable_model_error`), restricted to records
    that are *logical* model calls under ADR-0305 -- by marker, or by the legacy
    fallback for a capsule captured before the markers. A transport record (an
    HTTP attempt, retries included) is never served, not even an orphaned one
    that a count promotes.
    """
    roles = classify_model_calls(model_calls)
    return [
        record
        for record, role in zip(model_calls, roles)
        if isinstance(record, dict)
        and role.role == ROLE_LOGICAL
        and (is_replayable_model_call(record) or is_replayable_model_error(record))
    ]


def model_queues(model_calls: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per-surface queues of served records (responses and errors), in recorded order."""
    queues: dict[str, list[dict[str, Any]]] = {q: [] for q in MODEL_SURFACES}
    for record in served_model_records(model_calls):
        queues[str(model_queue_key(record))].append(record)
    return queues


def recorded_provider_order(model_calls: list[dict[str, Any]]) -> list[str]:
    """The queue of each served record, in recorded order."""
    return [str(model_queue_key(r)) for r in served_model_records(model_calls)]


# ── tool calls ───────────────────────────────────────────────────────────────


def _mcp_method(record: dict[str, Any]) -> str:
    mcp = record.get("mcp")
    if isinstance(mcp, dict) and isinstance(mcp.get("method"), str):
        return str(mcp["method"])
    return "tools/call"


def _is_proxy_record(record: dict[str, Any]) -> bool:
    ext = record.get("extensions")
    return isinstance(ext, dict) and ext.get("io.novafabric.capture_method") == "proxy"


def tool_surface(record: dict[str, Any]) -> str | None:
    """The intercepted surface a recorded tool call belongs to, or ``None``.

    * ``TOOL_SURFACE_MCP``: an MCP ``tools/call`` with a name (ADR-0300);
    * ``TOOL_SURFACE_PYTHON``: a ``record.tool`` boundary -- ``transport:
      "python"`` **and** the ``io.novafabric.tool_surface: "python.function"``
      marker (ADR-0306). Absent on every older record, which keeps its meaning.
    * ``TOOL_SURFACE_ADK``: a Google ADK tool call recorded by the ADK tool
      plugin -- ``transport: "python"`` and the ``"google.adk.tool"`` marker
      (ADR-0306 slice 3).
    * ``TOOL_SURFACE_OPENAI_AGENTS``: an OpenAI Agents SDK function-tool call
      recorded through ``wrap_tools`` -- ``transport: "python"`` and the
      ``"openai.agents.tool"`` marker (ADR-0306 slice 3).
    * ``TOOL_SURFACE_LANGCHAIN``: a LangChain ``BaseTool`` call recorded through
      ``langchain_tools.wrap_tools`` -- ``transport: "python"`` and the
      ``"langchain.tool"`` marker (ADR-0306 slice 3).
    * ``TOOL_SURFACE_PYDANTIC_AI``: a Pydantic AI function-tool call recorded
      through ``make_tool_capability`` -- ``transport: "python"`` and the
      ``"pydantic_ai.tool"`` marker (ADR-0306 slice 3).

    A record is matchable only on the surface it was recorded on.
    """
    if not isinstance(record, dict):
        return None
    name = record.get("tool_name")
    if not isinstance(name, str) or not name:
        return None
    transport = record.get("transport")
    if transport == "mcp" and _mcp_method(record) == "tools/call":
        return TOOL_SURFACE_MCP
    if transport == "python":
        ext = record.get("extensions")
        marker = ext.get(_tool_codec.TOOL_SURFACE_EXT) if isinstance(ext, dict) else None
        if isinstance(marker, str):
            return _PYTHON_TRANSPORT_SURFACES.get(marker)
    return None


def is_interceptable_tool_call(record: dict[str, Any]) -> bool:
    """Recorded on an intercepted surface (:func:`tool_surface`)."""
    return tool_surface(record) is not None


def is_unserved_failure(record: dict[str, Any]) -> bool:
    """A failure a framework seam never serves: the call raised. A LangChain tool
    that *returned* an error ``ToolMessage`` has a result like any other."""
    if record.get("status", "success") == "success":
        return False
    ext = record.get("extensions")
    return not (
        isinstance(ext, dict)
        and ext.get(_tool_codec.RETURNED_ERROR_EXT) is True
        and tool_surface(record) == TOOL_SURFACE_LANGCHAIN
    )


def not_servable_reason(record: dict[str, Any]) -> str | None:
    """Why an intercepted record cannot be served, or ``None`` if it can.

    A record whose content a content policy withheld is never servable, on any surface.
    Otherwise MCP records are always servable (ADR-0300), and a python-surface, ADK or
    OpenAI Agents record is servable only when capture marked its codec ``json-v1``
    (ADR-0306 D3).
    """
    unservable = _tool_codec.unservable_tool_record_reason(record)
    if unservable is not None:
        return unservable
    if tool_surface(record) not in CODEC_TOOL_SURFACES:
        return None
    ext = record.get("extensions")
    ext = ext if isinstance(ext, dict) else {}
    if ext.get(_tool_codec.RESULT_CODEC_EXT) == _tool_codec.CODEC_JSON:
        if is_unserved_failure(record) or _tool_codec.decode_result(record)[0]:
            return None
        # Serving it would hand the workload a ``None`` nobody recorded.
        return "the record holds no result value"
    reason = ext.get(_tool_codec.NOT_SERVABLE_REASON_EXT)
    stripped = False
    if is_observed_tool_record(record):
        reason = _without_legacy_not_wrapped(reason)
        stripped = reason is None
    subject = SEAM_NESTED_SUBJECTS.get(str(tool_surface(record)))
    if not stripped and subject is not None:
        # ADR-0306 r3b (LangChain), r3c (ADK, Agents SDK): nesting no longer
        # blocks a framework tool call; the text an earlier capture wrote for it
        # is policy, not data.
        without = _without_legacy_seam_nested(ext, reason, subject)
        stripped, reason = without is None, without
    if stripped:
        # The only obstacle was policy (round 2, or nesting); the value was kept.
        if not is_unserved_failure(record):
            result = record.get("result")
            if not (isinstance(result, dict) and "value" in result):
                return "the record holds no result value"
        return None
    if _only_nested(record, ext, reason):
        return None
    return str(reason) if reason else "the record was not marked servable at capture"


def _without_legacy_not_wrapped(reason: Any) -> str | None:
    """*reason* without round 2's "not passed through wrap_tools" policy text
    (``_tool_codec.LEGACY_NOT_WRAPPED_REASON``); ``None`` when nothing else is left.

    Only applied to observed LangChain records (ADR-0306 r3 amendment)."""
    if not isinstance(reason, str) or not reason:
        return None if reason in (None, "") else str(reason)
    legacy = _tool_codec.LEGACY_NOT_WRAPPED_REASON
    if reason == legacy:
        return None
    if reason.startswith(legacy + "; "):
        return reason[len(legacy) + 2:] or None
    return reason


def _without_part(reason: str, part: str) -> str | None:
    """*reason* (``"; "``-joined reasons) without one occurrence of *part*;
    ``None`` when nothing else is left. Unchanged when *part* is not one of them."""
    if reason == part:
        return None
    sep = "; "
    if reason.startswith(part + sep):
        return reason[len(part) + len(sep):] or None
    if reason.endswith(sep + part):
        return reason[: -len(part) - len(sep)] or None
    middle = sep + part + sep
    if middle in reason:
        return reason.replace(middle, sep, 1)
    return reason


#: Framework seam surface -> the ``SUBJECT`` its capture named in
#: ``_tool_codec.seam_nested_reason`` (``AdkToolHook`` and subclasses).
SEAM_NESTED_SUBJECTS: dict[str, str] = {
    TOOL_SURFACE_ADK: "ADK tool",
    TOOL_SURFACE_OPENAI_AGENTS: "Agents SDK tool",
    TOOL_SURFACE_LANGCHAIN: "LangChain tool",
}


def _without_legacy_seam_nested(ext: dict[str, Any], reason: Any, subject: str) -> Any:
    """*reason* without the nesting text an earlier capture of this seam wrote
    (``_tool_codec.seam_nested_reason(subject, n)``, *n* the record's
    ``nested_records``); ``None`` when nothing else is left. Any other reason
    is kept: only the policy text is removed (the slice-4 ``_only_nested`` rule).
    """
    nested = ext.get(_tool_codec.NESTED_RECORDS_EXT)
    if type(nested) is not int or nested <= 0 or not isinstance(reason, str) or not reason:
        return reason
    return _without_part(reason, _tool_codec.seam_nested_reason(subject, nested))


def _only_nested(record: dict[str, Any], ext: dict[str, Any], reason: Any) -> bool:
    """A slice-1 record whose ONLY obstacle was nesting (ADR-0306 slice 4).

    Slice-1 capture marked a boundary with nested records not servable, with
    exactly ``_tool_codec.legacy_nested_reason(n)`` as its reason and its value
    kept. Nested boundaries are served now (their nested records are consumed as
    covered), so such a record is servable without a re-capture. Any other
    reason in the text -- payloads off, a non-JSON result, the size cap, a
    non-canonical argument -- keeps it unservable.
    """
    nested = ext.get(_tool_codec.NESTED_RECORDS_EXT)
    if type(nested) is not int or nested <= 0:
        return False
    if reason != _tool_codec.legacy_nested_reason(nested):
        return False
    if not is_unserved_failure(record):
        result = record.get("result")
        return isinstance(result, dict) and "value" in result
    return True


def nested_within(record: dict[str, Any]) -> str | None:
    """The ``tool_call_id`` of the ``record.tool`` boundary *record* was written
    inside (``io.novafabric.within_tool_call_id``, ADR-0306 D3), or ``None``."""
    ext = record.get("extensions") if isinstance(record, dict) else None
    within = ext.get(_tool_codec.WITHIN_TOOL_CALL_EXT) if isinstance(ext, dict) else None
    return within if isinstance(within, str) and within else None


def nested_boundary_ids(boundary_id: str, tool_calls: list[dict[str, Any]]) -> set[str]:
    """*boundary_id* and every boundary recorded inside it, transitively.

    A decorated function may call another decorated function: the inner
    boundary's own nested records carry the inner id, so covering the outer
    boundary must cover them too.
    """
    ids = {boundary_id}
    children: dict[str, list[str]] = {}
    for rec in tool_calls:
        within = nested_within(rec)
        tool_call_id = rec.get("tool_call_id") if isinstance(rec, dict) else None
        if within and isinstance(tool_call_id, str) and tool_call_id:
            children.setdefault(within, []).append(tool_call_id)
    frontier = [boundary_id]
    while frontier:
        for child in children.get(frontier.pop(), []):
            if child not in ids:
                ids.add(child)
                frontier.append(child)
    return ids


#: Surfaces whose replay server, when it serves a call, consumes the records its
#: body wrote as *covered* (``MockToolDispatcher._cover_nested`` passed as
#: ``on_served``). A guard test pins this set against the dispatcher wiring.
COVERING_TOOL_SURFACES: frozenset[str] = frozenset({
    TOOL_SURFACE_PYTHON, TOOL_SURFACE_ADK, TOOL_SURFACE_OPENAI_AGENTS, TOOL_SURFACE_LANGCHAIN,
    TOOL_SURFACE_PYDANTIC_AI,
})


def serves_on_match(record: dict[str, Any]) -> bool:
    """A matched replayed call would be served from *record*, covering what its body
    wrote: a covering surface, servable, with a positive ``nested_records`` count
    (the dispatcher covers nothing without one), and -- off the python surface,
    whose server re-raises a recorded failure -- a success."""
    surface = tool_surface(record)
    if surface not in COVERING_TOOL_SURFACES or not_servable_reason(record) is not None:
        return False
    ext = record.get("extensions")
    nested = ext.get(_tool_codec.NESTED_RECORDS_EXT) if isinstance(ext, dict) else None
    if type(nested) is not int or nested <= 0:
        return False
    return surface == TOOL_SURFACE_PYTHON or not is_unserved_failure(record)


@dataclass(frozen=True)
class NestedCoverage:
    """Which recorded calls a strict mocked replay never requests, because an
    ancestor call will be served (ADR-0306 r3c).

    Built by :func:`nested_coverage` and shared by every up-front classifier --
    the engine's refusals (``not_served_tool_calls``, ``_servability``), the
    ``--dry-run`` policy report (``PolicyEvaluator.check_all``) and the capture-
    time summary (``_replayability_summary``) -- so they cannot disagree.
    """

    #: ``tool_call_id`` -> record, for ids held by exactly one tool record.
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: ids of tool records certain to be served when the replayed call is made.
    served: frozenset[str] = frozenset()
    #: :meth:`_outermost_served` answers, for ids in ``by_id`` only.
    _answers: dict[str, tuple[bool, dict[str, Any] | None]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def covering(self, record: Any) -> dict[str, Any] | None:
        """The outermost ancestor of *record* that will be served, or ``None``.

        Fails closed: a record whose ancestry is missing (an id no tool record
        holds), ambiguous (an id two records hold) or cyclic is not covered,
        whatever lies above the break."""
        if not isinstance(record, dict):
            return None
        within = nested_within(record)
        if within is None:
            return None
        return self._outermost_served(within)[1]

    def _outermost_served(self, within: str) -> tuple[bool, dict[str, Any] | None]:
        """``(chain is whole, outermost served record)`` from *within* upwards.

        Each id's answer is remembered, so a deep chain is walked once and not
        once from every record under it."""
        path: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        answer: tuple[bool, dict[str, Any] | None] = (True, None)
        step: str | None = within
        while step is not None:
            known = self._answers.get(step)
            if known is not None:
                answer = known
                break
            parent = self.by_id.get(step)
            if parent is None or step in seen:
                answer = (False, None)
                break
            seen.add(step)
            path.append((step, parent))
            step = nested_within(parent)
        for step, parent in reversed(path):
            whole, found = answer
            if whole and found is None and step in self.served:
                answer = (True, parent)
            self._answers[step] = answer
        return answer

    def is_covered(self, record: Any) -> bool:
        return self.covering(record) is not None


#: No record is covered (a replay that serves nothing, or no tool records).
NO_COVERAGE = NestedCoverage()


def nested_coverage(
    tool_calls: list[dict[str, Any]], served: Any = serves_on_match,
) -> NestedCoverage:
    """The coverage of a capsule's tool records, given *served*: a predicate
    saying a tool record is certain to be served at replay (the engine and the
    summary pass ``PolicyEvaluator.certainly_served``, which also applies the
    flags and ``replay.yaml``). Pure; reads no file."""
    counts: dict[str, int] = {}
    for rec in tool_calls:
        tool_call_id = rec.get("tool_call_id") if isinstance(rec, dict) else None
        if isinstance(tool_call_id, str) and tool_call_id:
            counts[tool_call_id] = counts.get(tool_call_id, 0) + 1
    by_id = {
        str(rec["tool_call_id"]): rec
        for rec in tool_calls
        if isinstance(rec, dict) and counts.get(str(rec.get("tool_call_id")), 0) == 1
    }
    return NestedCoverage(
        by_id=by_id,
        served=frozenset(i for i, rec in by_id.items() if served(rec)),
    )


#: Surfaces with an observer for tools not passed through ``wrap_tools``, and
#: the record extension that marks such a record ``observed``.
OBSERVED_SEAM_EXTS: dict[str, str] = {
    TOOL_SURFACE_LANGCHAIN: _tool_codec.LANGCHAIN_SEAM_EXT,
    TOOL_SURFACE_OPENAI_AGENTS: _tool_codec.OPENAI_AGENTS_SEAM_EXT,
}
#: How each such surface is named in refusals and ``--dry-run`` lines.
OBSERVED_SURFACE_LABELS: dict[str, str] = {
    TOOL_SURFACE_LANGCHAIN: "LangChain",
    TOOL_SURFACE_OPENAI_AGENTS: "OpenAI Agents",
}


def is_observed_tool_record(record: dict[str, Any]) -> bool:
    """A LangChain or OpenAI Agents record of a tool the workload did not pass
    through ``wrap_tools`` (recorded by that seam's observer)."""
    ext_key = OBSERVED_SEAM_EXTS.get(str(tool_surface(record)))
    if ext_key is None:
        return False
    ext = record.get("extensions")
    return isinstance(ext, dict) and ext.get(ext_key) == _tool_codec.LANGCHAIN_SEAM_OBSERVED


def upgrade_legacy_seam_record(record: dict[str, Any]) -> dict[str, Any]:
    """*record* as current capture would write it, when it is a framework seam
    record an earlier capture marked not servable by policy only -- round 2's
    "not passed through wrap_tools" (``_tool_codec.LEGACY_NOT_WRAPPED_REASON``,
    observed LangChain records) and/or the nesting text
    (``_tool_codec.seam_nested_reason``, before ADR-0306 r3b for LangChain and
    r3c for ADK and the Agents SDK) -- and whose value was kept: a copy marked
    ``json-v1``. Any other record is returned unchanged (the same object)."""
    if (
        tool_surface(record) not in SEAM_NESTED_SUBJECTS
        or record.get("status", "success") != "success"
    ):
        return record
    ext = record.get("extensions")
    if not isinstance(ext, dict) or ext.get(_tool_codec.RESULT_CODEC_EXT) == _tool_codec.CODEC_JSON:
        return record
    reason = ext.get(_tool_codec.NOT_SERVABLE_REASON_EXT)
    if not isinstance(reason, str) or not reason or not_servable_reason(record) is not None:
        return record
    upgraded_ext = {k: v for k, v in ext.items() if k != _tool_codec.NOT_SERVABLE_REASON_EXT}
    upgraded_ext[_tool_codec.RESULT_CODEC_EXT] = _tool_codec.CODEC_JSON
    return {**record, "extensions": upgraded_ext}


#: The r3b name, kept for callers of the LangChain-only version.
upgrade_legacy_langchain_record = upgrade_legacy_seam_record


def observed_not_served_reason(record: dict[str, Any]) -> str | None:
    """Why mocked replay cannot serve this *observed* record, else ``None``.

    Also ``None`` for any record that is not observed. A recorded failure is
    never served (the LangChain server's rule)."""
    if not is_observed_tool_record(record):
        return None
    reason = not_servable_reason(record)
    if reason is None and is_unserved_failure(record):
        label = OBSERVED_SURFACE_LABELS.get(str(tool_surface(record)), "tool")
        reason = f"the record is a failure, and {label} tool failures are not served"
    return reason


def is_not_served_tool_record(record: dict[str, Any]) -> bool:
    """An observed LangChain or OpenAI Agents record (a tool not passed through
    ``wrap_tools``) mocked replay cannot serve -- the capsule shows, before anything runs, that
    the call would be refused (strict) or need ``--allow-unknown-mutation``
    (``--permissive``). Observed records that *can* be served are served by
    default (ADR-0306 r3 amendment) and are not "not served"."""
    return observed_not_served_reason(record) is not None


#: Most tool names listed per surface in ``tool_calls_not_served_by_surface``.
MAX_LISTED_NOT_SERVED_TOOLS = 10
#: Most distinct reasons listed per surface there.
MAX_LISTED_NOT_SERVED_REASONS = 5


def not_served_tool_calls(
    tool_calls: list[dict[str, Any]], coverage: NestedCoverage = NO_COVERAGE,
) -> dict[str, dict[str, Any]]:
    """Recorded observed calls mocked replay cannot serve, as ``{surface:
    {"count", "tools", "reasons"}}`` (distinct tool names, sorted, at most
    :data:`MAX_LISTED_NOT_SERVED_TOOLS`; distinct reasons in first-seen order,
    at most :data:`MAX_LISTED_NOT_SERVED_REASONS`); empty when there are none.

    A record *coverage* covers is left out: a served ancestor's body never runs,
    so the call is never made (ADR-0306 r3c)."""
    counts: dict[str, int] = {}
    names: dict[str, set[str]] = {}
    reasons: dict[str, list[str]] = {}
    for record in tool_calls:
        if not isinstance(record, dict) or coverage.is_covered(record):
            continue
        reason = observed_not_served_reason(record)
        if reason is None:
            continue
        surface = str(tool_surface(record))
        counts[surface] = counts.get(surface, 0) + 1
        names.setdefault(surface, set()).add(str(record.get("tool_name")))
        listed = reasons.setdefault(surface, [])
        if len(listed) < MAX_LISTED_NOT_SERVED_REASONS and reason not in listed:
            listed.append(reason)
    return {
        surface: {
            "count": n,
            "tools": sorted(names[surface])[:MAX_LISTED_NOT_SERVED_TOOLS],
            "reasons": reasons[surface][:MAX_LISTED_NOT_SERVED_REASONS],
        }
        for surface, n in counts.items()
    }


def not_served_dry_run_lines(
    tool_calls: list[dict[str, Any]], coverage: NestedCoverage = NO_COVERAGE,
) -> list[str]:
    """One ``--dry-run`` line per recorded observed call replay cannot serve
    (records *coverage* covers are left out, as in :func:`not_served_tool_calls`)."""
    lines = []
    for record in tool_calls:
        reason = (
            observed_not_served_reason(record)
            if isinstance(record, dict) and not coverage.is_covered(record) else None
        )
        if reason is not None:
            label = OBSERVED_SURFACE_LABELS.get(str(tool_surface(record)), "tool")
            lines.append(
                f"  [NOT SERVED] {label} tool call ({visible(record.get('tool_name'))}) -- "
                f"observed (not passed through wrap_tools): {visible(reason)}\n"
            )
    return lines


def describe_not_served(by_surface: dict[str, dict[str, Any]]) -> str:
    """``observed LangChain tool calls (...) without a servable record: 2 (read_log, ...)``."""
    parts = []
    for surface, entry in sorted(by_surface.items()):
        label = OBSERVED_SURFACE_LABELS.get(surface)
        what = (
            f"observed {label} tool calls (not passed through wrap_tools) without a "
            "servable record"
            if label is not None else surface
        )
        tools = ", ".join(entry.get("tools") or [])
        parts.append(f"{what}: {int(entry.get('count', 0))}" + (f" ({tools})" if tools else ""))
    return "; ".join(parts)


def is_servable_tool_record(record: dict[str, Any]) -> bool:
    """On an intercepted surface and servable: what ``tool_calls_available`` counts."""
    return is_interceptable_tool_call(record) and not_servable_reason(record) is None


def _stored_arguments_digest(record: dict[str, Any]) -> str | None:
    """The payloads-off python or ADK record's stored digest, else ``None``."""
    if tool_surface(record) not in CODEC_TOOL_SURFACES:
        return None
    ext = record.get("extensions")
    digest = ext.get(_tool_codec.ARGUMENTS_DIGEST_EXT) if isinstance(ext, dict) else None
    return digest if isinstance(digest, str) and digest else None


def _record_arguments(record: dict[str, Any]) -> Any:
    arguments = record.get("arguments")
    if tool_surface(record) in CODEC_TOOL_SURFACES:
        return arguments or {}
    return arguments


def record_arguments_digest(record: dict[str, Any]) -> str:
    """The argument digest a replayed call is matched against: redact-then-hash.

    Every surface hashes a record's arguments **after** ADR-0009 secret
    redaction (``_tool_codec.redacted_arguments_digest``), exactly as the live
    call's arguments are hashed (ADR-0306 D12.3), so an argument the capsule
    scanner redacted at seal still matches -- the python surface since slice 1,
    MCP since slice 4. Redaction is idempotent, so a sealed and an unsealed
    capsule hash alike. A python-surface record captured with payload capture
    off holds no arguments, only this digest (``io.novafabric.arguments_digest``).
    """
    stored = _stored_arguments_digest(record)
    if stored is not None:
        return stored
    return _tool_codec.redacted_arguments_digest(
        _record_arguments(record), pack=pack_of(record)
    )


def record_raw_arguments_digest(record: dict[str, Any]) -> str | None:
    """ADR-0300's raw digest of the stored arguments, for the matcher's exact tier.

    ``None`` when the record holds no arguments (payloads off). Computed in
    memory at replay only, never written: the dual-hash fallback that keeps a
    capsule matching exactly as it did before redact-then-hash (see
    :class:`ToolCallMatcher`).
    """
    if _stored_arguments_digest(record) is not None:
        return None
    return normalized_arg_hash(_record_arguments(record))


def _span_text(record: dict[str, Any]) -> tuple[str, str] | None:
    """The start and finish of *record* as text, or ``None`` when one is missing.

    Made once per record: a timestamp is capsule data of any type and length, and
    a record is compared with many others."""
    try:
        return str(record["started_at"]), str(record["finished_at"])
    except KeyError:
        return None


def _nests(outer: tuple[str, str] | None, inner: tuple[str, str] | None) -> bool:
    if outer is None or inner is None:
        return False
    return outer[0] <= inner[0] and inner[1] <= outer[1]


def not_interceptable_tool_calls(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recorded tool calls on a surface replay does not intercept: a workload that makes
    them again makes them live. A proxy duplicate of a hook record is not one."""
    return [
        r for r in tool_calls if not (is_interceptable_tool_call(r) or is_exchange_leg(r))
    ]


#: What capture writes for an MCP server that gave no name.
UNNAMED_SERVER = "unknown"


def recorded_server(record: dict[str, Any], *, pack: str | None = None) -> str | None:
    """The MCP server *record* names, or ``None`` when it names none."""
    mcp = record.get("mcp")
    name = mcp.get("server_name") if isinstance(mcp, dict) else None
    if not name:
        provider = record.get("tool_provider")
        if isinstance(provider, str) and provider.startswith("mcp://"):
            name = provider.removeprefix("mcp://")
    return comparable_server(name, pack=pack)


def recorded_server_version(record: dict[str, Any], *, pack: str | None = None) -> str | None:
    """The version the MCP server of *record* reported, or ``None``."""
    mcp = record.get("mcp")
    version = mcp.get("server_version") if isinstance(mcp, dict) else None
    return comparable_server(version, pack=pack)


def comparable_server(name: Any, *, pack: str | None = None) -> str | None:
    """A server name as it is compared: redacted as the capsule's records are."""
    if not isinstance(name, str) or not name or name == UNNAMED_SERVER:
        return None
    return str(redact_for_digest(name, pack=pack))


def interceptable_tool_calls(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recorded tool calls a dispatcher can serve, in recorded order.

    When one call was captured twice -- by the in-process MCP hook *and* by
    ``nova mcp-proxy`` on the wire -- the proxy record (same name and arguments,
    time interval nested inside the hook record's, and no other server named) is
    dropped, so one replayed call is never expected to consume two records.
    """
    candidates = [r for r in tool_calls if is_interceptable_tool_call(r)]
    # Hook records' time spans by signature, so that each record's arguments are
    # hashed once and a proxy record is compared only with the calls it could be a
    # twin of.
    hooks: dict[tuple[Any, str], list[tuple[tuple[str, str] | None, str | None]]] = {}
    if any(_is_proxy_record(r) for r in candidates):
        for record in candidates:
            if not _is_proxy_record(record):
                hooks.setdefault(_signature(record), []).append(
                    (_span_text(record), recorded_server(record))
                )
    dropped: set[int] = set()
    for idx, rec in enumerate(candidates):
        if not _is_proxy_record(rec):
            continue
        twins = hooks.get(_signature(rec), [])
        span = _span_text(rec) if twins else None
        server = recorded_server(rec) if twins else None
        for position, (hook, hook_server) in enumerate(twins):
            other_server = None not in (server, hook_server) and server != hook_server
            if _nests(hook, span) and not other_server:
                del twins[position]  # one hook record absorbs one twin
                dropped.add(idx)
                break
    return [r for i, r in enumerate(candidates) if i not in dropped]


def _signature(record: dict[str, Any]) -> tuple[Any, str]:
    return record.get("tool_name"), normalized_arg_hash(record.get("arguments"))


def proxy_pairs(tool_calls: list[dict[str, Any]]) -> int:
    """The most record pairs :func:`interceptable_tool_calls` can compare: proxy
    records times hook records, per tool name and arguments."""
    candidates = [r for r in tool_calls if is_interceptable_tool_call(r)]
    if not any(_is_proxy_record(r) for r in candidates):
        return 0
    proxies: Counter[tuple[Any, str]] = Counter()
    hooks: Counter[tuple[Any, str]] = Counter()
    for record in candidates:
        (proxies if _is_proxy_record(record) else hooks)[_signature(record)] += 1
    return sum(count * hooks[signature] for signature, count in proxies.items())


MatchHow = Literal["id", "signature", "redacted-signature"]


def _answer_of(record: dict[str, Any]) -> str:
    """What replay serves from an MCP *record*, as one comparable text. The JSON-RPC
    envelope's id differs between any two calls and is no part of it."""
    mcp = record.get("mcp")
    envelope = mcp.get("response_envelope") if isinstance(mcp, dict) else None
    payload = envelope.get("result") if isinstance(envelope, dict) else None
    if not isinstance(payload, dict):
        payload = record.get("result")
    error = record.get("error")
    if isinstance(error, dict):
        error = [error.get("type"), error.get("message")]
    return json.dumps([record.get("status"), payload, error], sort_keys=True, default=str)


def _answers_in_flight(
    records: list[dict[str, Any]], servers: list[str | None], keys: list[tuple[Any, str]],
) -> dict[int, dict[str | None, set[str]]]:
    """For each record, the answers of the records with its key that were in flight
    together with it, by the server they name.

    Records are written as calls finish and served as calls are made, so among calls
    in flight together the file does not say which record belongs to which call. A
    record without both times counts as in flight with every record of its key.
    """
    grouped: dict[tuple[Any, str], list[int]] = {}
    for idx, key in enumerate(keys):
        grouped.setdefault(key, []).append(idx)
    answers: dict[int, dict[str | None, set[str]]] = {}

    def close(run: list[int]) -> None:
        by_server: dict[str | None, set[str]] = {}
        for idx in run:
            by_server.setdefault(servers[idx], set()).add(_answer_of(records[idx]))
        for idx in run:
            answers[idx] = by_server

    for indices in grouped.values():
        if len(indices) < 2:
            continue
        spans = {i: _span_text(records[i]) for i in indices}
        timed = [(span, i) for i, span in spans.items() if span is not None]
        if len(timed) < len(indices):
            close(indices)
            continue
        timed.sort()
        run: list[int] = []
        first = last = ""
        for (start, end), idx in timed:
            if run and not (start < last or start == first):
                close(run)
                run = []
            if not run:
                first, last = start, end
            run.append(idx)
            last = max(last, end)
        close(run)
    return answers


def recorded_session(record: dict[str, Any]) -> int | None:
    """The number of the connection *record*'s MCP call was made on, or ``None``
    when it was not recorded."""
    extensions = record.get("extensions")
    value = extensions.get(MCP_SESSION_EXT) if isinstance(extensions, dict) else None
    return value if type(value) is int and value > 0 else None


class _SessionAnswers:
    """The (connection, answer) pairs of some records, to ask in constant time whether
    another connection recorded another answer."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._pairs = {
            (session, _answer_of(record))
            for record in records
            if (session := recorded_session(record)) is not None
        }
        #: An MCP record without a connection number: the pairs leave it out.
        self.unnumbered = any(
            recorded_session(r) is None and tool_surface(r) == TOOL_SURFACE_MCP for r in records
        )
        self._by_session = Counter(session for session, _ in self._pairs)
        self._by_answer = Counter(answer for _, answer in self._pairs)

    def another_differs(self, session: int, answer: str) -> bool:
        both = (session, answer) in self._pairs
        alike = self._by_session[session] + self._by_answer[answer] - both
        return len(self._pairs) > alike


@dataclass
class ToolMatch:
    """Outcome of matching one replayed tool call.

    ``how`` is ``"redacted-signature"`` when the match needed redact-then-hash:
    the live arguments held a detected secret and no record held the same raw
    arguments, so recorded order chose among records whose secrets redact alike.
    """

    record: dict[str, Any] | None
    how: MatchHow | None = None
    reason: str | None = None
    #: MCP only: the server of the call was not compared with the record's, because
    #: the live session or the record names none.
    server_unchecked: bool = False
    #: MCP only: another record the call may have been served holds a different
    #: answer, and nothing says which is the call's: it was in flight at the same time
    #: (:func:`_answers_in_flight`), or the call is made on another connection than the
    #: one recorded and the other record on another one too, or the live session reports
    #: another server version than the served record's and the other record holds it.
    answer_uncertain: bool = False


def without_retried_interruptions(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*tool_calls* less each interrupted ``record.tool`` call that was made again.

    An interrupted call has no answer to serve, and matched first it would stand
    before its retry's. Releases up to v0.129.0 wrote no record of it, so a run
    with a timeout and a retry replayed. A record is left out only when a later
    one of the same tool and arguments can be served; an interrupted call that
    was not made again stays, and is refused.
    """
    from novafabric.capture.hooks._python_tool import INTERRUPTED_REASON

    def interrupted(record: dict[str, Any]) -> bool:
        ext = record.get("extensions")
        reason = ext.get(_tool_codec.NOT_SERVABLE_REASON_EXT) if isinstance(ext, dict) else None
        return isinstance(reason, str) and INTERRUPTED_REASON in reason

    if not any(interrupted(r) for r in tool_calls):
        return tool_calls
    answered: set[tuple[str, str, str | None]] = set()
    kept: list[dict[str, Any]] = []
    for record in reversed(tool_calls):
        key = (
            str(record.get("tool_name")),
            record_arguments_digest(record),
            record_raw_arguments_digest(record),
        )
        if interrupted(record):
            if key in answered:
                continue
        elif not_servable_reason(record) is None:
            answered.add(key)
        kept.append(record)
    kept.reverse()
    return kept


class ToolCallMatcher:
    """One-to-one matching of replayed tool calls to recorded ones.

    An MCP record answers only calls on the server it names: a call on a server with a
    name is served that server's records, else records that name none. When the live
    session gives no name, any server's record is a candidate.

    Order of preference:

    1. exact ``tool_call_id`` (when the surface carries one) with the same name;
    2. tool name + argument hash, earliest unconsumed record first -- so
       repeated identical calls consume distinct records in recorded order.
       Two hashes, in this order (the dual-hash fallback, ADR-0306 D12.3):

       a. the **raw** hash (ADR-0300 D6): the record holds exactly these
          arguments. Every call an older replay matched still matches, and to
          the same record;
       b. the **redact-then-hash** digest (:func:`record_arguments_digest`):
          the arguments are equal once ADR-0009 secrets are masked, so a call
          whose secret the capsule scanner redacted at seal still matches.
          Two different secrets caught by one rule collapse to one value here,
          and recorded order decides between them (``how`` says so).
    3. otherwise **unmatched**, with a reason. A record is never served twice:
       this is the dict-keyed-by-signature bug class ``nova diff`` once had.

    Indexed by ``(name, digest)`` -> queue of unconsumed record indices, so
    tier 2 is amortised O(1) per call instead of a scan of the capsule
    (ADR-0306 D9). Thread-safe: decorated python tools may run on executor
    threads (ADR-0306 D6.4). Raw digests live in memory only.
    """

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = list(records)
        #: The rules every digest here is taken with: those of the capsule.
        self._pack = next((p for r in self._records if (p := pack_of(r)) is not None), None)
        self._hashes = [record_arguments_digest(r) for r in self._records]
        self._raw_hashes = [record_raw_arguments_digest(r) for r in self._records]
        self._consumed = [False] * len(self._records)
        self._consumed_count = 0
        self._lock = threading.Lock()
        self._index: dict[tuple[Any, str], deque[int]] = {}
        self._raw_index: dict[tuple[Any, str], deque[int]] = {}
        self._signatures_by_name: dict[Any, set[str]] = {}
        #: The MCP server each record names; ``None`` for every other record.
        self._servers = [recorded_server(r, pack=self._pack) for r in self._records]
        self._server_index: dict[tuple[str | None, Any, str], deque[int]] = {}
        self._server_raw_index: dict[tuple[str | None, Any, str], deque[int]] = {}
        #: :func:`_answers_in_flight` by raw and by redacted digest, built on first use.
        self._in_flight: dict[bool, dict[int, dict[str | None, set[str]]]] = {}
        #: Record indices by (raw digest?, name, digest), and what was asked of them.
        self._by_key: dict[tuple[bool, Any, str], list[int]] = {}
        self._session_answers: dict[tuple[bool, Any, str, str | None], _SessionAnswers] = {}
        #: The answers of the records of a key, server and server version.
        self._version_answers: dict[tuple[bool, Any, str, str | None, str], set[str]] = {}
        #: Whether the MCP records of a key and server hold more than one answer.
        self._answers_differ: dict[tuple[bool, Any, str, str | None], bool] = {}
        #: The servers that hold a record of (name, digest), consumed or not.
        self._holders: dict[tuple[Any, str], set[str | None]] = {}
        for idx, (rec, digest) in enumerate(zip(self._records, self._hashes)):
            name = rec.get("tool_name")
            server = self._servers[idx]
            self._index.setdefault((name, digest), deque()).append(idx)
            self._server_index.setdefault((server, name, digest), deque()).append(idx)
            self._holders.setdefault((name, digest), set()).add(server)
            self._signatures_by_name.setdefault(name, set()).add(digest)
            self._by_key.setdefault((False, name, digest or ""), []).append(idx)
            raw = self._raw_hashes[idx]
            if raw is not None:
                self._by_key.setdefault((True, name, raw), []).append(idx)
                self._raw_index.setdefault((name, raw), deque()).append(idx)
                self._server_raw_index.setdefault((server, name, raw), deque()).append(idx)

    def __len__(self) -> int:
        return len(self._records)

    @property
    def consumed_count(self) -> int:
        return self._consumed_count

    def unconsumed(self) -> list[dict[str, Any]]:
        return [r for r, used in zip(self._records, self._consumed) if not used]

    def _take(self, idx: int, how: MatchHow) -> ToolMatch:
        self._consumed[idx] = True
        self._consumed_count += 1
        return ToolMatch(record=self._records[idx], how=how)

    def _first_unconsumed(self, queue: deque[int] | None) -> int | None:
        while queue:
            idx = queue.popleft()
            if not self._consumed[idx]:  # another tier may have taken it
                return idx
        return None

    def _find(
        self, raw: bool, name: str, digest: str, server: str | None
    ) -> int | None:
        """The earliest unconsumed record of *name* and *digest* a call on *server*
        may be served."""
        if server is None:
            index = self._raw_index if raw else self._index
            return self._first_unconsumed(index.get((name, digest)))
        by_server = self._server_raw_index if raw else self._server_index
        for holder in (server, None):
            found = self._first_unconsumed(by_server.get((holder, name, digest)))
            if found is not None:
                return found
        return None

    def _served(
        self, idx: int, how: MatchHow, server: str | None, *, raw: bool = False,
        session: int | None = None, twin: bool = False, version: str | None = None,
    ) -> ToolMatch:
        match = self._take(idx, how)
        if tool_surface(self._records[idx]) == TOOL_SURFACE_MCP:
            match.server_unchecked = server is None or self._servers[idx] is None
            match.answer_uncertain = (
                self._answer_uncertain(idx, server, raw)
                or self._another_connections(idx, server, raw, session, twin)
                or self._another_version(idx, server, raw, version)
            )
        return match

    def _candidates(
        self, key: tuple[bool, Any, str], server: str | None
    ) -> list[dict[str, Any]]:
        """The records of *key* a call on *server* may be served, consumed or not."""
        return [
            self._records[i]
            for i in self._by_key.get(key, [])
            if server is None or self._servers[i] in (server, None)
        ]

    def _another_version(
        self, idx: int, server: str | None, raw: bool, version: str | None
    ) -> bool:
        """Does the live session report another server version than record *idx* was
        made on, and does a record of that version, which the call may have been served,
        hold another answer?

        Servers of one name opened one after the other in another order keep their
        connection numbers, so the version they report is what can still differ.
        """
        record = self._records[idx]
        recorded = recorded_server_version(record, pack=self._pack)
        if version is None or recorded is None or version == recorded:
            return False
        digest = (self._raw_hashes if raw else self._hashes)[idx] or ""
        key = (raw, record.get("tool_name"), digest)
        cached = (*key, server, version)
        answers = self._version_answers.get(cached)
        if answers is None:
            answers = self._version_answers[cached] = {
                _answer_of(r)
                for r in self._candidates(key, server)
                if recorded_server_version(r, pack=self._pack) == version
            }
        return len(answers) > 1 or (bool(answers) and _answer_of(record) not in answers)

    def _another_connections(
        self, idx: int, server: str | None, raw: bool, session: int | None, twin: bool
    ) -> bool:
        """Was record *idx* made on another connection than *session*, and is there a
        record the call may have been served, of another connection than *idx*'s, with
        another answer?

        Servers of one name, or of none, can only be told apart by the order in which
        the program connects to them. When the two numbers agree, or one is unknown,
        nothing contradicts the record. *raw*: it matched on the raw arguments.

        A record with no number (an earlier release, ``nova mcp-proxy``) has nothing
        to compare. While *twin* -- another open connection goes to a server of the
        same name -- any other answer the call may have been served makes it uncertain,
        when record *idx* or one of those records has no number.
        """
        record = self._records[idx]
        recorded = recorded_session(record)
        if recorded is None:
            if not twin:
                return False
        elif session is None or session == recorded:
            return False
        digest = (self._raw_hashes if raw else self._hashes)[idx] or ""
        key = (raw, record.get("tool_name"), digest)
        cached = (*key, server)

        if recorded is not None:
            answers = self._session_answers.get(cached)
            if answers is None:
                answers = _SessionAnswers(self._candidates(key, server))
                self._session_answers[cached] = answers
            if not (twin and answers.unnumbered):
                return answers.another_differs(recorded, _answer_of(record))
        if cached not in self._answers_differ:
            self._answers_differ[cached] = len({
                _answer_of(r)
                for r in self._candidates(key, server)
                if tool_surface(r) == TOOL_SURFACE_MCP
            }) > 1
        return self._answers_differ[cached]

    def _answer_uncertain(self, idx: int, server: str | None, raw: bool) -> bool:
        """Could a call on *server* that was served record *idx* have been another
        record's, with another answer? *raw*: it matched on the raw arguments."""
        if raw not in self._in_flight:
            digests = self._raw_hashes if raw else self._hashes
            keys = [
                (r.get("tool_name"), d or "") for r, d in zip(self._records, digests)
            ]
            self._in_flight[raw] = _answers_in_flight(self._records, self._servers, keys)
        by_server = self._in_flight[raw].get(idx, {})
        candidates = by_server if server is None else {server, None}
        found: set[str] = set()
        for holder in candidates:
            found |= by_server.get(holder, set())
        return len(found) > 1

    def match(
        self, tool_call_id: str | None, tool_name: str, arguments: Any,
        *, server: str | None = None, session: int | None = None, twin: bool = False,
        version: str | None = None,
    ) -> ToolMatch:
        """Match and consume one record. *server*: the MCP server the live call goes to,
        ``None`` when the session gives no name (or the surface has no servers).
        *session*: the number of the live MCP session, ``None`` when it has none.
        *twin*: another open session goes to a server of the same name. *version*: the
        version the live server reports."""
        return self.match_digest(
            tool_call_id, tool_name, self.digest(arguments),
            raw_digest=normalized_arg_hash(arguments),
            server=comparable_server(server, pack=self._pack),
            session=session, twin=twin,
            version=comparable_server(version, pack=self._pack),
        )

    def digest(self, arguments: Any) -> str:
        """The digest of live *arguments* to match on: with the rules of the capsule. Never
        written; a report carries the digest under the current rules."""
        return _tool_codec.redacted_arguments_digest(arguments, pack=self._pack)

    def _unmatched_reason(self, tool_name: str, holds_secret: bool) -> str:
        why = cannot_be_repeated(self._pack)
        if why is not None and holds_secret and any(
            r.get("tool_name") == tool_name and _stored_arguments_digest(r) is not None
            for r in self._records
        ):
            return f"these arguments could not be compared with the recorded ones: {why}"
        return "the tool was recorded, but not with these arguments"

    def cover(self, boundary_ids: set[str]) -> list[dict[str, Any]]:
        """Consume, without serving, every unconsumed record written inside one of
        *boundary_ids* (ADR-0306 slice 4, nested coverage); return them.

        A served ``record.tool`` boundary never runs its body, so the calls it
        made at capture are never requested: they are *covered* by the served
        result, not left over. Each record is covered at most once.
        """
        covered: list[dict[str, Any]] = []
        with self._lock:
            for idx, rec in enumerate(self._records):
                if not self._consumed[idx] and nested_within(rec) in boundary_ids:
                    self._consumed[idx] = True
                    self._consumed_count += 1
                    covered.append(rec)
        return covered

    def match_digest(
        self, tool_call_id: str | None, tool_name: str, digest: str,
        *, raw_digest: str | None = None, holds_secret: bool | None = None,
        server: str | None = None, session: int | None = None, twin: bool = False,
        version: str | None = None,
    ) -> ToolMatch:
        """As :meth:`match`, for a caller that already hashed its arguments.

        *digest* is the redact-then-hash digest (tier 2b, :meth:`digest`);
        *raw_digest*, when given, is tried first (tier 2a). *holds_secret* says for a
        caller without a *raw_digest* whether a rule masked anything in the arguments.
        """
        with self._lock:
            if tool_call_id:
                for idx, rec in enumerate(self._records):
                    if self._consumed[idx] or rec.get("tool_call_id") != tool_call_id:
                        continue
                    if rec.get("tool_name") == tool_name:
                        return self._served(idx, "id", server)
                    return ToolMatch(
                        record=None,
                        reason=(
                            f"tool_call_id {tool_call_id!r} was recorded for "
                            f"{rec.get('tool_name')!r}, not {tool_name!r}"
                        ),
                    )
            if raw_digest is not None:
                found = self._find(True, tool_name, raw_digest, server)
                if found is not None:
                    return self._served(
                        found, "signature", server, raw=True, session=session, twin=twin,
                        version=version,
                    )
            found = self._find(False, tool_name, digest, server)
            if found is not None:
                # Redaction changed nothing in the live arguments, or the record
                # holds them raw: no secret was collapsed to reach this record.
                exact = raw_digest is None or raw_digest in (digest, self._raw_hashes[found])
                return self._served(
                    found, "signature" if exact else "redacted-signature", server,
                    session=session, twin=twin, version=version,
                )
            signatures = self._signatures_by_name.get(tool_name)
            if signatures and digest in signatures:
                holders = self._holders.get((tool_name, digest), set())
                if server is not None and not holders & {server, None}:
                    reason = (
                        "the tool was recorded with these arguments only on another MCP server"
                    )
                else:
                    reason = "every recorded call with these arguments was already consumed"
            elif signatures:
                if holds_secret is None:
                    holds_secret = raw_digest is not None and raw_digest != digest
                reason = self._unmatched_reason(tool_name, holds_secret)
            else:
                reason = "no recorded call to this tool"
            return ToolMatch(record=None, reason=reason)


# ── tool-result echo check (ADR-0306 D10, slice 4) ───────────────────────────

#: Kind of a reported echo mismatch. Report-only (owner Q10): it is listed under
#: ``replay_contract.tool_result_echo``, never in ``divergences``, and never fails
#: a replay.
TOOL_RESULT_ECHO_MISMATCH = "tool_result_echo_mismatch"
TOOL_RESULT_ECHO_POLICY = "report-only"

#: ``not_checked`` reasons (stable strings, counted in the result).
ECHO_NOT_RECORDED = "the capsule recorded no request messages for this model call"
ECHO_NO_COUNTERPART = "no tool result with this id was recorded at this position"
#: ``mismatched`` reasons.
ECHO_DIFFERS = "the result the replay sent back differs from the recorded one"
ECHO_NOT_SENT = "recorded at this position, but the replay sent no result for it"


def _field(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def tool_result_messages(messages: Any) -> dict[str, Any] | None:
    """``tool_call_id`` -> the tool result a model request sends back (D10, fact 6).

    Reads the three shapes the served surfaces use, from dicts or SDK objects:

    * Chat Completions: a ``role: "tool"`` message -> its ``content``;
    * Anthropic Messages: a ``tool_result`` block in a ``user`` message ->
      ``{"content", "is_error"}``, keyed by ``tool_use_id``;
    * Responses API: a ``function_call_output`` input item -> its ``output``;
    * AWS Bedrock Converse: a ``toolResult`` block in a ``user`` message ->
      ``{"content", "status"}``, keyed by ``toolUseId``.

    ``None`` when *messages* is not a non-empty list: a request with no message
    list (or a record that kept none) has nothing to compare, which is never
    the same as "matched". The first result per id wins.
    """
    if not isinstance(messages, (list, tuple)) or not messages:
        return None
    out: dict[str, Any] = {}

    def put(call_id: Any, value: Any) -> None:
        if isinstance(call_id, str) and call_id and call_id not in out:
            out[call_id] = value

    for item in messages:
        if _field(item, "role") == "tool":
            put(_field(item, "tool_call_id"), _field(item, "content"))
        elif _field(item, "type") == "function_call_output":
            put(_field(item, "call_id"), _field(item, "output"))
        elif _field(item, "role") == "user":
            content = _field(item, "content")
            if isinstance(content, (list, tuple)):
                for block in content:
                    if _field(block, "type") == "tool_result":
                        put(_field(block, "tool_use_id"), {
                            "content": _field(block, "content"),
                            "is_error": bool(_field(block, "is_error")),
                        })
                    elif isinstance(_field(block, "toolResult"), dict):
                        result = _field(block, "toolResult")
                        put(result.get("toolUseId"), {
                            "content": result.get("content"),
                            "status": result.get("status"),
                        })
    return out


def request_messages(kwargs: dict[str, Any]) -> Any:
    """The message list of a replayed ``create`` call (``input`` for Responses)."""
    if "messages" in kwargs:
        return kwargs.get("messages")
    return kwargs.get("input")


# ── event log (written in the replayed process, read by the engine) ──────────


#: Event-log fields that are not part of a divergence entry.
_NOT_DIVERGENCE_FIELDS = frozenset({"event", SEQ_KEY, WRITER_KEY})


class ReplayEventLog(_ChildEventLog):
    """Append-only JSON-lines log of what the dispatchers did.

    Written line by line, so it survives a crash of the replayed process; each
    line carries the writer's pid, so a command that starts several Python
    interpreters is visible. Writing never raises into the workload; a line that
    could not be written is still detected (``_event_log_integrity``).
    """


def read_events(path: Path) -> list[dict[str, Any]]:
    """The event log's lines, then one ``event_log_ledger`` event per writer ledger beside
    it (``_event_log_integrity``): the ledgers show lines the log lost, its last ones too."""
    from novafabric._capsule_fs import CapsuleEntryError

    events: list[dict[str, Any]] = []
    try:
        raw = read_replay_file(path)
    except FileNotFoundError:
        raw = b""
    except (CapsuleEntryError, OSError):  # a link stands where the log was
        raw = b""
        events.append(unreadable_log_entry())
    for line in split_lines(raw.decode("utf-8", errors="replace")):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            item = None
        if isinstance(item, dict):
            events.append(item)
        else:  # torn or malformed: a line is lost, even if no ledger shows it
            events.append(unreadable_log_entry())
    return events + read_ledgers(path)


# ── summary ──────────────────────────────────────────────────────────────────


@dataclass
class ReplayContractReport:
    """What a mocked replay actually served, refused and left over."""

    divergence_policy: str
    substitute_tools: bool
    interception_surfaces: list[str] = field(default_factory=list)
    dispatcher_installed: bool = False
    model_calls_recorded: int = 0
    model_calls_available: int = 0
    model_calls_mocked: int = 0
    model_calls_unmatched: int = 0
    model_calls_live: int = 0
    #: Calls ``--permissive`` let through into a sandbox that lets no send out.
    model_calls_blocked: int = 0
    model_calls_unconsumed: int = 0
    model_errors_replayed: int = 0
    tool_calls_recorded: int = 0
    tool_calls_available: int = 0
    tool_calls_not_interceptable: int = 0
    #: The names of those tools, each once.
    not_interceptable_tools: list[str] = field(default_factory=list)
    #: Tool calls a served model reply asked for that the capsule holds no result for,
    #: by (tool name, outcome): ``_undeclared_tools``.
    undeclared_tools: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Of those, by name: a served MCP tool that may be the same one.
    undeclared_similar: dict[str, str] = field(default_factory=dict)
    tool_calls_mocked: int = 0
    tool_calls_live: int = 0
    tool_calls_unmatched: int = 0
    tool_calls_unconsumed: int = 0
    tool_calls_refused: int = 0
    tool_calls_by_surface: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Live tool calls by (surface, tool name), in first-seen order: what the
    #: ``[LIVE] tool call`` lines name.
    tool_calls_live_by_tool: dict[tuple[str, str], int] = field(default_factory=dict)
    #: ADR-0306 r3: served tool calls whose result did not come from the record
    #: itself, by source (``model-request-echo``); empty -> omitted.
    tool_calls_mocked_by_source: dict[str, int] = field(default_factory=dict)
    #: Served MCP calls whose server was not compared, because the live session or
    #: the record names none; zero -> omitted.
    tool_calls_server_unchecked: int = 0
    #: Served MCP calls whose recorded result could be another call's
    #: (``ToolMatch.answer_uncertain``); zero -> omitted.
    tool_calls_answer_uncertain: int = 0
    #: Recorded tool calls replay does not serve by policy (LangChain tools
    #: that were not passed through ``wrap_tools``), by surface
    #: (``{"count", "tools"}``); they run live if made (``--permissive``).
    tool_calls_not_served_by_surface: dict[str, dict[str, Any]] = field(default_factory=dict)
    network_observed: bool = False
    network_connections_live: int = 0
    network_connections_capped: bool = False
    network_destinations: list[str] = field(default_factory=list)
    #: Per ``host:port``, the attempts logged (``network_live``) and how
    #: they ended (``network_connect_outcome``), first-seen order.
    network_connect_attempts: dict[str, int] = field(default_factory=dict)
    network_connect_outcomes: dict[str, dict[str, int]] = field(default_factory=dict)
    #: W0 (ADR-0319 amendment): connect attempts past loopback -- none of them is a
    #: served surface, which answers in-process -- and their distinct destinations;
    #: a strict replay diverges on any (``unserved_network``).
    network_connections_unserved: int = 0
    network_connections_unserved_children: int = 0
    network_destinations_unserved: list[str] = field(default_factory=list)
    #: What the re-run reached that replay neither serves nor refuses, by name, in
    #: first-seen order (``_live_reach``). Informational: not in the fidelity verdict.
    live_reach: list[str] = field(default_factory=list)
    #: Informational, never a divergence: a client's background request answered locally
    #: instead of sent (``_hub_lookup``), per ``(method, host, path, status)``.
    side_requests_unserved: dict[tuple[str, str, str, int], int] = field(default_factory=dict)
    divergences: list[dict[str, Any]] = field(default_factory=list)
    #: ``replay.yaml`` overrides and whether this replay honours each
    #: (ADR-0306 D11); written only when the capsule has overrides.
    tool_overrides: list[dict[str, Any]] = field(default_factory=list)
    #: Records consumed as covered by a served nested ``record.tool`` boundary
    #: (ADR-0306 slice 4): never requested, because the boundary's body never ran.
    model_calls_covered: int = 0
    tool_calls_covered: int = 0
    #: The D10 echo check, report-only (ADR-0306 slice 4, owner Q10).
    echo_matched: int = 0
    echo_not_checked: dict[str, int] = field(default_factory=dict)
    echo_mismatches: list[dict[str, Any]] = field(default_factory=list)
    #: ADR-0319: recorded model calls mocked replay cannot serve, by
    #: ``gen_ai.system`` (``{"count", "hosts"}``); they run live if made.
    model_calls_not_servable_by_system: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )
    #: ADR-0319: child processes the observed processes started (audit hook);
    #: their file activity is not observed, their network only when they report in.
    child_processes_observed: bool = False
    #: Native transports (``NATIVE_TRANSPORTS``) an observed process may have used: their
    #: connections are invisible to the socket observer, so the live count is a lower bound.
    network_observation_gaps: set[str] = field(default_factory=set)
    #: Compiled code in no list that can open connections and that an observed process
    #: loaded. The published gaps are a closed set, so these are named in the verdict's
    #: ``network_coverage`` check instead; the coverage is partial either way.
    unlisted_native_libraries: set[str] = field(default_factory=set)
    #: An observed process has compiled code it could not examine (no ``/proc``, or off
    #: Linux compiled code on no quiet list), which could have connected unseen.
    native_libraries_unexamined: bool = False
    #: Name lookups the observed processes made through Python's ``socket`` module:
    #: reported, neither a connection nor a gap.
    network_name_lookups: int = 0
    child_processes_spawned: int = 0
    child_processes_capped: bool = False
    child_processes_argv0: list[str] = field(default_factory=list)
    #: Started children that reported their own connections
    #: (``observer_started`` from a process whose parent was observed), and the
    #: connections made by observed processes other than the root.
    child_processes_network_observed: int = 0
    #: Started children that are one of the system's read-only probes (``uname`` with
    #: plain flags, see ``read_only_probe``): counted here, not in ``child_processes_spawned``.
    child_processes_read_only_probes: int = 0
    network_connections_live_children: int = 0
    #: What the replay launched (``None``: not examined) and whether that
    #: process itself -- not merely some Python process below it -- reported that its
    #: observers were installed.
    launched_program: LaunchedProgram | None = None
    root_reported: bool = False

    def connect_outcomes_listed(self) -> list[dict[str, Any]]:
        """``network_connect_outcomes``: per destination (first
        :data:`MAX_LISTED_NETWORK_DESTINATIONS`), its attempts and their outcomes;
        an attempt with no outcome event (the process ended inside the call) is
        ``unknown``, so the outcomes always sum to the attempts."""
        listed: list[dict[str, Any]] = []
        for destination, attempts in list(self.network_connect_attempts.items())[
            :MAX_LISTED_NETWORK_DESTINATIONS
        ]:
            seen = dict(sorted(self.network_connect_outcomes.get(destination, {}).items()))
            unknown = attempts - sum(seen.values())
            if unknown > 0:
                seen[CONNECT_OUTCOME_UNKNOWN] = unknown
            listed.append({"destination": destination, "attempts": attempts, "outcomes": seen})
        return listed

    @property
    def child_processes_unobserved(self) -> int:
        """Started children whose network activity is unknown."""
        return max(0, self.child_processes_spawned - self.child_processes_network_observed)

    @property
    def launch_unobserved_reason(self) -> str | None:
        """Why the replay holds no positive evidence that it observed what it
        launched, or ``None`` when it does."""
        if self.launched_program is None:
            return "the launched command was not examined"
        if self.launched_program.problem is not None:
            return self.launched_program.problem
        if not self.root_reported:
            return "the launched process did not report that its observers were installed"
        if self.child_processes_capped:
            return "the child process count was capped, so not every child is accounted for"
        return None

    @property
    def network_observation_coverage(self) -> str:
        if not self.network_observed:
            return COVERAGE_NONE
        if (
            (self.launched_program is not None and self.launch_unobserved_reason)
            or self.child_processes_unobserved
            or self.child_processes_capped
            or not self.child_processes_observed
            or self.network_observation_gaps
            or self.unlisted_native_libraries
            or self.native_libraries_unexamined
        ):
            return COVERAGE_PARTIAL
        return COVERAGE_COMPLETE
    #: ADR-0306 Q7: framework-adapter runs the re-run process made, against the
    #: runs the adapter capsule recorded (``None``: not an adapter capsule).
    adapter_runs_expected: int | None = None
    adapter_runs_observed: int = 0

    @property
    def model_calls_not_servable(self) -> int:
        return sum(
            int(v.get("count", 0)) for v in self.model_calls_not_servable_by_system.values()
        )

    @property
    def queues_fully_consumed(self) -> bool:
        return self.model_calls_unconsumed == 0 and (
            not self.substitute_tools or self.tool_calls_unconsumed == 0
        )

    @property
    def diverged(self) -> bool:
        return bool(self.divergences)

    @property
    def divergence_reason(self) -> str | None:
        if not self.divergences:
            return None
        first = self.divergences[0]
        reason = f"{first.get('kind', 'divergence')}: {first.get('message', '')}".strip()
        more = len(self.divergences) - 1
        if more > 0:
            reason += f" (+{more} more divergence{'s' if more > 1 else ''})"
        return reason

    def tool_result_echo(self) -> dict[str, Any]:
        """The D10 echo check as the result reports it (report-only)."""
        listed = self.echo_mismatches[:MAX_LISTED_DIVERGENCES]
        out: dict[str, Any] = {
            "policy": TOOL_RESULT_ECHO_POLICY,
            "matched": self.echo_matched,
            "mismatched": len(self.echo_mismatches),
            "not_checked": sum(self.echo_not_checked.values()),
            "not_checked_reasons": dict(self.echo_not_checked),
            "mismatches": [dict(m) for m in listed],
        }
        if len(self.echo_mismatches) > len(listed):
            out["mismatches_not_listed"] = len(self.echo_mismatches) - len(listed)
        return out

    @property
    def undeclared_deciding(self) -> bool:
        """Did a tool the capsule holds no result for run live, or may it have?"""
        return any(outcome in DECIDING_OUTCOMES for _, outcome in self.undeclared_tools)

    def as_dict(self) -> dict[str, Any]:
        listed = self.divergences[:MAX_LISTED_DIVERGENCES]
        out: dict[str, Any] = {
            "divergence_policy": self.divergence_policy,
            "interception_surfaces": list(self.interception_surfaces),
            "dispatcher_installed": self.dispatcher_installed,
            "model_calls_recorded": self.model_calls_recorded,
            "model_calls_live": self.model_calls_live,
            "model_calls_unconsumed": self.model_calls_unconsumed,
            "model_errors_replayed": self.model_errors_replayed,
            "tool_calls_recorded": self.tool_calls_recorded,
            "tool_calls_not_interceptable": self.tool_calls_not_interceptable,
            **({"tool_calls_not_interceptable_tools": self.not_interceptable_tools[
                :MAX_LISTED_LIVE_TOOLS]} if self.not_interceptable_tools else {}),
            "tool_calls_unconsumed": self.tool_calls_unconsumed,
            "tool_calls_refused": self.tool_calls_refused,
            "tool_calls_by_surface": {k: dict(v) for k, v in self.tool_calls_by_surface.items()},
            "tool_calls_live_by_tool": [
                {"surface": surface, "tool_name": name, "count": count}
                for (surface, name), count in list(self.tool_calls_live_by_tool.items())[
                    :MAX_LISTED_LIVE_TOOLS
                ]
            ],
            "model_calls_covered": self.model_calls_covered,
            "tool_calls_covered": self.tool_calls_covered,
            "tool_result_echo": self.tool_result_echo(),
            "network_observed": self.network_observed,
            "network_connections_live": self.network_connections_live,
            "network_destinations": self.network_destinations[:MAX_LISTED_NETWORK_DESTINATIONS],
            "network_observation_scope": NETWORK_OBSERVATION_SCOPE,
            "network_call_surface": NETWORK_CALL_SURFACE,
            "launched_process_observed": self.launch_unobserved_reason is None,
            "network_connections_unserved": self.network_connections_unserved,
            "network_destinations_unserved": self.network_destinations_unserved[
                :MAX_LISTED_UNSERVED_DESTINATIONS
            ],
            "unserved_network_policy": policy_for(self.divergence_policy),
            "model_calls_not_servable_by_system": {
                k: {"count": int(v.get("count", 0)), "hosts": list(v.get("hosts") or [])}
                for k, v in self.model_calls_not_servable_by_system.items()
            },
            "child_processes_observed": self.child_processes_observed,
            "child_processes_spawned": self.child_processes_spawned,
            "child_processes_argv0": self.child_processes_argv0[:MAX_LISTED_CHILD_PROCESSES],
            "child_processes_network_observed": self.child_processes_network_observed,
            "child_processes_unobserved": self.child_processes_unobserved,
            "network_connections_live_children": self.network_connections_live_children,
            "network_observation_coverage": self.network_observation_coverage,
            "divergences": listed,
        }
        if self.live_reach:
            out["live_reach"] = self.live_reach[:MAX_LISTED_LIVE_TOOLS]
        if self.network_connect_attempts:
            out["network_connect_outcomes"] = self.connect_outcomes_listed()
        if self.side_requests_unserved:
            out["side_requests_unserved"] = [
                {"method": m, "host": h, "path": p, "status": st, "count": n}
                for (m, h, p, st), n in list(self.side_requests_unserved.items())[
                    :MAX_LISTED_SIDE_REQUESTS
                ]
            ]
            if len(self.side_requests_unserved) > MAX_LISTED_SIDE_REQUESTS:
                out["side_requests_unserved_not_listed"] = (
                    len(self.side_requests_unserved) - MAX_LISTED_SIDE_REQUESTS
                )
        if self.model_calls_blocked:
            out["model_calls_blocked"] = self.model_calls_blocked
        if self.network_connections_capped:
            out["network_connections_capped"] = True
        if self.network_observation_gaps:
            out["network_observation_gaps"] = sorted(self.network_observation_gaps)
        if self.network_name_lookups:
            out["network_name_lookups"] = self.network_name_lookups
        if self.child_processes_capped:
            out["child_processes_capped"] = True
        if self.child_processes_read_only_probes:
            out["child_processes_read_only_probes"] = self.child_processes_read_only_probes
        if self.undeclared_tools:
            listed_tools = list(self.undeclared_tools.items())
            out["tool_calls_undeclared"] = [
                {"tool_name": name, "outcome": outcome, "count": count}
                for (name, outcome), count in listed_tools[:MAX_LISTED_UNDECLARED]
            ]
            if len(listed_tools) > MAX_LISTED_UNDECLARED:
                out["tool_calls_undeclared_not_listed"] = (
                    len(listed_tools) - MAX_LISTED_UNDECLARED
                )
        if len(self.tool_calls_live_by_tool) > MAX_LISTED_LIVE_TOOLS:
            out["tool_calls_live_by_tool_not_listed"] = (
                len(self.tool_calls_live_by_tool) - MAX_LISTED_LIVE_TOOLS
            )
        if self.tool_calls_not_served_by_surface:
            out["tool_calls_not_served_by_surface"] = {
                k: {
                    "count": int(v.get("count", 0)), "tools": list(v.get("tools") or []),
                    **({"reasons": list(v["reasons"])} if v.get("reasons") else {}),
                }
                for k, v in self.tool_calls_not_served_by_surface.items()
            }
        if self.tool_calls_mocked_by_source:
            out["tool_calls_mocked_by_source"] = dict(self.tool_calls_mocked_by_source)
        if self.tool_calls_server_unchecked:
            out["tool_calls_server_unchecked"] = self.tool_calls_server_unchecked
        if self.tool_calls_answer_uncertain:
            out["tool_calls_answer_uncertain"] = self.tool_calls_answer_uncertain
        if self.tool_overrides:
            out["tool_overrides"] = [dict(o) for o in self.tool_overrides]
        if self.adapter_runs_expected is not None:
            out["adapter_runs_expected"] = self.adapter_runs_expected
            out["adapter_runs_observed"] = self.adapter_runs_observed
        if len(self.divergences) > len(listed):
            out["divergences_not_listed"] = len(self.divergences) - len(listed)
        return out


def surfaces_for(substitute_tools: bool) -> list[str]:
    def modes(queue: str) -> str:
        if queue in _HTTP_QUEUES:
            return HTTP_MODEL_CALL_MODES
        if queue in _WIRE_QUEUES:
            return WIRE_MODEL_CALL_MODES
        return URLLIB3_MODEL_CALL_MODES if queue in _URLLIB3_QUEUES else MODEL_CALL_MODES

    surfaces = [f"{name} ({modes(queue)})" for queue, name in MODEL_SURFACES.items()]
    if substitute_tools:
        surfaces.extend(TOOL_SURFACES)
    return surfaces


#: ADR-0306 Q7: the re-run process made more or fewer adapter runs than recorded.
ADAPTER_RUN_COUNT_MISMATCH = "adapter_run_count_mismatch"

#: Divergence kinds counted as a refused/unmatched *tool* call.
_TOOL_DIVERGENCE_KINDS = frozenset({"tool_call_unmatched", "tool_result_not_servable"})

_SURFACE_COUNTERS = (
    "recorded", "available", "mocked", "live", "refused", "unmatched", "covered",
    "unconsumed",
)


#: The events a launched process must itself report before its replay counts as
#: observed.
_ROOT_OBSERVERS = ("installed", "network_observer_installed", "process_observer_installed")


def _count_unserved(report: ReplayContractReport, destination: str, *, child: bool) -> None:
    """One connect attempt past loopback (W0, ``_unserved_network``)."""
    report.network_connections_unserved += 1
    if child:
        report.network_connections_unserved_children += 1
    if destination not in report.network_destinations_unserved:
        report.network_destinations_unserved.append(destination)


def _fold_connect_outcome(ev: dict[str, Any], report: ReplayContractReport) -> None:
    """Count one attempt's outcome under its destination -- never more outcomes
    than the destination has logged attempts: an outcome adds no attempt."""
    destination = f"{ev.get('host')}:{ev.get('port')}"
    attempts = report.network_connect_attempts.get(destination, 0)
    outcomes = report.network_connect_outcomes.get(destination, {})
    if sum(outcomes.values()) >= attempts:
        return
    report.network_connect_outcomes[destination] = outcomes
    outcome = str(ev.get("outcome") or CONNECT_OUTCOME_UNKNOWN)
    outcomes[outcome] = outcomes.get(outcome, 0) + 1


def _fold_observer_started(
    ev: dict[str, Any],
    observed_pids: set[Any],
    fork_instances: set[Any],
    report: ReplayContractReport,
    root_pid: Any,
) -> Any:
    """Count one observed process; return the root's pid.

    A child counts as observed when its parent was observed (it is then one of the
    ``child_processes_spawned`` its parent counted), or when it is an observed
    process that exec'd a Python program which reported in again. A Python
    grandchild behind an unobserved program (``sh -c python ...``) is observed
    itself -- its connections are counted -- but leaves that program unobserved.
    So does an ``unannounced`` child (``multiprocessing`` spawn): no
    ``child_process`` was counted for it, so it sets none off.
    """
    pid, role = ev.get("pid"), ev.get("role")
    if role == "root":
        observed_pids.add(pid)
        return pid if root_pid is None else root_pid
    if (ev.get("ppid") in observed_pids or pid in observed_pids) and not ev.get("unannounced"):
        report.child_processes_network_observed += 1
        if role == "fork":
            fork_instances.add(pid)
        else:
            fork_instances.discard(pid)
    observed_pids.add(pid)
    return root_pid


def summarize(
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    divergence_policy: str,
    substitute_tools: bool,
    adapter_runs_expected: int | None = None,
    launched_program: LaunchedProgram | None = None,
) -> ReplayContractReport:
    """Fold the dispatchers' event log into a :class:`ReplayContractReport`.

    *adapter_runs_expected* (an adapter capsule re-run from its recorded
    process invocation, ADR-0306 Q7): a process that made a different number
    of adapter runs diverged (``adapter_run_count_mismatch``).
    """
    queues = model_queues(model_calls)
    tools = interceptable_tool_calls(tool_calls)
    by_surface: dict[str, dict[str, int]] = {
        surface: dict.fromkeys(_SURFACE_COUNTERS, 0) for surface in TOOL_SURFACES
    }
    for rec in tools:
        counters = by_surface[str(tool_surface(rec))]
        counters["recorded"] += 1
        if not_servable_reason(rec) is None:
            counters["available"] += 1
    consumed_unserved: dict[str, int] = dict.fromkeys(TOOL_SURFACES, 0)
    report = ReplayContractReport(
        divergence_policy=divergence_policy,
        substitute_tools=substitute_tools,
        interception_surfaces=surfaces_for(substitute_tools),
        model_calls_recorded=len(model_calls),
        model_calls_available=sum(len(q) for q in queues.values()),
        tool_calls_recorded=len(tool_calls),
        tool_calls_available=sum(c["available"] for c in by_surface.values()),
        tool_calls_not_interceptable=len(tool_calls) - len(tools),
        not_interceptable_tools=list(dict.fromkeys(
            str(r.get("tool_name") or "?") for r in not_interceptable_tool_calls(tool_calls)
        )),
    )
    undeclared = UndeclaredTools()

    def _surface_of(ev: dict[str, Any]) -> dict[str, int]:
        surface = ev.get("surface") or TOOL_SURFACE_MCP
        return by_surface.setdefault(str(surface), dict.fromkeys(_SURFACE_COUNTERS, 0))

    served: dict[str, int] = dict.fromkeys(queues, 0)
    covered: dict[str, int] = dict.fromkeys(queues, 0)
    serving_pids: set[Any] = set()
    root_pid: Any = None
    root_seen = False
    #: Per observer event, the processes that reported it (the root needs all).
    installed: dict[str, set[Any]] = {name: set() for name in _ROOT_OBSERVERS}
    observed_pids: set[Any] = set()
    fork_instances: set[Any] = set()
    for ev in events:
        kind = ev.get("event")
        if kind in ("tool_mocked", "tool_live", "tool_refused"):
            undeclared.intercepted(
                ev.get("tool_name"),
                mcp=(ev.get("surface") or TOOL_SURFACE_MCP) == TOOL_SURFACE_MCP,
            )
        if kind in installed:
            installed[kind].add(ev.get("pid"))
        if kind == "observer_started" and ev.get("role") == "root":
            root_seen = True
        if kind == "installed":
            report.dispatcher_installed = True
        elif kind == "install_failed":
            report.divergences.append({
                "kind": "dispatcher_install_failed",
                "message": (
                    "the replay dispatcher could not be installed in the replayed "
                    f"process: {ev.get('error', 'unknown error')}"
                ),
            })
        elif kind == "model_served":
            queue = str(ev.get("queue") or ev.get("provider"))
            served[queue] = served.get(queue, 0) + 1
            report.model_calls_mocked += 1
            if ev.get("recorded_error") and ev.get("faithful", True):
                report.model_errors_replayed += 1
            serving_pids.add(ev.get("pid"))
        elif kind == "model_live":
            if ev.get("blocked"):
                report.model_calls_blocked += 1
            else:
                report.model_calls_live += 1
            serving_pids.add(ev.get("pid"))
        elif kind == "model_covered":
            queue = str(ev.get("queue"))
            covered[queue] = covered.get(queue, 0) + 1
            report.model_calls_covered += 1
        elif kind == "tool_covered":
            report.tool_calls_covered += 1
            _surface_of(ev)["covered"] += 1
        elif kind == ASKED_EVENT:
            undeclared.asked(ev)
        elif kind == ANSWERED_EVENT:
            undeclared.answered(ev)
        elif kind == "tool_result_echo":
            outcome = ev.get("outcome")
            if outcome == "matched":
                report.echo_matched += 1
            elif outcome == "mismatched":
                report.echo_mismatches.append({
                    "kind": TOOL_RESULT_ECHO_MISMATCH,
                    "message": (
                        f"tool result {ev.get('tool_call_id')} at {ev.get('surface')} call "
                        f"#{int(ev.get('call_index') or 0) + 1}: "
                        f"{ev.get('reason') or ECHO_DIFFERS} -- the workload's own code "
                        "produced a different tool result than at capture, so the "
                        "answers served after it respond to a different question "
                        "(report-only, ADR-0306 D10)"
                    ),
                    **{
                        k: ev[k]
                        for k in (
                            "tool_call_id", "surface", "call_index", "model_call_id", "reason",
                        )
                        if k in ev
                    },
                })
            else:
                why = str(ev.get("reason") or "not checked")
                report.echo_not_checked[why] = report.echo_not_checked.get(why, 0) + 1
        elif kind == "network_observer_installed":
            report.network_observed = True
        elif kind == NATIVE_TRANSPORT_EVENT:
            transport = ev.get("transport")
            if isinstance(transport, str) and transport in NATIVE_TRANSPORTS:
                report.network_observation_gaps.add(transport)
        elif kind == NATIVE_LIBRARIES_UNEXAMINED_EVENT:
            report.native_libraries_unexamined = True
        elif kind == NATIVE_LIBRARY_EVENT:
            # The name is read from a file the workload can write: keep it one short word.
            # A name that is missing still says that a library was loaded.
            library = ev.get("library")
            report.unlisted_native_libraries.add(
                re.sub(r"[^A-Za-z0-9_.+-]", "_", library[:80])
                if isinstance(library, str) and library else "unknown"
            )
        elif kind == UNOBSERVED_PATH_EVENT:
            path = ev.get("path")
            if isinstance(path, str) and path in UNOBSERVED_PATHS:
                report.network_observation_gaps.add(path)
        elif kind == NAME_LOOKUP_EVENT:
            report.network_name_lookups += 1
        elif kind == LIVE_REACH_EVENT:
            # Read from a file the workload can write: keep it one short string.
            what = ev.get("what")
            if (
                isinstance(what, str)
                and len(report.live_reach) < MAX_LISTED_LIVE_TOOLS
                and what[:120] not in report.live_reach
            ):
                report.live_reach.append(what[:120])
        elif kind == "side_request_unserved":
            side = (
                str(ev.get("method") or ""), str(ev.get("host") or ""),
                str(ev.get("path") or ""),
                ev["status"] if isinstance(ev.get("status"), int) else 0,
            )
            report.side_requests_unserved[side] = report.side_requests_unserved.get(side, 0) + 1
        elif kind == "network_live":
            report.network_connections_live += 1
            child = root_pid is not None and ev.get("pid") != root_pid
            if child:
                report.network_connections_live_children += 1
            destination = f"{ev.get('host')}:{ev.get('port')}"
            if destination not in report.network_destinations:
                report.network_destinations.append(destination)
            if not is_loopback_host(ev.get("host")):
                _count_unserved(report, destination, child=child)
            attempts = report.network_connect_attempts
            attempts[destination] = attempts.get(destination, 0) + 1
        elif kind == "network_connect_outcome":
            _fold_connect_outcome(ev, report)
        elif kind == "network_live_capped":
            report.network_connections_capped = True
        elif kind == UNSERVED_NETWORK_AFTER_CAP_EVENT:
            # Past the per-process cap: not in network_connections_live (capped),
            # but never hidden from the unserved count.
            child = root_pid is not None and ev.get("pid") != root_pid
            _count_unserved(report, f"{ev.get('host')}:{ev.get('port')}", child=child)
        elif kind == "process_observer_installed":
            report.child_processes_observed = True
        elif kind == "observer_started":
            root_pid = _fold_observer_started(ev, observed_pids, fork_instances, report, root_pid)
        elif kind in ("child_process", "child_process_exec", "child_process_probe"):
            if kind == "child_process":
                report.child_processes_spawned += 1
            elif kind == "child_process_probe":
                report.child_processes_read_only_probes += 1
            elif ev.get("pid") in fork_instances:
                # A fork child became another program: no longer observed.
                fork_instances.discard(ev.get("pid"))
                report.child_processes_network_observed -= 1
            name = ev.get("argv0")
            if isinstance(name, str) and name and name not in report.child_processes_argv0:
                report.child_processes_argv0.append(name)
        elif kind == "child_process_capped":
            report.child_processes_capped = True
        elif kind == "adapter_run":
            report.adapter_runs_observed += 1
        elif kind == "tool_mocked":
            report.tool_calls_mocked += 1
            _surface_of(ev)["mocked"] += 1
            if ev.get("server_unchecked"):
                report.tool_calls_server_unchecked += 1
            if ev.get("answer_uncertain"):
                report.tool_calls_answer_uncertain += 1
            source = ev.get("source")
            if isinstance(source, str) and source:
                report.tool_calls_mocked_by_source[source] = (
                    report.tool_calls_mocked_by_source.get(source, 0) + 1
                )
        elif kind == "tool_live":
            report.tool_calls_live += 1
            _surface_of(ev)["live"] += 1
            key = (str(ev.get("surface") or TOOL_SURFACE_MCP), str(ev.get("tool_name") or "?"))
            report.tool_calls_live_by_tool[key] = report.tool_calls_live_by_tool.get(key, 0) + 1
            if ev.get("consumed"):
                # ADR-0306 D8: an honoured `allow: true` re-executes a call
                # whose record it consumed -- requested, so not left over.
                surface = str(ev.get("surface") or TOOL_SURFACE_MCP)
                consumed_unserved[surface] = consumed_unserved.get(surface, 0) + 1
        elif kind == "tool_refused":
            report.tool_calls_refused += 1
            _surface_of(ev)["refused"] += 1
        elif kind == "divergence":
            entry = {k: v for k, v in ev.items() if k not in _NOT_DIVERGENCE_FIELDS}
            report.divergences.append(entry)
            if entry.get("kind") == ReplayUndeclaredToolError.kind:
                undeclared.refused(entry.get("model_call_id"))
            if entry.get("kind") in {
                "model_queue_exhausted",
                "provider_mismatch",
                "order_mismatch",
                "unsupported_surface",
                "malformed_recorded_response",
                "recorded_error_unreconstructable",
                "stream_mismatch",
            }:
                # These two are served, not refused, under the permissive policy.
                served_anyway = entry.get("kind") in {"unsupported_surface", "stream_mismatch"}
                if not served_anyway or divergence_policy == "fail":
                    report.model_calls_unmatched += 1
            elif entry.get("kind") in _TOOL_DIVERGENCE_KINDS:
                report.tool_calls_unmatched += 1
                counters = _surface_of(entry)
                counters["unmatched"] += 1
                if entry.get("consumed"):
                    surface = str(entry.get("surface") or TOOL_SURFACE_MCP)
                    consumed_unserved[surface] = consumed_unserved.get(surface, 0) + 1

    report.undeclared_tools = undeclared.counts()
    report.undeclared_similar = undeclared.similar()

    # A line the replayed process could not write leaves the log short of what it did.
    lost = incomplete_divergence(events)
    if lost is not None:
        report.divergences.append(lost)

    report.launched_program = launched_program
    report.root_reported = root_seen and all(root_pid in pids for pids in installed.values())

    leftovers = {
        p: len(q) - served[p] - covered.get(p, 0)
        for p, q in queues.items()
        if len(q) > served[p] + covered.get(p, 0)
    }
    report.model_calls_unconsumed = sum(leftovers.values())
    if report.model_calls_unconsumed:
        detail = ", ".join(
            f"{p}: {n} of {len(queues[p])} unconsumed" for p, n in sorted(leftovers.items())
        )
        message = f"recorded model responses were never requested by the replay ({detail})"
        if not report.dispatcher_installed:
            message += (
                "; the replay dispatcher was never installed in the replayed process "
                "(is the capsule command a Python interpreter?), so any model call it "
                "made went to the network"
            )
        report.divergences.append(
            {"kind": "model_calls_unconsumed", "message": message, "unconsumed": leftovers}
        )
    if substitute_tools:
        for surface, counters in by_surface.items():
            counters["unconsumed"] = max(
                0,
                counters["recorded"] - counters["mocked"] - counters["covered"]
                - consumed_unserved.get(surface, 0),
            )
        report.tool_calls_unconsumed = sum(c["unconsumed"] for c in by_surface.values())
        report.tool_calls_by_surface = by_surface
        if report.tool_calls_unconsumed:
            leftover = [
                (surface, c["unconsumed"], c["recorded"])
                for surface, c in by_surface.items() if c["unconsumed"]
            ]
            if len(leftover) == 1:
                surface, n, recorded = leftover[0]
                message = (
                    f"{n} of {recorded} recorded {surface} results were never "
                    "requested by the replay"
                )
            else:
                detail = "; ".join(f"{s}: {n} of {r}" for s, n, r in leftover)
                message = (
                    f"{report.tool_calls_unconsumed} of {len(tools)} recorded tool "
                    f"results were never requested by the replay ({detail})"
                )
            report.divergences.append({
                "kind": "tool_calls_unconsumed",
                "message": message,
                "unconsumed": {s: n for s, n, _ in leftover},
            })
    unserved = unserved_network_divergence(
        divergence_policy=divergence_policy,
        connections=report.network_connections_unserved,
        connections_children=report.network_connections_unserved_children,
        destinations=report.network_destinations_unserved,
        lower_bound=(
            report.network_connections_capped
            or report.network_observation_coverage == COVERAGE_PARTIAL
        ),
    )
    if unserved is not None:
        report.divergences.append(unserved)
    report.adapter_runs_expected = adapter_runs_expected
    if (
        adapter_runs_expected is not None
        and report.adapter_runs_observed != adapter_runs_expected
        and not any(d.get("kind") == ADAPTER_RUN_COUNT_MISMATCH for d in report.divergences)
    ):
        report.divergences.append({
            "kind": ADAPTER_RUN_COUNT_MISMATCH,
            "message": (
                f"the replayed process made {report.adapter_runs_observed} framework-"
                f"adapter run(s); the capsule recorded adapter run #{adapter_runs_expected} "
                "of its process, so the replay did not re-run the recorded call"
            ),
            "recorded": adapter_runs_expected,
            "observed": report.adapter_runs_observed,
        })
    if len({p for p in serving_pids if p is not None}) > 1:
        report.divergences.append({
            "kind": "multiple_interpreters",
            "message": (
                f"{len(serving_pids)} Python processes each consumed the model queue "
                "from its start; recorded responses may have been served twice"
            ),
        })
    return report
