"""MCP (Model Context Protocol) capture hook.

Wraps `mcp.client.session.ClientSession.call_tool` to record every tool
invocation as a `tool-calls.jsonl` entry with `transport=mcp` and a synthesized
JSON-RPC envelope. Mirrors the OpenAI/Anthropic hook pattern (graceful no-op
if the `mcp` SDK is not installed).

Design (per ADR-0015): client-wrapper is the primary capture position. Envelope
fields are built from the boundary inputs (`name`, `arguments`); fully-verbatim
wire capture is the proxy path's job and lives outside this hook.

``list_tools`` is wrapped too, only to digest the definitions it returns: each call
record names the one its tool had when the call was sent (``capture/_mcp_offer``).

Fail-open (ADR-0021): the hooked `call_tool` returns — or raises — exactly what
the un-hooked call would have. A failure to build or persist the record is
never raised into the workload; it is counted (`MCPHook.dropped_records`, and
on the active capture recorder via `EventRecorder.note_drop`) and logged once
as a structured warning. Under `nova capture` the hook runs in the workload's
child process; that process hands its recorder's counts to the orchestrator at
exit (`capture/workload_health.py`, M14), so they reach `capture-health.json`.
"""
from __future__ import annotations

import asyncio
import functools
import itertools
import json
import logging
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from novafabric.capture._jsonable import json_default
from novafabric.capture._locks import CaptureLock
from novafabric.capture._mcp_offer import (
    UNKNOWN_DEFINITION,
    ToolOffers,
    describes_session,
    identity_text,
    server_identity,
)
from novafabric.capture._tool_codec import (
    MCP_TOOL_DEFINITION_EXT,
    MCP_UNKNOWN_RESULT_TYPE,
    UNKNOWN_RESULT_TYPE_REASON,
)
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import get_current_recorder, get_current_writer
from novafabric.capture.hooks._fail_open import exception_text
from novafabric.capture.hooks._lifecycle import TOOL_CALLS, tracked
from novafabric.capture.secrets import cut_after_redaction
from novafabric.mcp.exchanges import (
    INPUT_REQUIRED_RESULT_TYPE,
    WITHHELD_TEXT,
    ExchangeTracker,
    omit_typed_values,
)

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter

logger = logging.getLogger(__name__)

#: The capsule stream an MCP tool-call record is written to.
_STREAM = "tool-calls.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _serialize_response(response: Any) -> dict[str, Any]:
    """JSON form of an MCP ``CallToolResult``.

    The SDK's result model is dumped the way it travels on the wire, so the
    record holds what ``nova mcp-proxy`` records, ``structuredContent``
    included, and replay can serve it back. Anything else (no SDK model, or a
    value that cannot be dumped) keeps only ``content`` and ``isError``.
    """
    if isinstance(response, BaseModel):
        try:
            return response.model_dump(mode="json", by_alias=True, exclude_none=True)
        except Exception as exc:  # noqa: BLE001 -- fall back to the partial form
            logger.warning(
                "capture: MCP result could not be serialized whole (%s); "
                "recording content and isError only",
                type(exc).__name__,
                extra={"nova_event": "capture.mcp_result_partial",
                       "error_type": type(exc).__name__},
            )
    out: dict[str, Any] = {}
    content_items = getattr(response, "content", None)
    if isinstance(content_items, list):
        out["content"] = []
        for item in content_items:
            entry: dict[str, Any] = {"type": getattr(item, "type", "text")}
            text = getattr(item, "text", None)
            if text is not None:
                entry["text"] = text
            data = getattr(item, "data", None)
            if data is not None:
                entry["data"] = data
            out["content"].append(entry)
    # ``isError`` in the 1.x SDK, ``is_error`` in 2.x.
    is_error = getattr(response, "isError", getattr(response, "is_error", None))
    if is_error is not None:
        out["isError"] = bool(is_error)
    return out



def _note_identity(session: Any, result: Any) -> None:
    """Remember on *session* the name and version a wire-form *result* gives, if the
    session takes attributes; the record of the call holds them either way."""
    name, version = server_identity(result)
    # A call's result may name a server behind the one the session talks to. Replay
    # cannot see that name, so it is kept apart and does not replace the session's.
    prefix = "_nova_server_" if describes_session(result) else "_nova_answered_server_"
    try:
        if name is not None:
            setattr(session, f"{prefix}name", name)
        if version is not None:
            setattr(session, f"{prefix}version", version)
    except Exception:  # noqa: BLE001 -- the listing or call is still recorded
        logger.debug("capture: the MCP session takes no attribute; identity not kept")


