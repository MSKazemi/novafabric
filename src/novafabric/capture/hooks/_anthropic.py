from __future__ import annotations

import functools
import inspect
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import get_current_writer
from novafabric.capture.hooks._fail_open import MODEL_CALLS_STREAM, exception_text, fail_open
from novafabric.capture.hooks._finish_reason import (
    attach_provider_finish_reasons,
    canonical_finish_reason,
)
from novafabric.capture.hooks._httpx import _buffered_content
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, tracked
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
)
from novafabric.capture.hooks._reply_blocks import keep_reply_blocks
from novafabric.capture.hooks._sdk_errors import (
    SDK_ERROR_EXT,
    describe_sdk_error,
    mark_failed_by,
)
from novafabric.capture.hooks._sdk_streams import (
    ANTHROPIC_MESSAGES_SURFACE,
    ANTHROPIC_RAW_SURFACE,
    ANTHROPIC_STREAM_HELPER,
    API_SURFACE_EXT,
    SDK_HELPER_EXT,
    AnthropicStreamAccumulator,
    AsyncRecordingStream,
    CaptureBinding,
    RecordingStream,
    attach_stream_fragments,
    attach_stream_info,
    is_async_stream,
    is_raw_response_call,
    is_sync_stream,
    note_not_streamed,
)
from novafabric.capture.hooks._tool_call_refs import (
    anthropic_tool_call_refs_with_dropped,
    note_dropped_tool_calls,
)
from novafabric.capture.hooks._wire_body import unserved_sdk_call
from novafabric.capture.record_roles import sdk_call_scope, stamp_logical_record
from novafabric.capture.run_settings import run_settings
from novafabric.cost.usage_types import usage_from_anthropic
from novafabric.policies.capture_level import CaptureLevel

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter


#: The hook name in fail-open warnings and drop accounting.
_HOOK = "anthropic"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_raw(wrapper: Any, kwargs: dict[str, Any]) -> Any:
    """``parse()`` of a ``with_raw_response`` wrapper whose body the SDK has already
    read (an awaitable on the async client), else ``None``.

    The SDK caches the result, so the workload gets the same object. A streamed or
    unread body is never touched. Never raises.
    """
    try:
        if kwargs.get("stream") or _buffered_content(wrapper.http_response) is None:
            return None
        return wrapper.parse()
    except Exception:  # noqa: BLE001 -- the workload's own parse() reports it
        return None


def _mark_unserved(original: Any, surface: str) -> Any:
    """*original*, with the wire records of its requests naming *surface*."""
    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def marked_async(*args: Any, **kwargs: Any) -> Any:
            with unserved_sdk_call(surface):
                return await original(*args, **kwargs)

        return marked_async

    @functools.wraps(original)
    def marked(*args: Any, **kwargs: Any) -> Any:
        with unserved_sdk_call(surface):
            result = original(*args, **kwargs)
        if ".stream" in surface:  # the request is sent when the manager is entered
            return _MarkedManager(result, surface)
        return result

    return marked


class _MarkedManager:
    """A ``beta.messages.stream()`` manager, entered inside the marker."""

    def __init__(self, inner: Any, surface: str) -> None:
        self._nf_inner = inner
        self._nf_surface = surface

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        # ``isinstance(manager, MessageStreamManager)`` answers as without capture.
        return type(self._nf_inner)

    def __enter__(self) -> Any:
        with unserved_sdk_call(self._nf_surface):
            return self._nf_inner.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        return self._nf_inner.__exit__(*exc)

    async def __aenter__(self) -> Any:
        with unserved_sdk_call(self._nf_surface):
            return await self._nf_inner.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._nf_inner.__aexit__(*exc)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_nf_"):
            raise AttributeError(name)
        return getattr(self._nf_inner, name)


