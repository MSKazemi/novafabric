from __future__ import annotations

import functools
import importlib
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from novafabric.capture._content_opt_in import opted_in
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import get_current_writer
from novafabric.capture.hooks._fail_open import MODEL_CALLS_STREAM, exception_text, fail_open
from novafabric.capture.hooks._finish_reason import (
    attach_provider_finish_reasons,
    canonical_finish_reason,
)
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, tracked
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
    record_usage,
    request_snapshot,
)
from novafabric.capture.hooks._raw_response import parse_raw_response, parse_raw_response_async
from novafabric.capture.hooks._sdk_errors import (
    SDK_ERROR_EXT,
    describe_sdk_error,
    mark_failed_by,
)
from novafabric.capture.hooks._sdk_streams import (
    API_SURFACE_EXT,
    OPENAI_CHAT_RAW_SURFACE,
    OPENAI_CHAT_SURFACE,
    OPENAI_RESPONSES_RAW_SURFACE,
    OPENAI_RESPONSES_SURFACE,
    REFUSAL_EXT,
    RESPONSE_STATUS_EXT,
    STREAM_ERROR_EVENT_EXT,
    AsyncRecordingStream,
    CaptureBinding,
    OpenAIChatStreamAccumulator,
    OpenAIResponsesStreamAccumulator,
    RecordingStream,
    attach_stream_fragments,
    attach_stream_info,
    is_async_stream,
    is_raw_response_call,
    is_sync_stream,
    note_not_streamed,
    response_status_detail,
    stream_error_event_detail,
)
from novafabric.capture.hooks._tool_call_refs import (
    note_dropped_tool_calls,
    note_other_tool_calls,
    openai_custom_calls,
    openai_legacy_function_call,
    openai_tool_call_refs_with_dropped,
    parse_tool_arguments,
    responses_custom_calls,
)
from novafabric.capture.record_roles import sdk_call_scope, stamp_logical_record
from novafabric.cost.usage_types import usage_from_openai, usage_from_openai_responses

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter


#: The hook name in fail-open warnings and drop accounting.
_HOOK = "openai"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _base_url(resource: Any) -> str:
    """Best-effort base URL of the client behind an openai SDK resource.

    The SDK hook patches ``Completions.create``, so unlike the HTTP-transport
    hooks it never sees a request URL and left ``endpoint`` empty on every
    record. That erases the only field distinguishing an Azure deployment from
    api.openai.com — precisely the claim ``examples/azure-openai`` exists to
    demonstrate. Never raises: capture must not fail because a client object
    has an unexpected shape.
    """
    try:
        return str(getattr(resource._client, "base_url", "") or "")
    except Exception:  # noqa: BLE001
        # An unexpected client shape is recorded with an empty endpoint.
        return ""


#: The SDK methods the hook wraps: (module, class, attribute, surface, async).
#: ``chat`` records the Chat Completions shape; ``responses`` the Responses API
#: (ADR-0304: async and Responses API calls used to be recorded by the wire hook
#: only, with no response, so mocked replay had nothing to serve).
_TARGETS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("openai.resources.chat.completions", "Completions", "create", "chat", False),
    ("openai.resources.chat.completions", "AsyncCompletions", "create", "chat", True),
    ("openai.resources.responses", "Responses", "create", "responses", False),
    ("openai.resources.responses", "AsyncResponses", "create", "responses", True),
)


#: The stream objects the ``.stream()`` helpers hand the workload. Their ``close``
#: closes the HTTP response directly, never the stream they were built on.
_HELPER_STREAMS: tuple[tuple[str, str, bool], ...] = (
    ("openai.lib.streaming.chat", "ChatCompletionStream", False),
    ("openai.lib.streaming.chat", "AsyncChatCompletionStream", True),
    ("openai.lib.streaming.responses", "ResponseStream", False),
    ("openai.lib.streaming.responses", "AsyncResponseStream", True),
)


def _end_recording(helper_stream: Any) -> None:
    """Record what a ``.stream()`` helper delivered before it was closed. No-op
    for a stream already recorded, or one the hook did not open. Never raises."""
    with fail_open(_HOOK, MODEL_CALLS_STREAM):
        raw = getattr(helper_stream, "_raw_stream", None)
        if isinstance(raw, (RecordingStream, AsyncRecordingStream)):
            raw._nf_state.finish(complete=False)