def _offers(session: Any) -> ToolOffers | None:
    """The offers seen on *session*; ``None`` for one that takes no attribute."""
    try:
        held = getattr(session, "_nova_tool_offers", None)
        if not isinstance(held, ToolOffers):
            held = session._nova_tool_offers = ToolOffers()
        return held
    except Exception:  # noqa: BLE001 -- the workload's request goes out regardless
        return None


def _note_offer(session: Any, offers: ToolOffers, ticket: int, result: Any) -> None:
    """Remember the definitions in a ``list_tools`` *result*, fail-open.

    Dumped with the fields the server sent only (``exclude_unset``), so the optional
    ones the SDK model adds do not make this differ from what the proxy digests.
    """
    wire: Any = None
    try:
        if isinstance(result, BaseModel):
            wire = result.model_dump(mode="json", by_alias=True, exclude_unset=True)
            _note_identity(session, wire)
    except Exception as exc:  # noqa: BLE001 -- the workload gets its listing regardless
        logger.warning(
            "capture: the MCP tool definitions could not be read (%s)",
            type(exc).__name__,
            extra={"nova_event": "capture.mcp_tool_offer_unreadable",
                   "error_type": type(exc).__name__},
        )
    offers.note(ticket, wire)


def _is_first_page(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
    """Whether a ``list_tools`` call asks for the start of the list: it gives no cursor,
    neither itself nor in the SDK's ``params``."""
    asked = [*args, kwargs.get("cursor"), kwargs.get("params")]
    return all(
        value is None
        or (not isinstance(value, str) and getattr(value, "cursor", None) is None)
        for value in asked
    )


#: ``error.type`` of a tool call the MCP server answered with ``isError: true``.
MCP_TOOL_ERROR = "McpToolError"

#: ``error.type`` of a ``tools/call`` round the server answered ``input_required``.
MCP_INPUT_REQUIRED = "McpInputRequired"

#: The ``resultType`` of that answer (MCP 2026-07-28, Multi Round-Trip Requests).
MCP_INPUT_REQUIRED_RESULT_TYPE = INPUT_REQUIRED_RESULT_TYPE

#: ``error.type`` of a ``tools/call`` the server answered with a task handle.
MCP_TASK_CREATED = "McpTaskCreated"

#: The ``resultType`` of that answer, reserved by the MCP Tasks extension
#: (https://tasks.extensions.modelcontextprotocol.io/specification/2026-07-28/tasks).
MCP_TASK_RESULT_TYPE = "task"

#: Every ``resultType`` that is known. An absent one means ``complete``.
_KNOWN_RESULT_TYPES = ("complete", INPUT_REQUIRED_RESULT_TYPE, MCP_TASK_RESULT_TYPE)

#: ``call_tool`` keyword to the ``tools/call`` parameter it becomes on a retry.
_RETRY_PARAMS = (("input_responses", "inputResponses"), ("request_state", "requestState"))


def _cancel_at_next_await(cancelled: asyncio.CancelledError) -> bool:
    """Put off a cancellation caught after the answer arrived, so it can be returned.

    The task is cancelled at its next await, as if the request had come just after the
    call. False where that cannot be done cleanly: before Python 3.13 ``uncancel()``
    does not withdraw a pending request, so a ``timeout`` block left with no further
    await would leak it into the code after the block.
    """
    task = asyncio.current_task()
    if sys.version_info < (3, 13) or task is None or not task.cancelling():
        return False
    task.uncancel()
    task.cancel(*cancelled.args)
    return True


def _retry_params(kwargs: dict[str, Any]) -> dict[str, Any]:
    """The ``inputResponses`` and ``requestState`` a retrying ``call_tool`` sends,
    in wire form. One that cannot be serialized is left out, never the record."""
    params: dict[str, Any] = {}
    for keyword, name in _RETRY_PARAMS:
        value = kwargs.get(keyword)
        if value is None:
            continue
        try:
            if isinstance(value, dict):
                value = {
                    key: item.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if isinstance(item, BaseModel) else item
                    for key, item in value.items()
                }
            params[name] = json.loads(json.dumps(value, default=json_default))
        except Exception as exc:  # noqa: BLE001 -- the call is still recorded
            logger.warning(
                "capture: MCP %s could not be serialized (%s); left out of the record",
                name,
                type(exc).__name__,
                extra={"nova_event": "capture.mcp_retry_param_dropped",
                       "error_type": type(exc).__name__},
            )
    return params


def mcp_tool_error(result: Any) -> dict[str, Any] | None:
    """The ``error`` block for a ``tools/call`` result that is not a success.

    A ``resultType`` that is present but not known to NovaFabric (another string, or
    not a string at all) says nothing about the outcome, whatever else the answer
    holds. Its message is fixed text: the value is the server's and stays in the
    recorded result only.

    MCP reports the other cases in the result, not as a JSON-RPC error. ``isError:
    true`` is a failed call (review capture-runners-22); the message is the
    result's text content. ``resultType: "input_required"`` means the tool has
    not completed: the client retries with the input asked for, and that retry is
    recorded on its own. ``status`` has no value for an unfinished call, so it is
    ``error`` under its own type. The message is fixed text: what the server asks
    for is content, and stays in the recorded result, which is kept in every case.
    ``resultType: "task"`` (the Tasks extension) is a handle for work whose result
    is fetched with other requests, so it is unfinished here in the same way,
    whatever ``status`` the handle starts with.
    """
    if not isinstance(result, dict):
        return None
    if "resultType" in result and result["resultType"] not in _KNOWN_RESULT_TYPES:
        return {
            "type": MCP_UNKNOWN_RESULT_TYPE,
            "message": UNKNOWN_RESULT_TYPE_REASON,
            "traceback_ref": None,
        }
    if result.get("isError") is True:
        texts = [
            item["text"] for item in result.get("content") or []
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return {
            "type": MCP_TOOL_ERROR, "message": cut_after_redaction(" ".join(texts), 2000),
            "traceback_ref": None,
        }
    if result.get("resultType") == MCP_INPUT_REQUIRED_RESULT_TYPE:
        return {
            "type": MCP_INPUT_REQUIRED,
            "message": "the server answered input_required: the tool did not complete "
                       "on this request",
            "traceback_ref": None,
        }
    if result.get("resultType") == MCP_TASK_RESULT_TYPE:
        return {
            "type": MCP_TASK_CREATED,
            "message": "the server answered with a task handle: this answer does not "
                       "hold the result of the tool",
            "traceback_ref": None,
        }
    return None


#: Which connection a call was made on: 1 for the first ``ClientSession`` the process
#: made. Replay numbers its sessions the same way, so two servers of one name, or of
#: none, are not taken for each other.
MCP_SESSION_EXT = "io.novafabric.mcp_session"
_SESSION_ATTR = "_nova_session_ordinal"


def numbered_init(original: Any) -> Any:
    """A ``ClientSession.__init__`` that numbers the sessions in the order they are made."""
    ordinals = itertools.count(1)

    @functools.wraps(original)
    def numbered(inner_self: Any, *args: Any, **kwargs: Any) -> None:
        original(inner_self, *args, **kwargs)
        try:
            setattr(inner_self, _SESSION_ATTR, next(ordinals))
        except Exception:  # noqa: BLE001 -- the session works without a number
            logger.debug("capture: the MCP session takes no attribute; not numbered")

    return numbered


def session_ordinal(session: Any) -> int | None:
    """The number :func:`numbered_init` gave *session*, or ``None``."""
    ordinal = getattr(session, _SESSION_ATTR, None)
    return ordinal if type(ordinal) is int else None


class MCPHook:
    def __init__(self, writer: "CapsuleWriter", parent_span_id: str) -> None:
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._original_call_tool: Any = None
        self._original_initialize: Any = None
        self._original_list_tools: Any = None
        self._original_init: Any = None
        self._patched_class: Any = None
        #: Tool-call records this hook could not persist (fail-open loss count).
        self.dropped_records = 0
        #: Links an input_required answer to its retry; not thread-safe by itself.
        self._exchanges = ExchangeTracker()
        self._exchanges_lock = CaptureLock()

    def install(self) -> None:
        try:
            import mcp.client.session as _mod
            target = getattr(_mod, "ClientSession", None)
            if target is None:
                return
            self._patched_class = target
            self._original_call_tool = target.call_tool
            # initialize() may not exist on stub/fake classes — guard with getattr.
            self._original_initialize = getattr(target, "initialize", None)
            hook_self = self
            original_call_tool = self._original_call_tool
            original_initialize = self._original_initialize
            original_list_tools = getattr(target, "list_tools", None)
            self._original_list_tools = original_list_tools

            # Only a class's own ``__init__``: putting back an inherited one would
            # leave it defined on the class.
            self._original_init = vars(target).get("__init__")
            if self._original_init is not None:
                target.__init__ = numbered_init(self._original_init)

            if original_initialize is not None:
                @functools.wraps(original_initialize)
                async def patched_initialize(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                    result = await original_initialize(inner_self, *args, **kwargs)
                    try:
                        server_info = getattr(result, "serverInfo", None)
                        if server_info is not None:
                            name = identity_text(getattr(server_info, "name", None))
                            version = identity_text(getattr(server_info, "version", None))
                            if name is not None:
                                inner_self._nova_server_name = name
                            if version is not None:
                                inner_self._nova_server_version = version
                    except Exception:  # noqa: BLE001
                        # Server name and version are optional on the record.
                        pass
                    return result

                target.initialize = patched_initialize

            if original_list_tools is not None:
                @functools.wraps(original_list_tools)
                async def patched_list_tools(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                    offers = _offers(inner_self)
                    ticket = (
                        offers.ask(first=_is_first_page(args, kwargs))
                        if offers is not None else 0
                    )
                    result = await original_list_tools(inner_self, *args, **kwargs)
                    if offers is not None:
                        _note_offer(inner_self, offers, ticket, result)
                    return result

                target.list_tools = patched_list_tools

            @functools.wraps(original_call_tool)
            @tracked(TOOL_CALLS)
            async def patched_call_tool(
                inner_self: Any,
                name: str,
                arguments: dict[str, Any] | None = None,
                *args: Any,
                **kwargs: Any,
            ) -> Any:
                started = _now()
                t0 = time.monotonic()
                request_id = new_ulid()
                retry_params = _retry_params(kwargs)
                # Now, not when it is recorded: a later listing does not describe it.
                offers = _offers(inner_self)
                ticket = offers.ticket() if offers is not None else 0
                if offers is not None:
                    offers.prepare(name, before=ticket)
                # Only the tool call itself sits inside this try: an exception
                # here is the user's, recorded and re-raised unchanged. Recording
                # runs outside it and is fail-open (_record_safely), so a writer
                # failure can neither replace the result nor the user's error.
                try:
                    response = await original_call_tool(
                        inner_self, name, arguments, *args, **kwargs
                    )
                except BaseException as exc:
                    # BaseException: a call cancelled by a timeout or a cancel
                    # scope (CancelledError) was still sent and may have acted.
                    duration_ms = int((time.monotonic() - t0) * 1000)
                    definition = UNKNOWN_DEFINITION
                    try:
                        # A cancelled call is not held up any further.
                        if offers is not None:
                            definition = (
                                await offers.digest_async(name, before=ticket)
                                if isinstance(exc, Exception)
                                else offers.digest(name, before=ticket, wait_s=0.0)
                            )
                    finally:
                        # Also when the wait is cancelled: the call was made.
                        hook_self._record_safely(
                            name,
                            hook_self._record_error,
                            inner_self=inner_self,
                            name=name,
                            arguments=arguments,
                            exc=exc,
                            retry_params=retry_params,
                            definition=definition,
                            request_id=request_id,
                            started=started,
                            finished=_now(),
                            duration_ms=duration_ms,
                        )
                    raise
                duration_ms = int((time.monotonic() - t0) * 1000)
                definition = UNKNOWN_DEFINITION
                try:
                    if offers is not None:
                        try:
                            definition = await offers.digest_async(name, before=ticket)
                        except asyncio.CancelledError as cancelled:
                            # The answer is here and only capture is still waiting.
                            if not _cancel_at_next_await(cancelled):
                                raise
                            definition = offers.digest(name, before=ticket, wait_s=0.0)
                finally:
                    hook_self._record_safely(
                        name,
                        hook_self._record_success,
                        inner_self=inner_self,
                        name=name,
                        arguments=arguments,
                        response=response,
                        retry_params=retry_params,
                        definition=definition,
                        request_id=request_id,
                        started=started,
                        finished=_now(),
                        duration_ms=duration_ms,
                    )
                return response

            target.call_tool = patched_call_tool
        except (ImportError, AttributeError):
            pass

    def uninstall(self) -> None:
        if self._patched_class is None:
            self._original_call_tool = None
            self._original_initialize = None
            self._original_list_tools = None
            self._original_init = None
            return
        try:
            if self._original_call_tool is not None:
                self._patched_class.call_tool = self._original_call_tool
            if self._original_initialize is not None:
                self._patched_class.initialize = self._original_initialize
            if self._original_list_tools is not None:
                self._patched_class.list_tools = self._original_list_tools
            if self._original_init is not None:
                self._patched_class.__init__ = self._original_init
        finally:
            self._patched_class = None
            self._original_call_tool = None
            self._original_initialize = None
            self._original_list_tools = None
            self._original_init = None

    def _record_safely(
        self, tool_name: str, record: Callable[..., None], **fields: Any
    ) -> None:
        """Run one ``_record_*`` call fail-open (ADR-0021: never block the workload).

        Building or persisting the record may fail — a full disk, a removed
        capsule directory, a response object whose attributes raise. The loss
        is counted on :attr:`dropped_records` and on the active capture
        recorder (``EventRecorder.note_drop``); the first loss per hook logs one
        structured warning carrying the exception *type* only (its message may
        echo payload). Never raises ``Exception``.
        """
        try:
            record(**fields)
        except Exception as exc:  # noqa: BLE001 — fail-open is the invariant
            self._note_record_dropped(tool_name, exc)

    def _note_record_dropped(self, tool_name: str, exc: Exception) -> None:
        try:
            self.dropped_records += 1
            recorder = get_current_recorder()
            if recorder is not None:
                recorder.note_drop(_STREAM)
            if self.dropped_records == 1:
                logger.warning(
                    "capture fail-open: MCP tool-call record dropped "
                    "(tool %s, %s); the call's result or exception reached the "
                    "workload unchanged. "
                    "Further drops by this hook are counted, not logged.",
                    tool_name,
                    type(exc).__name__,
                    extra={
                        "nova_event": "capture.record_dropped",
                        "hook": "mcp",
                        "stream": _STREAM,
                        "tool_name": tool_name,
                        "error_type": type(exc).__name__,
                    },
                )
        except Exception:  # noqa: BLE001 — pragma: no cover, last-resort guard
            pass

    def _build_envelope(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        request_id: str,
        retry_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}, **(retry_params or {})},
        }

    def _record_exchange_legs(
        self, tool_name: str, request: dict[str, Any], response: dict[str, Any] | None
    ) -> None:
        """Append the elicitation records of one ``tools/call``, fail-open."""
        answer = response.get("result") if response is not None else None
        asks = (
            isinstance(answer, dict)
            and answer.get("resultType") == INPUT_REQUIRED_RESULT_TYPE
        )
        if not (asks or {"inputResponses", "requestState"} & request["params"].keys()):
            return  # an ordinary call: nothing to link, so its arguments are not read
        try:
            wire = json.loads(json.dumps(request, default=json_default))
            with self._exchanges_lock as held:
                if not held:
                    raise TimeoutError("the MCP exchange lock was not free in time")
                legs = self._exchanges.observe_all(wire, direction="client_to_server")
                if response is not None:
                    legs += self._exchanges.observe_all(
                        response, direction="server_to_client"
                    )
            writer = get_current_writer(self._writer)
            for leg in legs:
                writer.append_tool_call(leg)
        except Exception as exc:  # noqa: BLE001 — fail-open is the invariant
            self._note_record_dropped(tool_name, exc)

    def _build_response_envelope(
        self, request_id: str, response: Any
    ) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": _serialize_response(response),
        }

    @staticmethod
    def _server_attr(inner_self: Any, attr: str, fallback: str) -> str:
        # Prefer attributes stored by patched initialize() (e.g. _nova_server_name).
        nova_val = getattr(inner_self, f"_nova_{attr}", None)
        if isinstance(nova_val, str) and nova_val:
            return nova_val
        # An ``mcp`` 2.x session holds the identity itself, handshake or not.
        held = getattr(
            getattr(inner_self, "server_info", None), attr.removeprefix("server_"), None
        )
        return (
            identity_text(held)
            or identity_text(getattr(inner_self, attr, None))
            or fallback
        )

    @classmethod
    def _identity(cls, inner_self: Any, attr: str, said: str | None = None) -> str:
        """The server *attr* a record holds: the session's, which replay compares
        with; else what this answer *said*; else what an earlier one did."""
        held = cls._server_attr(inner_self, attr, "")
        earlier = getattr(inner_self, f"_nova_answered_{attr}", None)
        return held or said or (earlier if isinstance(earlier, str) else None) or "unknown"

    def _base_record(
        self,
        *,
        inner_self: Any,
        name: str,
        arguments: dict[str, Any] | None,
        started: str,
        finished: str,
        duration_ms: int,
        definition: str,
    ) -> dict[str, Any]:
        return {
            "schema_version": "0.1.0",
            "tool_call_id": new_ulid(),
            "parent_span_id": self._parent_span_id,
            "started_at": started,
            "finished_at": finished,
            "duration_ms": duration_ms,
            "tool_name": name,
            # MCP gives a tool no version: the definition digest below identifies it.
            "tool_version": "unknown",
            "tool_provider": f"mcp://{self._identity(inner_self, 'server_name')}",
            "transport": "mcp",
            "mutates": False,
            "mutation_class": "unknown",
            "arguments": arguments or {},
            "arguments_schema_ref": None,
            "result": None,
            "result_schema_ref": None,
            "status": "success",
            "agent_call_id": None,
            "extensions": {
                MCP_TOOL_DEFINITION_EXT: definition,
                **(
                    {MCP_SESSION_EXT: ordinal}
                    if (ordinal := session_ordinal(inner_self)) is not None
                    else {}
                ),
            },
        }

    def _record_success(
        self,
        *,
        inner_self: Any,
        name: str,
        arguments: dict[str, Any] | None,
        response: Any,
        request_id: str,
        started: str,
        finished: str,
        duration_ms: int,
        retry_params: dict[str, Any] | None = None,
        definition: str = UNKNOWN_DEFINITION,
    ) -> None:
        result_obj = _serialize_response(response)
        # From the answer too: a session that takes no attribute does not hold it.
        said_name, said_version = server_identity(result_obj)
        server_name = self._identity(inner_self, "server_name", said_name)
        server_version = self._identity(inner_self, "server_version", said_version)
        _note_identity(inner_self, result_obj)
        record = self._base_record(
            inner_self=inner_self,
            name=name,
            arguments=arguments,
            started=started,
            finished=finished,
            duration_ms=duration_ms,
            definition=definition,
        )
        record["result"] = result_obj if result_obj else None
        tool_error = mcp_tool_error(result_obj)
        if tool_error is not None:
            record["status"] = "error"
            record["error"] = tool_error
        envelope = self._build_envelope(name, arguments, request_id, retry_params)
        response_envelope = self._build_response_envelope(request_id, response)
        self._record_exchange_legs(name, envelope, response_envelope)
        record["tool_provider"] = f"mcp://{server_name}"
        record["mcp"] = {
            "server_name": server_name,
            "server_version": server_version,
            "method": "tools/call",
            "request_id": request_id,
            "envelope": omit_typed_values(envelope),
            "response_envelope": response_envelope,
        }
        get_current_writer(self._writer).append_tool_call(record)

    def _record_error(
        self,
        *,
        inner_self: Any,
        name: str,
        arguments: dict[str, Any] | None,
        exc: BaseException,
        request_id: str,
        started: str,
        finished: str,
        duration_ms: int,
        retry_params: dict[str, Any] | None = None,
        definition: str = UNKNOWN_DEFINITION,
    ) -> None:
        record = self._base_record(
            inner_self=inner_self,
            name=name,
            arguments=arguments,
            started=started,
            finished=finished,
            duration_ms=duration_ms,
            definition=definition,
        )
        envelope = self._build_envelope(name, arguments, request_id, retry_params)
        stored = omit_typed_values(envelope)
        message = exception_text(exc)
        if message and stored != envelope:
            # An error can quote what was sent, in forms no search would find.
            message = WITHHELD_TEXT
        record["status"] = "error"
        record["error"] = {
            "type": type(exc).__name__,
            "message": message or (
                "" if isinstance(exc, Exception)
                else "the call was interrupted before a response arrived"
            ),
            "traceback_ref": None,
        }
        self._record_exchange_legs(name, envelope, None)
        record["mcp"] = {
            "server_name": self._identity(inner_self, "server_name"),
            "server_version": self._identity(inner_self, "server_version"),
            "method": "tools/call",
            "request_id": request_id,
            "envelope": stored,
            "response_envelope": None,
        }
        get_current_writer(self._writer).append_tool_call(record)