class AnthropicHook:
    """Records ``messages.create`` -- sync and async, streamed or not (ADR-0304) --
    and the ``messages.stream()`` helper."""

    def __init__(self, writer: "CapsuleWriter", parent_span_id: str) -> None:
        self._writer = writer
        self._parent_span_id = parent_span_id
        #: The sync ``Messages.create`` original (kept for callers).
        self._original: Any = None
        self._patched: list[tuple[Any, str, Any]] = []
        #: Set by :meth:`uninstall`: the capture this hook served has ended, so a
        #: stream it opened outside any capture scope records nothing after it.
        self._torn_down = False

    def install(self) -> None:
        try:
            import anthropic.resources.messages as _mod  # type: ignore[import-not-found,unused-ignore]
        except (ImportError, AttributeError):
            return
        for class_name, is_async in (("Messages", False), ("AsyncMessages", True)):
            owner = getattr(_mod, class_name, None)
            original = getattr(owner, "create", None) if owner is not None else None
            if original is None:
                continue
            owner.create = self._wrap(original, is_async)  # type: ignore[union-attr]
            self._patched.append((owner, "create", original))
            if not is_async:
                self._original = original
        for class_name, is_async in (("Messages", False), ("AsyncMessages", True)):
            owner = getattr(_mod, class_name, None)
            original = getattr(owner, "stream", None) if owner is not None else None
            if original is None:
                continue
            owner.stream = self._wrap_helper(original, is_async)  # type: ignore[union-attr]
            self._patched.append((owner, "stream", original))
        self._install_beta_markers()

    def _install_beta_markers(self) -> None:
        """``beta.messages`` is recorded by the wire hooks, and mocked replay refuses
        it: name the method on those records so preflight says so. Writes nothing."""
        try:
            import anthropic.resources.beta.messages as _beta  # type: ignore[import-not-found,unused-ignore]
        except (ImportError, AttributeError):
            return
        for class_name, suffix in (("Messages", ""), ("AsyncMessages", " (async)")):
            owner = getattr(_beta, class_name, None)
            for attr in ("create", "stream"):
                original = getattr(owner, attr, None) if owner is not None else None
                if original is None:
                    continue
                surface = f"anthropic.beta.messages.{attr}{suffix}"
                setattr(owner, attr, _mark_unserved(original, surface))
                self._patched.append((owner, attr, original))

    def _wrap_helper(self, original: Any, is_async: bool) -> Any:
        """``messages.stream()`` posts the request itself rather than calling
        ``create``; it is sent when the returned manager is entered."""
        hook_self = self
        manager_class = _AsyncRecordingManager if is_async else _RecordingManager

        @functools.wraps(original)
        def patched_stream(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            manager = original.__get__(inner_self, type(inner_self))(*args, **kwargs)
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                return manager_class(manager, hook_self, kwargs)
            return manager

        return patched_stream

    def _wrap(self, original: Any, is_async: bool) -> Any:
        hook_self = self
        if is_async:

            @functools.wraps(original)
            async def patched_async(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
                bound = original.__get__(inner_self, type(inner_self))
                if args:  # see the sync wrapper: the SDK gets the call as written
                    return await bound(*args, **kwargs)
                return await hook_self._intercept_async(bound, kwargs)

            return patched_async

        @functools.wraps(original)
        def patched(inner_self: Any, *args: Any, **kwargs: Any) -> Any:
            original_bound = original.__get__(inner_self, type(inner_self))
            if args:
                # ``Messages.create`` is keyword-only, so a positional call is the
                # SDK's to reject. It used to be recorded with the positional
                # arguments silently DROPPED -- a call the SDK refuses succeeded
                # under capture. Pass it through exactly as written, unrecorded.
                return original_bound(*args, **kwargs)
            return hook_self._intercept(original_bound, **kwargs)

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

    @tracked(MODEL_CALLS)
    def _intercept(self, original_bound: Any, **kwargs: Any) -> Any:
        started = _now()
        t0 = time.monotonic()
        # ADR-0305: wire records written inside the call are transport for it.
        call_id = new_ulid()
        try:
            with sdk_call_scope(call_id):
                response = original_bound(**kwargs)
        except BaseException as exc:  # cancellation and Ctrl-C included
            # Fail-open: the SDK's own exception re-raises unchanged.
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record_error(started, _now(), int((time.monotonic() - t0) * 1000),
                                   kwargs, exc, call_id=call_id)
            raise
        if kwargs.get("stream") is True and is_sync_stream(response):
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                accumulator = AnthropicStreamAccumulator()
                return RecordingStream(
                    response, accumulator,
                    self._on_stream_done(
                        started, t0, kwargs, call_id, accumulator=accumulator
                    ),
                    CaptureBinding.capture(self.is_live),
                )
            return response  # the recording wrapper failed: hand back the raw stream
        raw = is_raw_response_call(kwargs)
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            self._record(started, _now(), int((time.monotonic() - t0) * 1000), kwargs,
                         _parse_raw(response, kwargs) if raw else response, "success",
                         call_id=call_id, raw_response=raw)
        return response

    @tracked(MODEL_CALLS)
    async def _intercept_async(self, original_bound: Any, kwargs: dict[str, Any]) -> Any:
        started = _now()
        t0 = time.monotonic()
        # ADR-0305: wire records written inside the call are transport for it.
        call_id = new_ulid()
        try:
            with sdk_call_scope(call_id):
                response = await original_bound(**kwargs)
        except BaseException as exc:  # cancellation and Ctrl-C included
            # Fail-open: the SDK's own exception re-raises unchanged.
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record_error(started, _now(), int((time.monotonic() - t0) * 1000),
                                   kwargs, exc, call_id=call_id)
            raise
        if kwargs.get("stream") is True and is_async_stream(response):
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                accumulator = AnthropicStreamAccumulator()
                return AsyncRecordingStream(
                    response, accumulator,
                    self._on_stream_done(
                        started, t0, kwargs, call_id, accumulator=accumulator
                    ),
                    CaptureBinding.capture(self.is_live),
                )
            return response  # the recording wrapper failed: hand back the raw stream
        raw = is_raw_response_call(kwargs)
        reply = response
        if raw:
            reply = _parse_raw(response, kwargs)
            if inspect.isawaitable(reply):
                try:
                    reply = await reply
                except Exception:  # noqa: BLE001 -- the workload's own parse() reports it
                    reply = None
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            self._record(started, _now(), int((time.monotonic() - t0) * 1000), kwargs,
                         reply, "success", call_id=call_id, raw_response=raw)
        return response

    def _on_stream_done(
        self, started: str, t0: float, kwargs: dict[str, Any], call_id: str | None = None,
        helper: str | None = None,
        *, accumulator: Any = None,
    ) -> Any:
        def done(
            response: Any, count: int, first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_HOOK, MODEL_CALLS_STREAM):
                self._record(
                    started, _now(), int((time.monotonic() - t0) * 1000), kwargs, response,
                    "success", stream_info=(count, first_ms, complete), call_id=call_id,
                    stream_error=error, helper=helper, accumulator=accumulator,
                )

        return done

    def _record(
        self,
        started: str,
        finished: str,
        duration_ms: int,
        kwargs: dict[str, Any],
        response: Any,
        status: str,
        *,
        stream_info: tuple[int, int | None, bool] | None = None,
        call_id: str | None = None,
        stream_error: BaseException | None = None,
        helper: str | None = None,
        raw_response: bool = False,
        accumulator: Any = None,
    ) -> None:
        if raw_response and not isinstance(getattr(response, "content", None), list):
            response = None  # not a message: nothing of it is recorded
        parts = getattr(response, "content", None) or []
        text = " ".join(getattr(p, "text", "") for p in parts if hasattr(p, "text"))
        # Anthropic's own stop_reason (end_turn, tool_use, ...) is outside the
        # schema enum: store the canonical value, keep the raw one additively.
        # None (recorded as null) when the stream delivered no stop_reason.
        raw_finish = getattr(response, "stop_reason", None)
        finish_reason = canonical_finish_reason("anthropic", raw_finish)
        message: dict[str, Any] = {"role": "assistant", "content": text}
        # Additive: tool_use blocks as Message.tool_calls, so mocked replay can
        # serve the tool-calling turn back (absent on a text-only turn).
        tool_calls, dropped = anthropic_tool_call_refs_with_dropped(parts)
        if tool_calls:
            message["tool_calls"] = tool_calls
        choices = [{
            "index": 0,
            "message": message,
            "finish_reason": finish_reason,
        }]
        usage = getattr(response, "usage", None)
        record = build_record_envelope(
            model_call_id=call_id or new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            status=status,
        )
        record.update(extract_request_attributes(kwargs, gen_ai_system="anthropic"))
        record["gen_ai.response.model"] = getattr(response, "model", record["gen_ai.request.model"])
        # No response object (an unread with_raw_response body): nothing to fold, and
        # a record with no choices is never served by mocked replay.
        record["gen_ai.response.choices"] = choices if response is not None else []
        record["gen_ai.usage.input_tokens"] = getattr(usage, "input_tokens", 0) if usage else 0
        record["gen_ai.usage.output_tokens"] = getattr(usage, "output_tokens", 0) if usage else 0
        # ADR-0132: additive, optional per-type usage block (verbatim from the
        # provider payload; absent when the provider reports no breakdown).
        usage_block = usage_from_anthropic(usage)
        if usage_block is not None:
            record["nova.usage"] = usage_block
        if response is not None and finish_reason is not None:
            record["gen_ai.response.finish_reasons"] = [finish_reason]
        if isinstance(raw_finish, str) and raw_finish and finish_reason is not None:
            attach_provider_finish_reasons(record, [raw_finish], [finish_reason])
        record.setdefault("extensions", {})[API_SURFACE_EXT] = (
            ANTHROPIC_RAW_SURFACE if raw_response else ANTHROPIC_MESSAGES_SURFACE
        )
        if raw_response and response is None:
            record["extensions"][RESPONSE_NOT_RECORDED_EXT] = (
                "the with_raw_response / with_streaming_response body was not parsed: "
                "streamed, not read, or not a message"
            )
        if helper:
            record["extensions"][SDK_HELPER_EXT] = helper
        note_dropped_tool_calls(record, dropped)
        # Only a run that started at ``forensic`` stores thinking and other blocks.
        level = run_settings(get_current_writer(self._writer)).level
        keep_reply_blocks(record, parts, keep_content=level is CaptureLevel.FORENSIC)
        attach_stream_info(record, stream_info)
        note_not_streamed(record, kwargs)
        attach_stream_fragments(record, accumulator)
        if stream_error is not None:
            mark_failed_by(record, stream_error, "anthropic")
        response_id = getattr(response, "id", None)
        if response_id:
            record["gen_ai.response.id"] = str(response_id)
        stamp_logical_record(record)
        get_current_writer(self._writer).append_model_call(record)

    def _record_error(
        self,
        started: str,
        finished: str,
        duration_ms: int,
        kwargs: dict[str, Any],
        exc: BaseException,
        *,
        call_id: str | None = None,
        helper: str | None = None,
    ) -> None:
        record = build_record_envelope(
            model_call_id=call_id or new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            status="error",
        )
        record.update(extract_request_attributes(kwargs, gen_ai_system="anthropic"))
        record["error"] = {
            "type": type(exc).__name__, "message": exception_text(exc), "traceback_ref": None,
        }
        extensions = record.setdefault("extensions", {})
        extensions[API_SURFACE_EXT] = (
            ANTHROPIC_RAW_SURFACE if is_raw_response_call(kwargs)
            else ANTHROPIC_MESSAGES_SURFACE
        )
        if helper:
            extensions[SDK_HELPER_EXT] = helper
        # Additive: what mocked replay needs to raise the same exception again.
        extensions[SDK_ERROR_EXT] = describe_sdk_error(exc, "anthropic")
        stamp_logical_record(record)
        get_current_writer(self._writer).append_model_call(record)


class _HelperCall:
    """One entry of a ``messages.stream()`` manager: the request and its record.

    The record is written when the stream ends. The SDK's own stream object is
    handed to the workload; only the raw event stream it reads is wrapped, so
    ``text_stream``, ``get_final_message()`` and iteration are all recorded
    without anything being read ahead of the workload.
    """

    def __init__(self, hook: AnthropicHook, kwargs: dict[str, Any]) -> None:
        self._hook = hook
        self._kwargs = kwargs
        self._started = _now()
        self._t0 = time.monotonic()
        self.call_id = new_ulid()

    def failed(self, exc: BaseException) -> None:
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            self._hook._record_error(
                self._started, _now(), int((time.monotonic() - self._t0) * 1000),
                self._kwargs, exc, call_id=self.call_id, helper=ANTHROPIC_STREAM_HELPER,
            )

    def record(self, stream: Any, wrapper: type) -> None:
        with fail_open(_HOOK, MODEL_CALLS_STREAM):
            accumulator = AnthropicStreamAccumulator()
            stream._raw_stream = wrapper(
                stream._raw_stream,
                accumulator,
                self._hook._on_stream_done(
                    self._started, self._t0, self._kwargs, self.call_id,
                    ANTHROPIC_STREAM_HELPER, accumulator=accumulator,
                ),
                CaptureBinding.capture(self._hook.is_live),
            )


class _RecordingManager:
    """The SDK's ``MessageStreamManager``, with the stream it opens recorded."""

    def __init__(self, inner: Any, hook: AnthropicHook, kwargs: dict[str, Any]) -> None:
        self._nf_inner = inner
        self._nf_hook = hook
        self._nf_kwargs = kwargs

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        # ``isinstance(manager, MessageStreamManager)`` answers as without capture.
        return type(self._nf_inner)

    @tracked(MODEL_CALLS)
    def __enter__(self) -> Any:
        if not self._nf_hook.is_live():
            return self._nf_inner.__enter__()
        call = _HelperCall(self._nf_hook, self._nf_kwargs)
        try:
            with sdk_call_scope(call.call_id):
                stream = self._nf_inner.__enter__()
        except BaseException as exc:  # cancellation included; re-raises unchanged
            call.failed(exc)
            raise
        call.record(stream, RecordingStream)
        return stream

    def __exit__(self, *exc: Any) -> Any:
        return self._nf_inner.__exit__(*exc)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_nf_"):
            raise AttributeError(name)
        return getattr(self._nf_inner, name)


class _AsyncRecordingManager(_RecordingManager):
    """The async counterpart: ``AsyncMessageStreamManager``."""

    @tracked(MODEL_CALLS)
    async def __aenter__(self) -> Any:
        if not self._nf_hook.is_live():
            return await self._nf_inner.__aenter__()
        call = _HelperCall(self._nf_hook, self._nf_kwargs)
        try:
            with sdk_call_scope(call.call_id):
                stream = await self._nf_inner.__aenter__()
        except BaseException as exc:  # cancellation included; re-raises unchanged
            call.failed(exc)
            raise
        call.record(stream, AsyncRecordingStream)
        return stream

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._nf_inner.__aexit__(*exc)