def _closing(original: Any, is_async: bool) -> Any:
    if is_async:

        @functools.wraps(original)
        async def close_async(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            _end_recording(inner_self)
            return await original(inner_self, *args, **kwargs)

        return close_async

    @functools.wraps(original)
    def close(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
        _end_recording(inner_self)
        return original(inner_self, *args, **kwargs)

    return close


#: An identifier only: a header can hold any text.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:\-]{1,128}")


def _request_id(reply: Any) -> str | None:
    """The reply's ``x-request-id``: openai-python keeps it on a parsed reply
    (``_request_id``), and a stream has the HTTP response; ``None`` otherwise."""
    value = getattr(reply, "_request_id", None)
    if value is None:
        headers = getattr(getattr(reply, "response", None), "headers", None)
        value = headers.get("x-request-id") if headers is not None else None
    return value if isinstance(value, str) and _REQUEST_ID.fullmatch(value) else None


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


#: Responses API output items that ask for or report an action, or carry a result the
#: message text does not, and that the record has no place for. Counted like a call
#: that was dropped, so ``nova diff`` does not read two replies as equal over them.
_UNRECORDED_ACTION_ITEMS = frozenset({
    "apply_patch_call", "code_interpreter_call", "computer_call", "image_generation_call",
    "local_shell_call", "mcp_approval_request", "mcp_call", "shell_call",
})


def responses_choice(response: Any) -> tuple[dict[str, Any] | None, int]:
    """The canonical ``Choice`` of a Responses API ``Response`` (ADR-0304).

    Text from ``message`` output items becomes ``message.content``;
    ``function_call`` items become ``message.tool_calls`` with ``id`` = the
    item's ``call_id`` (what the workload echoes back in
    ``function_call_output``). Other item types (reasoning, hosted tools) are
    not represented; the second value counts the nameless calls and the
    :data:`_UNRECORDED_ACTION_ITEMS`. Returns ``(None, 0)`` for a response with no output.
    ``finish_reason`` is ``None`` for the partial fold of a stream that ended
    before its terminal event: the provider delivered no status to map.
    """
    output = _get(response, "output")
    if not isinstance(output, (list, tuple)) or not output:
        return None, 0
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    dropped = 0
    refused = False
    for item in output:
        kind = _get(item, "type")
        if kind == "message":
            for part in _get(item, "content") or []:
                if _get(part, "type") == "output_text":
                    texts.append(str(_get(part, "text") or ""))
                elif _get(part, "type") == "refusal":
                    texts.append(str(_get(part, "refusal") or ""))
                    refused = True
        elif kind in _UNRECORDED_ACTION_ITEMS:
            dropped += 1
        elif kind == "function_call":
            name = _get(item, "name")
            if not isinstance(name, str) or not name:
                dropped += 1
                continue
            calls.append({
                "id": str(_get(item, "call_id") or _get(item, "id") or ""),
                "name": name,
                "arguments": parse_tool_arguments(_get(item, "arguments")),
            })
    reason = _get(_get(response, "incomplete_details"), "reason")
    finish: str | None
    if _get(response, "nf_partial_fold"):
        finish = None
    elif calls:
        finish = "tool_calls"
    elif reason == "max_output_tokens":
        finish = "length"
    elif reason == "content_filter" or refused:
        finish = "content_filter"
    else:
        finish = "stop"
    message: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(texts) if texts else None,
    }
    if calls:
        message["tool_calls"] = calls
    return {"index": 0, "message": message, "finish_reason": finish}, dropped


def _parsed_reply(surface: str, parsed: Any) -> Any:
    """*parsed* when it is a reply of *surface*, else ``None``."""
    field = "output" if surface == "responses" else "choices"
    return parsed if isinstance(_get(parsed, field), list) else None


def _finish_reasons(surface: str, reply: Any) -> list[str]:
    """One finish reason per choice, or none unless every choice delivered one."""
    if surface == "responses":
        choice, _ = responses_choice(reply)
        reasons = [choice["finish_reason"]] if choice else []
    else:
        reasons = [
            canonical_finish_reason("openai", str(getattr(c, "finish_reason", None) or "") or None)
            for c in reply.choices
        ]
    return [r for r in reasons if r is not None] if all(r is not None for r in reasons) else []


def _note_raw_response(
    record: dict[str, Any], surface: str, reply: Any, *, stored: bool
) -> None:
    """Put a ``with_raw_response`` record on its own API surface, which no replay queue
    serves. When the reply was parsed and is not *stored*, add what holds none of its text."""
    extensions = record["extensions"]
    extensions[API_SURFACE_EXT] = (
        OPENAI_RESPONSES_RAW_SURFACE if surface == "responses" else OPENAI_CHAT_RAW_SURFACE
    )
    if reply is None:
        extensions[RESPONSE_NOT_RECORDED_EXT] = (
            "the with_raw_response / with_streaming_response body was not parsed: "
            "streamed, not read, or not a reply"
        )
        return
    if stored:
        return
    extensions[RESPONSE_NOT_RECORDED_EXT] = (
        "the reply of a with_raw_response call is stored only by a run at capture "
        "level forensic"
    )
    record["gen_ai.response.model"] = _get(reply, "model") or record["gen_ai.request.model"]
    if surface == "responses" and _get(reply, "status") == "failed":
        # The provider's code, never its message: that is the reply's own text.
        code = _get(_get(reply, "error"), "code")
        record["status"] = "error"
        record["error"] = {
            "type": str(code or "ResponseFailed"), "message": "the response failed",
            "traceback_ref": None,
        }
    usage = usage_from_openai_responses if surface == "responses" else usage_from_openai
    record_usage(record, usage(_get(reply, "usage")))
    if reasons := _finish_reasons(surface, reply):
        record["gen_ai.response.finish_reasons"] = reasons
    if response_id := _get(reply, "id"):
        record["gen_ai.response.id"] = str(response_id)
    if found := _request_id(reply):
        record["provider_request_id"] = found


class OpenAIHook:
    def __init__(self, writer: "CapsuleWriter", parent_span_id: str) -> None:
        self._writer = writer
        self._parent_span_id = parent_span_id
        #: The sync ``chat.completions.create`` original (kept for callers).
        self._original: Any = None
        self._patched: list[tuple[Any, str, Any]] = []
        #: Set by :meth:`uninstall`: the capture this hook served has ended, so a
        #: stream it opened outside any capture scope records nothing after it.
        self._torn_down = False

    def install(self) -> None:
        for module_name, class_name, attr, surface, is_async in _TARGETS:
            try:
                owner = getattr(importlib.import_module(module_name), class_name)
                original = getattr(owner, attr)
            except (ImportError, AttributeError):
                continue
            setattr(owner, attr, self._wrap(original, surface, is_async))
            self._patched.append((owner, attr, original))
            if (class_name, surface) == ("Completions", "chat"):
                self._original = original
        for module_name, class_name, is_async in _HELPER_STREAMS:
            try:
                owner = getattr(importlib.import_module(module_name), class_name)
                original = owner.close
            except (ImportError, AttributeError):
                continue
            owner.close = _closing(original, is_async)
            self._patched.append((owner, "close", original))

    def _wrap(self, original: Any, surface: str, is_async: bool) -> Any:
        hook_self = self
        if is_async:

            @functools.wraps(original)
            async def patched_async(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                bound = original.__get__(inner_self, type(inner_self))
                if args:  # see the sync wrapper: the SDK gets the call as written
                    return await bound(*args, **kwargs)
                return await hook_self._intercept_async(
                    surface, bound, _base_url(inner_self), kwargs
                )

            return patched_async

        @functools.wraps(original)
        def patched(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            bound = original.__get__(inner_self, type(inner_self))
            if args:
                # The SDK methods are keyword-only, so a positional call is the
                # SDK's to reject. It used to be recorded with the positional
                # arguments silently DROPPED -- a call the SDK refuses succeeded
                # under capture. Pass it through exactly as written, unrecorded.
                return bound(*args, **kwargs)
            return hook_self._intercept_surface(
                surface, bound, _base_url(inner_self), kwargs
            )

        return patched

    def is_live(self) -> bool:
        """False once :meth:`uninstall` has run (see ``CaptureBinding``)."""
        return not self._torn_down

    def uninstall(self) -> None:
        self._torn_down = True
        while self._patched:
            owner, attr, original = self._patched.pop()
            try:
                setattr(owner, attr, original)
            except (AttributeError, TypeError):
                pass
        self._original = None

    def _intercept(self, original_bound: Any, endpoint: str = "", **kwargs: Any) -> Any:
        return self._intercept_surface("chat", original_bound, endpoint, kwargs)

    @tracked(MODEL_CALLS)
    def _intercept_surface(
        self, surface: str, original_bound: Any, endpoint: str, kwargs: dict[str, Any]
    ) -> Any:
        started = _now()
        t0 = time.monotonic()
        # ADR-0305: every wire record written inside the SDK call (one per HTTP
        # attempt, retries included) is transport for this logical call id.
        call_id = new_ulid()
        sent = request_snapshot(kwargs)  # before the caller can change its lists
        try:
            with sdk_call_scope(call_id):
                response = original_bound(**kwargs)
        except BaseException as exc:  # cancelled / Ctrl-C: sent, never answered
            # Fail-open: a failed error record must not replace the SDK's own
            # exception, which re-raises unchanged (same object, no chaining).
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record_error(started, _now(), int((time.monotonic() - t0) * 1000),
                                   sent, exc, endpoint, surface=surface, call_id=call_id)
            raise
        if kwargs.get("stream") is True and is_sync_stream(response):
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                acc = self._accumulator(surface)
                return RecordingStream(
                    response, acc,
                    self._on_stream_done(
                        surface, started, t0, sent, endpoint, call_id, acc,
                        _request_id(response),
                    ),
                    CaptureBinding.capture(self.is_live),
                )
            return response  # the recording wrapper failed: hand back the raw stream
        raw = is_raw_response_call(kwargs)
        reply = parse_raw_response(response, kwargs) if raw else response
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            self._record_for(surface, started, _now(), int((time.monotonic() - t0) * 1000),
                             sent, reply, endpoint, call_id=call_id)
        return response

    @tracked(MODEL_CALLS)
    async def _intercept_async(
        self, surface: str, original_bound: Any, endpoint: str, kwargs: dict[str, Any]
    ) -> Any:
        started = _now()
        t0 = time.monotonic()
        call_id = new_ulid()
        sent = request_snapshot(kwargs)  # before the caller can change its lists
        try:
            with sdk_call_scope(call_id):
                response = await original_bound(**kwargs)
        except BaseException as exc:  # cancelled (CancelledError, a wait_for timeout)
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record_error(started, _now(), int((time.monotonic() - t0) * 1000),
                                   sent, exc, endpoint, surface=surface, call_id=call_id)
            raise
        if kwargs.get("stream") is True and is_async_stream(response):
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                acc = self._accumulator(surface)
                return AsyncRecordingStream(
                    response, acc,
                    self._on_stream_done(
                        surface, started, t0, sent, endpoint, call_id, acc,
                        _request_id(response),
                    ),
                    CaptureBinding.capture(self.is_live),
                )
            return response
        raw = is_raw_response_call(kwargs)
        reply = await parse_raw_response_async(response, kwargs) if raw else response
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            self._record_for(surface, started, _now(), int((time.monotonic() - t0) * 1000),
                             sent, reply, endpoint, call_id=call_id)
        return response

    @staticmethod
    def _accumulator(surface: str) -> Any:
        if surface == "responses":
            return OpenAIResponsesStreamAccumulator()
        return OpenAIChatStreamAccumulator()

    def _on_stream_done(
        self, surface: str, started: str, t0: float, kwargs: dict[str, Any], endpoint: str,
        call_id: str | None = None, accumulator: Any = None, request_id: str | None = None,
    ) -> Any:
        def done(
            response: Any, count: int, first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record_for(
                    surface, started, _now(), int((time.monotonic() - t0) * 1000),
                    kwargs, response, endpoint, stream_info=(count, first_ms, complete),
                    call_id=call_id, stream_error=error,
                    error_event=getattr(accumulator, "error_event", None),
                    accumulator=accumulator,
                    request_id=request_id,
                )

        return done

    def _record_for(
        self, surface: str, started: str, finished: str, duration_ms: int,
        kwargs: dict[str, Any], response: Any, endpoint: str,
        stream_info: tuple[int, int | None, bool] | None = None,
        call_id: str | None = None,
        stream_error: BaseException | None = None,
        error_event: Any = None,
        accumulator: Any = None,
        request_id: str | None = None,
    ) -> None:
        raw, reply = is_raw_response_call(kwargs), None
        if raw:
            # *response* is what the wrapper's own parse() gave, or nothing of use.
            reply = _parsed_reply(surface, response)
            # Its text was never stored before, so only the content opt-in stores it.
            keep = reply is not None and opted_in(get_current_writer(self._writer))
            response = reply if keep else None
        if surface == "responses":
            self._record_responses(started, finished, duration_ms, kwargs, response,
                                   endpoint, stream_info=stream_info, call_id=call_id,
                                   stream_error=stream_error, error_event=error_event,
                                   accumulator=accumulator, request_id=request_id,
                                   raw=raw, reply=reply)
        else:
            self._record(started, finished, duration_ms, kwargs, response, "success",
                         endpoint, stream_info=stream_info, call_id=call_id,
                         stream_error=stream_error, accumulator=accumulator,
                         request_id=request_id, raw=raw, reply=reply)

    def _record_responses(
        self,
        started: str,
        finished: str,
        duration_ms: int,
        kwargs: dict[str, Any],
        response: Any,
        endpoint: str = "",
        *,
        stream_info: tuple[int, int | None, bool] | None = None,
        call_id: str | None = None,
        stream_error: BaseException | None = None,
        error_event: Any = None,
        accumulator: Any = None,
        request_id: str | None = None,
        raw: bool = False,
        reply: Any = None,
    ) -> None:
        choice, dropped = responses_choice(response)
        returned_failed = _get(response, "status") == "failed"
        # A delivered ``error`` event (yielded by the SDK, not raised) also makes
        # the call a failure; the event itself is kept verbatim below.
        failed = returned_failed or error_event is not None
        record = build_record_envelope(
            model_call_id=call_id or new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            status="error" if failed else "success",
        )
        record.update(
            extract_request_attributes(
                kwargs, url=endpoint, gen_ai_system="openai", responses_api=True
            )
        )
        record["gen_ai.response.model"] = (
            _get(response, "model") or record["gen_ai.request.model"]
        )
        record["gen_ai.response.choices"] = [choice] if choice else []
        if choice and choice["finish_reason"] is not None:
            record["gen_ai.response.finish_reasons"] = [choice["finish_reason"]]
        usage = _get(response, "usage")
        record_usage(record, usage_from_openai_responses(usage))
        if returned_failed:
            error = _get(response, "error")
            record["error"] = {
                "type": str(_get(error, "code") or "ResponseFailed"),
                "message": str(_get(error, "message") or "the response failed"),
                "traceback_ref": None,
            }
        elif failed:
            record["error"] = {
                "type": str(_get(error_event, "code") or _get(error_event, "type") or "error"),
                "message": str(_get(error_event, "message") or ""),
                "traceback_ref": None,
            }
        extensions = record.setdefault("extensions", {})
        extensions[API_SURFACE_EXT] = OPENAI_RESPONSES_SURFACE
        event_detail = stream_error_event_detail(error_event)
        if event_detail is not None:
            extensions[STREAM_ERROR_EVENT_EXT] = event_detail
        # Additive (issue #16): the provider's status verbatim, so mocked replay
        # returns a failed/incomplete Response exactly as the SDK returned it.
        status_detail = response_status_detail(response)
        if status_detail is not None:
            extensions[RESPONSE_STATUS_EXT] = status_detail
        note_dropped_tool_calls(record, dropped)
        note_other_tool_calls(record, [[0, call] for call in responses_custom_calls(response)])
        attach_stream_info(record, stream_info)
        note_not_streamed(record, kwargs)
        attach_stream_fragments(record, accumulator)
        if stream_error is not None:
            mark_failed_by(record, stream_error, "openai")
        response_id = _get(response, "id")
        if response_id:
            record["gen_ai.response.id"] = str(response_id)
        if found := request_id or _request_id(response):
            record["provider_request_id"] = found
        if raw:
            _note_raw_response(record, "responses", reply, stored=response is not None)
        stamp_logical_record(record)
        get_current_writer(self._writer).append_model_call(record)

    def _record(
        self,
        started: str,
        finished: str,
        duration_ms: int,
        kwargs: dict[str, Any],
        response: Any,
        status: str,
        endpoint: str = "",
        *,
        stream_info: tuple[int, int | None, bool] | None = None,
        call_id: str | None = None,
        stream_error: BaseException | None = None,
        accumulator: Any = None,
        request_id: str | None = None,
        raw: bool = False,
        reply: Any = None,
    ) -> None:
        choices: list[dict[str, Any]] = []
        finish_reasons: list[str | None] = []
        raw_finish_reasons: list[str] = []
        refusals: list[list[Any]] = []
        other_calls: list[list[Any]] = []
        dropped = 0
        for c in getattr(response, "choices", []):
            msg = c.message
            # None when the provider delivered no finish reason (a stream
            # abandoned, failed or ended before it): recorded as null.
            delivered = getattr(c, "finish_reason", None)
            raw_finish = str(delivered) if delivered else None
            choice: dict[str, Any] = {
                "index": c.index,
                "message": {
                    "role": getattr(msg, "role", "assistant"),
                    "content": getattr(msg, "content", None),
                },
                "finish_reason": canonical_finish_reason("openai", raw_finish),
            }
            # Additive: the assistant's tool-call requests, so mocked replay can
            # serve them back (absent on a text-only turn).
            tool_calls, n_dropped = openai_tool_call_refs_with_dropped(msg)
            dropped += n_dropped
            if tool_calls:
                choice["message"]["tool_calls"] = tool_calls
            refusal = getattr(msg, "refusal", None)
            if isinstance(refusal, str) and refusal:
                refusals.append([c.index, refusal])
            other_calls.extend(
                [c.index, call]
                for call in (*openai_custom_calls(msg), *openai_legacy_function_call(msg))
            )
            choices.append(choice)
            finish_reasons.append(choice["finish_reason"])
            if raw_finish is not None:
                raw_finish_reasons.append(raw_finish)
        usage = getattr(response, "usage", None)
        record = build_record_envelope(
            model_call_id=call_id or new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            status=status,
        )
        # Request-side semconv fields (temperature, max_tokens, top_p, seed, ...).
        record.update(
            extract_request_attributes(kwargs, url=endpoint, gen_ai_system="openai")
        )
        # Response-side fields the SDK lets us populate richly.
        record["gen_ai.response.model"] = getattr(response, "model", record["gen_ai.request.model"])
        record["gen_ai.response.choices"] = choices
        # ADR-0132: the counts the provider reported, verbatim, and only those.
        record_usage(record, usage_from_openai(usage))
        # One finish reason per choice, so written only when every choice
        # delivered one (the attribute is optional in OTel GenAI).
        delivered_reasons = [f for f in finish_reasons if f is not None]
        if finish_reasons and len(delivered_reasons) == len(finish_reasons):
            record["gen_ai.response.finish_reasons"] = delivered_reasons
            attach_provider_finish_reasons(record, raw_finish_reasons, delivered_reasons)
        record.setdefault("extensions", {})[API_SURFACE_EXT] = OPENAI_CHAT_SURFACE
        if refusals:
            record["extensions"][REFUSAL_EXT] = refusals
        note_other_tool_calls(record, other_calls)
        note_dropped_tool_calls(record, dropped)
        attach_stream_info(record, stream_info)
        note_not_streamed(record, kwargs)
        attach_stream_fragments(record, accumulator)
        if stream_error is not None:
            mark_failed_by(record, stream_error, "openai")
        response_id = getattr(response, "id", None)
        if response_id:
            record["gen_ai.response.id"] = str(response_id)
        if found := request_id or _request_id(response):
            record["provider_request_id"] = found
        if raw:
            _note_raw_response(record, "chat", reply, stored=response is not None)
        stamp_logical_record(record)
        get_current_writer(self._writer).append_model_call(record)

    def _record_error(
        self,
        started: str,
        finished: str,
        duration_ms: int,
        kwargs: dict[str, Any],
        exc: BaseException,
        endpoint: str = "",
        *,
        surface: str = "chat",
        call_id: str | None = None,
    ) -> None:
        record = build_record_envelope(
            model_call_id=call_id or new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            status="error",
        )
        record.update(
            extract_request_attributes(
                kwargs, url=endpoint, gen_ai_system="openai",
                responses_api=surface == "responses",
            )
        )
        record["error"] = {
            "type": type(exc).__name__, "message": exception_text(exc), "traceback_ref": None,
        }
        extensions = record.setdefault("extensions", {})
        extensions[API_SURFACE_EXT] = (
            OPENAI_RESPONSES_SURFACE if surface == "responses" else OPENAI_CHAT_SURFACE
        )
        # Additive: what mocked replay needs to raise the same exception again.
        extensions[SDK_ERROR_EXT] = describe_sdk_error(exc, "openai")
        stamp_logical_record(record)
        get_current_writer(self._writer).append_model_call(record)
