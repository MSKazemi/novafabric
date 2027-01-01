"""Recording wrappers for streamed SDK responses (ADR-0304).

A streamed SDK call (``stream=True``) returns an iterator of chunks/events, not a
response, so the SDK hooks used to record a response with no choices -- nothing
mocked replay could serve. This module wraps the SDK's stream object so that the
chunks are folded into one response-like object as the workload consumes them,
and the record is written **once**, when the stream ends: exhausted, closed, or
garbage-collected. A stream the workload abandoned early is recorded with what
it actually delivered and flagged ``extensions["io.novafabric.stream_complete"]:
false``. A stream whose iteration *raised* (an in-stream error event or a dropped
connection after some chunks; issue #16) is recorded the same way, and the hook
also marks the record failed with that exception (``status: error``, the
``error`` block and ``io.novafabric.sdk_error``), so mocked replay can serve the
delivered chunks and then raise it again.

The wrappers are transparent proxies: iteration yields the SDK's own chunk
objects unchanged, and every other attribute is delegated. Folding never raises
into the workload.

**Attribution.** A stream ends *later* than the call that opened it -- in
another task, in a garbage-collection pass, or after the capture that made the
call has finished and another has started. The record therefore binds to the
capture that was active when the stream was **created** (:class:`CaptureBinding`)
and is written in a copy of that creation context, so the writer, the recorder
and the ``record.tool`` boundary all resolve to the capture that made the call,
never to whichever capture happens to be running when the stream ends. If that
capture has already ended, the record is dropped and counted
(:func:`late_stream_records_dropped`, the capture's own drop count, and a
structured ``capture.stream_record_dropped`` log event): it is never written
into another capsule and never appended to a finished one.

Accumulators (pure, provider-specific):

* :class:`OpenAIChatStreamAccumulator` -- ``chat.completions.create(stream=True)``
* :class:`OpenAIResponsesStreamAccumulator` -- ``responses.create(stream=True)``
* :class:`AnthropicStreamAccumulator` -- ``messages.create(stream=True)``
"""

from __future__ import annotations

import atexit
import contextvars
import itertools
import json
import logging
import os
import sys
import time
import types
import weakref
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from novafabric.capture._locks import CaptureLock, run_unblocked
from novafabric.capture.event_recorder import current_scope, get_current_writer
from novafabric.capture.hooks._broken_reply import trim_broken_reply
from novafabric.capture.hooks._fail_open import MODEL_CALLS_STREAM
from novafabric.capture.hooks._lifecycle import (
    CaptureWriter,
    LiveCapture,
    begin_call,
    live_captures,
)
from novafabric.capture.hooks._stream_fragments import (
    STREAM_FRAGMENTS_EXT,
    EventOrder,
    StreamFragments,
    chat_chunk_kind,
    messages_event_kind,
    responses_event_kind,
)
from novafabric.capture.hooks._tool_call_refs import tool_delta_position
from novafabric.capture.secrets import redact_secrets_in_text

_log = logging.getLogger(__name__)

#: Most characters of one streamed reply capture keeps (text, thinking, tool
#: arguments). Past it the chunks still reach the workload; the record holds the
#: start of the reply and says so (``RESPONSE_TRUNCATED_EXT``). The wire hooks'
#: body cap is this same number.
MAX_FOLDED_CHARS = 8 * 1024 * 1024

#: Characters not recorded at the end of a field the cap cut. A secret cut in two
#: keeps a start that no rule matches, so the end of what was kept is left out.
CUT_TAIL_CHARS = 64 * 1024

#: Reverse-DNS extension key: why the recorded reply is only the start of the
#: delivered one. The record keeps its choices, so it keeps its replay position.
RESPONSE_TRUNCATED_EXT = "io.novafabric.response_truncated"

#: The stream-fragments value of a truncated reply: the lengths no longer add up.
_TRUNCATED_FRAGMENTS: dict[str, Any] = {
    "fragments": [], "argument_styles": [], "truncated": True,
}


class FoldBudget:
    """What one stream accumulator may still keep. Once something does not fit,
    nothing later is kept, so the record holds a start of the reply without holes."""

    def __init__(self, *, bounded: bool = True) -> None:
        self.limit = MAX_FOLDED_CHARS if bounded else sys.maxsize
        self._left = self.limit
        self._exceeded = False
        #: The part lists that lost text, by identity.
        self._cut: dict[int, list[str]] = {}

    def keep(self, parts: list[str], text: str) -> bool:
        """Append *text* to *parts*, or as much of it as fits. False when cut."""
        if len(text) <= self._left:
            parts.append(text)
            self._left -= len(text)
            return True
        parts.append(text[: self._left])
        self._left = 0
        self._exceeded = True
        self._cut[id(parts)] = parts
        return False

    def text(self, parts: list[str]) -> str:
        """The recorded form of one field. A cut field is redacted first and then
        loses its last :data:`CUT_TAIL_CHARS` characters."""
        joined = "".join(parts)
        if id(parts) not in self._cut:
            return joined
        if len(joined) <= CUT_TAIL_CHARS:
            return ""
        redacted = redact_secrets_in_text(joined)
        return redacted[: max(0, len(redacted) - CUT_TAIL_CHARS)]

    def admit(self, size: int) -> bool:
        """True when an item of *size* characters, kept whole or not at all, fits."""
        if size <= self._left:
            self._left -= size
            return True
        self._left = 0
        self._exceeded = True
        return False

    @property
    def truncated(self) -> str | None:
        """The ``RESPONSE_TRUNCATED_EXT`` value, or ``None`` when everything was kept."""
        if not self._exceeded:
            return None
        return (f"the reply is longer than {self.limit} characters; "
                "the record holds only its start")

#: Reverse-DNS extension key: ``False`` when the workload stopped consuming a
#: stream before the provider ended it (the record holds what was delivered,
#: without an unfinished last word that could start a secret).
STREAM_COMPLETE_EXT = "io.novafabric.stream_complete"

#: Reverse-DNS extension key naming the API surface a record was captured on.
#: Absent (every record captured before ADR-0304) means Chat Completions
#: (OpenAI) or Messages (Anthropic), so older records keep their meaning.
API_SURFACE_EXT = "io.novafabric.api_surface"

#: ``API_SURFACE_EXT`` values the SDK hooks write (ADR-0304). Every SDK-hook
#: record carries one, so mocked replay can tell a capsule whose async and
#: streamed calls were recorded from one captured before they were.
OPENAI_CHAT_SURFACE = "openai.chat.completions"
OPENAI_RESPONSES_SURFACE = "openai.responses"
ANTHROPIC_MESSAGES_SURFACE = "anthropic.messages"
#: A ``with_raw_response`` / ``with_streaming_response`` Messages call: recorded,
#: and on no replay queue, so it is never served (replay cannot build the wrapper).
ANTHROPIC_RAW_SURFACE = "anthropic.messages.with_raw_response"
#: The same two for the OpenAI calls.
OPENAI_CHAT_RAW_SURFACE = "openai.chat.completions.with_raw_response"
OPENAI_RESPONSES_RAW_SURFACE = "openai.responses.with_raw_response"

#: Reverse-DNS extension key naming the SDK helper that made the call, on a
#: record of a helper that does not go through ``create``. Mocked replay serves
#: such a helper only from a capsule that carries the key: an older capsule never
#: recorded those calls.
SDK_HELPER_EXT = "io.novafabric.sdk_helper"
ANTHROPIC_STREAM_HELPER = "messages.stream"

#: Reverse-DNS extension key on a Responses API record: the provider's own
#: ``status``, ``incomplete_details`` and ``error``, verbatim (issue #16). The SDK
#: *returns* a ``failed`` or ``incomplete`` Response rather than raising, so
#: mocked replay serves it back with exactly these. Absent on a record folded
#: from a stream that ended before its terminal event, and on records captured
#: before this key existed.
RESPONSE_STATUS_EXT = "io.novafabric.response_status"

#: Reverse-DNS extension key on a Chat Completions record: ``[[choice index, text]]``
#: for each choice the provider refused. ``message.content`` stays as delivered
#: (null); ``Message`` has no ``refusal`` field.
REFUSAL_EXT = "io.novafabric.refusal"

#: Largest ``RESPONSE_STATUS_EXT`` value (serialized JSON, characters) recorded.
MAX_RESPONSE_STATUS_CHARS = 16 * 1024

#: Reverse-DNS extension key on a streamed Responses API record: the ``error``
#: event the stream delivered, verbatim (``type``, ``code``, ``message``,
#: ``param``, ``sequence_number``). ``openai._streaming`` *yields* this event --
#: it raises only for a payload with a top-level ``error`` key -- so the workload
#: saw it and the stream then ended without a terminal event. Mocked replay serves
#: it back after the delivered events. Over :data:`MAX_RESPONSE_STATUS_CHARS` it
#: is replaced by ``{"type": "error", "omitted": <reason>}``.
#: ``False`` on a record whose response was not a stream.
STREAMED_EXT = "io.novafabric.streamed"
STREAM_ERROR_EVENT_EXT = "io.novafabric.stream_error_event"

#: Header the SDKs set on ``with_raw_response`` / ``with_streaming_response``
#: calls: the return value is an HTTP response wrapper, not a parsed response.
RAW_RESPONSE_HEADER = "X-Stainless-Raw-Response"


def is_raw_response_call(kwargs: dict[str, Any]) -> bool:
    """True for a ``with_raw_response`` / ``with_streaming_response`` call."""
    headers = kwargs.get("extra_headers")
    if not isinstance(headers, dict):
        return False
    return any(str(k).lower() == RAW_RESPONSE_HEADER.lower() for k in headers)


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


# ── accumulators ─────────────────────────────────────────────────────────────


class _StreamUsage(types.SimpleNamespace):
    """A folded usage payload: attributes, and ``model_dump`` like the SDK's model."""

    def model_dump(self) -> dict[str, Any]:
        return dict(vars(self))


def _token_counts(usage: Any) -> dict[str, int]:
    """The ``*_tokens`` counts one stream event reported (absent and null skipped)."""
    if usage is None:
        return {}
    if not isinstance(usage, dict):
        dump = getattr(usage, "model_dump", None)
        usage = dump() if callable(dump) else vars(usage)
    return {
        k: v for k, v in usage.items()
        if k.endswith("_tokens") and isinstance(v, int) and not isinstance(v, bool)
    }


def _arguments(slot: dict[str, Any], budget: FoldBudget) -> Any:
    """A folded call's argument text. A cut one is marked unparsed: cut to
    nothing, it would otherwise be recorded as a call with no arguments."""
    text = budget.text(slot["arguments"])
    return {"_unparsed": text} if slot.get("cut") else text


class OpenAIChatStreamAccumulator:
    """Fold ``ChatCompletionChunk`` objects into a ``ChatCompletion``-like object."""

    def __init__(self) -> None:
        self.id: str | None = None
        self.model: str | None = None
        self.usage: Any = None
        self._choices: dict[int, dict[str, Any]] = {}
        self._fragments = StreamFragments()
        self._budget = FoldBudget()
        #: ``role_chunks`` of the stream-fragments extension, by choice index.
        self._role_chunks: dict[int, str] = {}
        self._role_seen: set[int] = set()

    def add(self, chunk: Any) -> None:
        strings: list[tuple[int, int | None, str]] = []
        self.id = self.id or _get(chunk, "id")
        self.model = self.model or _get(chunk, "model")
        if _get(chunk, "usage") is not None:
            self.usage = _get(chunk, "usage")
        elif isinstance(groq := _get(_get(chunk, "x_groq"), "usage"), dict):
            self.usage = _StreamUsage(**groq)  # Groq's place for a stream's usage
        for choice in _get(chunk, "choices") or []:
            index = int(_get(choice, "index") or 0)
            state = self._choices.setdefault(
                index,
                {"role": "assistant", "content": [], "refusal": [], "tool_calls": {},
                 "function_call": {"name": "", "arguments": []}, "finish_reason": None},
            )
            delta = _get(choice, "delta")
            if _get(delta, "role"):
                state["role"] = _get(delta, "role")
                if index not in self._role_seen:
                    self._role_seen.add(index)
                    if _get(delta, "tool_calls"):
                        self._role_chunks[index] = "tool"
                    elif not isinstance(_get(delta, "content"), str):
                        self._role_chunks[index] = "alone"
            if isinstance(_get(delta, "content"), str):
                self._budget.keep(state["content"], _get(delta, "content"))
                strings.append((index, None, _get(delta, "content")))
            if isinstance(_get(delta, "refusal"), str):
                self._budget.keep(state["refusal"], _get(delta, "refusal"))
            for call in _get(delta, "tool_calls") or []:
                function = _get(call, "function")
                position = tool_delta_position(
                    state["tool_calls"], _get(call, "index"), _get(call, "id"),
                    _get(function, "name"),
                )
                slot = state["tool_calls"].setdefault(
                    position, {"id": "", "name": "", "arguments": []}
                )
                if _get(call, "id"):
                    slot["id"] = _get(call, "id")
                if _get(function, "name") and not slot["name"]:
                    slot["name"] = _get(function, "name")
                if isinstance(_get(function, "arguments"), str):
                    if not self._budget.keep(slot["arguments"], _get(function, "arguments")):
                        slot["cut"] = True
                    strings.append((index, position, _get(function, "arguments")))
                custom = _get(call, "custom")
                if _get(custom, "name") and not slot.get("custom_name"):
                    slot["custom_name"] = _get(custom, "name")
                if isinstance(_get(custom, "input"), str):
                    self._budget.keep(slot.setdefault("input", []), _get(custom, "input"))
            legacy = _get(delta, "function_call")
            if _get(legacy, "name") and not state["function_call"]["name"]:
                state["function_call"]["name"] = _get(legacy, "name")
            if isinstance(_get(legacy, "arguments"), str):
                if not self._budget.keep(
                    state["function_call"]["arguments"], _get(legacy, "arguments")
                ):
                    state["function_call"]["cut"] = True
            if _get(choice, "finish_reason"):
                state["finish_reason"] = _get(choice, "finish_reason")
        self._fragments.add(strings)
        self._fragments.kinds.add(chat_chunk_kind(chunk))

    @property
    def truncated(self) -> str | None:
        return self._budget.truncated

    def fragments_extension(self) -> dict[str, Any]:
        if self.truncated:
            return dict(_TRUNCATED_FRAGMENTS)
        return self._fragments.extension([
            (index, key, "".join(slot["arguments"]))
            for index, state in sorted(self._choices.items())
            for key, slot in sorted(state["tool_calls"].items())
            if slot["name"]
        ], role_chunks=[[index, style] for index, style in sorted(self._role_chunks.items())])

    def response(self) -> Any:
        choices = []
        for index in sorted(self._choices):
            state = self._choices[index]
            calls = [
                types.SimpleNamespace(
                    id=slot["id"],
                    type="custom",
                    custom=types.SimpleNamespace(
                        name=slot["custom_name"],
                        input=self._budget.text(slot.get("input", [])),
                    ),
                )
                if slot.get("custom_name")
                else types.SimpleNamespace(
                    id=slot["id"],
                    type="function",
                    function=types.SimpleNamespace(
                        name=slot["name"], arguments=_arguments(slot, self._budget)
                    ),
                )
                for _, slot in sorted(state["tool_calls"].items())
            ]
            legacy = state["function_call"]
            choices.append(types.SimpleNamespace(
                index=index,
                message=types.SimpleNamespace(
                    role=state["role"],
                    content=self._budget.text(state["content"]) if state["content"] else None,
                    tool_calls=calls or None,
                    function_call=types.SimpleNamespace(
                        name=legacy["name"], arguments=_arguments(legacy, self._budget)
                    ) if legacy["name"] else None,
                    refusal=self._budget.text(state["refusal"]) or None,
                ),
                finish_reason=state["finish_reason"],
            ))
        return types.SimpleNamespace(
            id=self.id, model=self.model, usage=self.usage, choices=choices
        )


class AnthropicStreamAccumulator:
    """Fold Anthropic raw stream events into a ``Message``-like object."""

    def __init__(self) -> None:
        self.id: str | None = None
        self.model: str | None = None
        self.stop_reason: str | None = None
        #: ``message_start``'s counts, updated by each ``message_delta``.
        self.usage: dict[str, int] = {}
        self._blocks: dict[int, dict[str, Any]] = {}
        self._fragments = StreamFragments()
        self._budget = FoldBudget()

    def add(self, event: Any) -> None:
        self._fragments.kinds.add(messages_event_kind(event))
        kind = _get(event, "type")
        if kind == "message_start":
            message = _get(event, "message")
            self.id = _get(message, "id")
            self.model = _get(message, "model")
            self.usage = _token_counts(_get(message, "usage"))
            # A placeholder until ``message_delta``: not the call's output count.
            self.usage.pop("output_tokens", None)
        elif kind == "content_block_start":
            block = _get(event, "content_block")
            text: list[str] = []
            self._budget.keep(text, _get(block, "text") or "")
            self._blocks[int(_get(event, "index") or 0)] = {
                "type": _get(block, "type"),
                "text": text,
                "id": _get(block, "id"),
                "name": _get(block, "name"),
                "input": _get(block, "input"),
                "partial_json": [],
                # Any other block is kept whole, its delta strings appended.
                "block": None if _get(block, "type") in ("text", "tool_use") else block,
                "thinking": [],
                "signature": [],
            }
        elif kind == "content_block_delta":
            slot = self._blocks.setdefault(
                int(_get(event, "index") or 0),
                {"type": "text", "text": [], "id": None, "name": None, "input": None,
                 "partial_json": []},
            )
            delta = _get(event, "delta")
            if _get(delta, "type") == "text_delta":
                self._budget.keep(slot["text"], _get(delta, "text") or "")
                self._fragments.add([(0, None, _get(delta, "text") or "")])
            elif _get(delta, "type") == "thinking_delta":
                self._budget.keep(slot.setdefault("thinking", []), _get(delta, "thinking") or "")
            elif _get(delta, "type") == "signature_delta":
                self._budget.keep(
                    slot.setdefault("signature", []), _get(delta, "signature") or ""
                )
            elif _get(delta, "type") == "input_json_delta":
                if not self._budget.keep(
                    slot["partial_json"], _get(delta, "partial_json") or ""
                ):
                    slot["cut"] = True
                self._fragments.add(
                    [(0, int(_get(event, "index") or 0), _get(delta, "partial_json") or "")]
                )
        elif kind == "message_delta":
            delta = _get(event, "delta")
            if _get(delta, "stop_reason"):
                self.stop_reason = _get(delta, "stop_reason")
            self.usage.update(_token_counts(_get(event, "usage")))

    @property
    def truncated(self) -> str | None:
        return self._budget.truncated

    def fragments_extension(self) -> dict[str, Any]:
        if self.truncated:
            return dict(_TRUNCATED_FRAGMENTS)
        blocks = sorted(self._blocks.items())
        return self._fragments.extension(
            [(0, index, "".join(slot["partial_json"]))
             for index, slot in blocks if slot["type"] == "tool_use" and slot["name"]],
            # The record joins every text block into one string.
            regrouped=sum(1 for _, slot in blocks if slot["type"] == "text") > 1,
        )

    def _tool_input(self, slot: dict[str, Any]) -> Any:
        raw = self._budget.text(slot["partial_json"])
        if slot.get("cut"):
            return {"_unparsed": raw}
        if raw.strip():
            try:
                return json.loads(raw)
            except ValueError:
                return {"_unparsed": raw}
        return slot["input"] if isinstance(slot["input"], dict) else {}

    def _kept_block(self, slot: dict[str, Any]) -> Any:
        """A block the record keeps whole, with what its deltas carried."""
        start = slot["block"]
        try:
            fields = dict(start) if isinstance(start, dict) else (
                start.model_dump(mode="json", exclude_unset=True)
                if callable(getattr(start, "model_dump", None)) else dict(vars(start))
            )
        except Exception:  # noqa: BLE001 -- unreadable: named as not recorded
            return types.SimpleNamespace(type=slot["type"])
        for name in ("thinking", "signature"):
            if slot[name]:
                fields[name] = (fields.get(name) or "") + self._budget.text(slot[name])
        if slot["partial_json"]:
            fields["input"] = self._tool_input(slot)
        return fields

    def response(self) -> Any:
        content: list[Any] = []
        for index in sorted(self._blocks):
            slot = self._blocks[index]
            if slot["type"] == "tool_use":
                content.append(types.SimpleNamespace(
                    type="tool_use", id=slot["id"], name=slot["name"],
                    input=self._tool_input(slot),
                ))
            elif slot["type"] == "text":
                recorded = self._budget.text(slot["text"])
                content.append(types.SimpleNamespace(type="text", text=recorded))
            elif slot.get("block") is not None:
                content.append(self._kept_block(slot))
            else:
                # Type only: the record names it as not recorded.
                content.append(types.SimpleNamespace(type=slot["type"]))
        return types.SimpleNamespace(
            id=self.id,
            model=self.model,
            stop_reason=self.stop_reason,
            content=content,
            usage=_StreamUsage(**self.usage),
        )


_RESPONSES_FINAL_EVENTS = frozenset(
    {"response.completed", "response.incomplete", "response.failed"}
)


class OpenAIResponsesStreamAccumulator:
    """Fold Responses API stream events into a ``Response``-like object.

    The provider sends the full response in its terminal event; that object is
    used verbatim. A stream that ended before it is rebuilt from the text
    deltas and the completed output items seen so far. The first ``error``
    event the stream delivered is kept as :attr:`error_event`.

    ``bounded=False`` is for a caller that already holds the whole body (the API
    proxy): there is nothing to bound, and cutting would lose what it has.
    """

    def __init__(self, *, bounded: bool = True) -> None:
        self._budget = FoldBudget(bounded=bounded)
        self.final: Any = None
        self.error_event: Any = None
        self._seed: Any = None
        self._text: list[str] = []
        self._refusal: list[str] = []
        self._items: list[Any] = []
        #: ``custom_tool_call`` items, apart: replay's fragments describe function calls.
        self._custom_items: list[Any] = []
        self._item_indexes: list[int] = []
        self._text_indexes: set[int] = set()
        self._fragments = StreamFragments()
        self._in_progress = False
        self._order = EventOrder()

    def add(self, event: Any) -> None:
        self._order.add(event)
        self._fragments.kinds.add(responses_event_kind(event))
        kind = _get(event, "type")
        if kind == "response.in_progress":
            self._in_progress = True
        if kind in _RESPONSES_FINAL_EVENTS:
            self.final = _get(event, "response")
        elif kind == "error":
            if self.error_event is None:
                self.error_event = event
        elif kind == "response.created":
            self._seed = _get(event, "response")
        elif kind == "response.output_text.delta":
            self._budget.keep(self._text, _get(event, "delta") or "")
            index = int(_get(event, "output_index") or 0)
            self._text_indexes.add(index)
            self._fragments.add([(0, None, _get(event, "delta") or "")])
        elif kind == "response.refusal.delta":
            # Joined with the text, as ``responses_choice`` does for a whole response.
            self._budget.keep(self._refusal, _get(event, "delta") or "")
        elif kind == "response.function_call_arguments.delta":
            index = int(_get(event, "output_index") or 0)
            self._fragments.add([(0, index, _get(event, "delta") or "")])
        elif kind == "response.output_item.done":
            item = _get(event, "item")
            if _get(item, "type") == "function_call":
                if not self._budget.admit(len(_get(item, "arguments") or "")):
                    item = _cut_item(item, arguments={"_unparsed": ""})
                self._items.append(item)
                self._item_indexes.append(int(_get(event, "output_index") or 0))
            elif _get(item, "type") == "custom_tool_call":
                if not self._budget.admit(len(_get(item, "input") or "")):
                    item = _cut_item(item, input="")
                self._custom_items.append(item)

    @property
    def truncated(self) -> str | None:
        # The terminal event's response is the provider's own, recorded whole.
        return None if self.final is not None else self._budget.truncated

    def fragments_extension(self) -> dict[str, Any]:
        if self.truncated:
            return dict(_TRUNCATED_FRAGMENTS)
        if self.final is not None:
            output = list(enumerate(_get(self.final, "output") or []))
            messages = [index for index, item in output if _get(item, "type") == "message"]
            calls = [(index, item) for index, item in output
                     if _get(item, "type") == "function_call"]
        else:
            messages = sorted(self._text_indexes)
            calls = list(zip(self._item_indexes, self._items, strict=True))
        calls = [(index, item) for index, item in calls if _get(item, "name")]
        return self._fragments.extension(
            [(0, index, _get(item, "arguments") or "") for index, item in calls],
            # The record joins every message's text into one string.
            regrouped=len(self._text_indexes) > 1,
            in_progress=self._in_progress,
            events=self._order.runs(messages, [index for index, _ in calls]),
        )

    def response(self) -> Any:
        if self.final is not None:
            return self.final
        output: list[Any] = []
        parts = []
        if self._text:
            parts.append(types.SimpleNamespace(type="output_text",
                                               text=self._budget.text(self._text)))
        if self._refusal:
            parts.append(types.SimpleNamespace(type="refusal",
                                               refusal=self._budget.text(self._refusal)))
        if parts:
            output.append(types.SimpleNamespace(type="message", role="assistant", content=parts))
        output.extend(self._items)
        output.extend(self._custom_items)
        return types.SimpleNamespace(
            id=_get(self._seed, "id"),
            model=_get(self._seed, "model"),
            status="incomplete",
            incomplete_details=None,
            usage=None,
            output=output,
            # Not the provider's Response: its status is never recorded.
            nf_partial_fold=True,
        )


def _cut_item(item: Any, **content: Any) -> Any:
    """An output item kept without its content, which did not fit."""
    return types.SimpleNamespace(
        type=_get(item, "type"), id=_get(item, "id"), call_id=_get(item, "call_id"),
        name=_get(item, "name"), **content,
    )


def _plain(value: Any) -> Any:
    """A provider model object as JSON data: only the fields the provider sent."""
    if value is None or isinstance(value, (dict, str, int, float, bool, list)):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json", exclude_unset=True)
    return dict(vars(value))


def response_status_detail(response: Any) -> dict[str, Any] | None:
    """The ``RESPONSE_STATUS_EXT`` value for a Responses API ``Response``.

    ``None`` when there is no provider status to record (no response, or a
    partial fold of a stream that ended before its terminal event) or it cannot
    be recorded verbatim within :data:`MAX_RESPONSE_STATUS_CHARS`. Never raises.
    """
    try:
        status = _get(response, "status")
        if not isinstance(status, str) or _get(response, "nf_partial_fold"):
            return None
        detail = {
            "status": status,
            "incomplete_details": _plain(_get(response, "incomplete_details")),
            "error": _plain(_get(response, "error")),
        }
        if len(json.dumps(detail)) > MAX_RESPONSE_STATUS_CHARS:
            return None
        return detail
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        return None


def stream_error_event_detail(event: Any) -> dict[str, Any] | None:
    """The ``STREAM_ERROR_EVENT_EXT`` value for a Responses ``error`` event.

    The fields the provider sent, verbatim; ``{"type": "error", "omitted": ...}``
    when that exceeds :data:`MAX_RESPONSE_STATUS_CHARS`. ``None`` when there is no
    event. Never raises.
    """
    if event is None:
        return None
    try:
        detail = _plain(event)
        if not isinstance(detail, dict):
            raise TypeError("not an event object")
        detail = dict(detail)
        if len(json.dumps(detail)) > MAX_RESPONSE_STATUS_CHARS:
            return {"type": "error",
                    "omitted": f"larger than {MAX_RESPONSE_STATUS_CHARS} characters"}
        return detail
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        return {"type": "error", "omitted": "the event could not be serialized"}


# ── stream proxies ───────────────────────────────────────────────────────────


#: Called once with (folded response, chunk count, ms to first chunk or None,
#: whether the provider ended the stream, and the exception iterating it raised
#: or None).
OnStreamDone = Callable[[Any, int, "int | None", bool, "BaseException | None"], None]

#: Answers whether the hook that opened a stream is still installed. Consulted
#: only when no capture scope was bound at creation (see :class:`CaptureBinding`).
HookLiveness = Callable[[], bool]

#: Records dropped because the capture that opened their stream had already
#: ended when the stream did. Process-wide, monotonically increasing.
_late_drops = 0
_late_drops_lock = CaptureLock()
_late_drop_warned = False


def late_stream_records_dropped() -> int:
    """How many streamed records this process dropped because their capture ended.

    Each is a stream that ended -- by iteration, ``close()``, context exit or
    garbage collection -- after the capture that opened it had finished. Such a
    record has no capsule it may honestly be written to: the capture that made
    the call is closed, and every other capsule belongs to a capture that did
    not make it.
    """
    with _late_drops_lock:
        return _late_drops


def _note_late_drop(binding: CaptureBinding, *, counted: bool = False) -> None:
    """Count, log and attribute one dropped late record. Never raises.

    *counted*: the release already counted this call on its capture's recorder."""
    global _late_drops, _late_drop_warned
    try:
        with _late_drops_lock:
            _late_drops += 1
            first = not _late_drop_warned
            _late_drop_warned = True
        extra = {
            "nova_event": "capture.stream_record_dropped",
            "reason": "capture_ended",
            "stream": MODEL_CALLS_STREAM,
        }
        # Never the payload: the record holds the prompt and the answer.
        message = ("capture: a streamed model call ended after the capture that "
                   "made it had finished; its record was dropped, not written "
                   "into another capsule")
        if first:
            _log.warning(message, extra=extra)
        else:
            _log.debug(message, extra=extra)
        # The capture that made the call loses the record: count it there, never
        # on whichever capture is current now.
        recorder = getattr(binding.scope, "recorder", None)
        if recorder is not None and not counted:
            recorder.note_drop(MODEL_CALLS_STREAM)
    except Exception:  # noqa: BLE001 -- the guard itself must never raise
        pass


@dataclass(frozen=True)
class CaptureBinding:
    """The capture a stream belongs to: fixed when the stream is created.

    ``context`` is a copy of the creation context, so the capsule writer, the
    task-scoped recorder (ADR-0224 D3) and the ``record.tool`` boundary
    (ADR-0306 D3) resolve exactly as they did when the call was made. ``scope``
    is the innermost live capture scope at creation, or ``None`` when the
    stream was opened outside any bound capture (deferred install, a bare
    thread); its ``live`` flag is flipped by the capture's release in every
    context at once, which is what makes "has that capture ended?" answerable
    from wherever the stream ends. Without a scope, ``hook_live`` answers it.
    """

    context: contextvars.Context
    scope: Any
    hook_live: HookLiveness | None = None

    @classmethod
    def capture(cls, hook_live: HookLiveness | None = None) -> CaptureBinding:
        """Bind to the capture active in the calling context. Never raises."""
        scope = current_scope()
        if scope is not None and not scope.live:
            scope = None  # opened after its context's capture ended: an unbound stream
        return cls(contextvars.copy_context(), scope, hook_live)

    def is_live(self) -> bool:
        """True while the capture that opened the stream is still running."""
        if self.scope is not None:
            return bool(self.scope.live)
        if self.hook_live is not None:
            return bool(self.hook_live())
        return True

    def run(self, fn: Callable[..., None], *args: Any) -> None:
        """Call *fn* in a fresh copy of the creation context.

        A copy, because one :class:`~contextvars.Context` cannot be entered
        twice at once and a stream may end on any thread.
        """
        self.context.copy().run(fn, *args)


class ResponseNotRead(Exception):
    """Not an error of the call: the read of its body never ended. Its capture ended
    first, or the response was dropped and collected."""


#: Raw-HTTP reads still open, in the order their calls were made: ``(process id, state)``.
#: Weak, so that a response the workload drops is still collected and recorded then.
_open_reads: dict[int, tuple[int, weakref.ReferenceType[_StreamState]]] = {}
_open_ids = itertools.count()
_exit_registered = False


def end_open_reads(closing: Collection[LiveCapture] | None = None) -> None:
    """Record each raw-HTTP read still open, as not read to its end.

    *closing*: the captures being released, before their capsules close; ``None`` at
    interpreter exit. A read made in no capture's scope ends with the last of them.
    """
    last = closing is not None and all(c in closing for c in live_captures())
    # A copy: a collection while sorting can drop an entry.
    for number, (pid, ref) in sorted(_open_reads.copy().items()):
        state = ref()
        # A forked child leaves its parent's reads to the parent.
        if state is None or pid != os.getpid():
            continue
        if closing is None or state.belongs_to(closing, unbound=last):
            _open_reads.pop(number, None)
            state.finish(complete=False, error=ResponseNotRead())


class _StreamState:
    def __init__(
        self, accumulator: Any, on_done: OnStreamDone, binding: CaptureBinding | None = None,
        *, owed: bool = False,
    ) -> None:
        """*owed*: a raw-HTTP read, to be recorded even if it never ends
        (:func:`end_open_reads`)."""
        self._acc = accumulator
        self._on_done = on_done
        self._binding = binding if binding is not None else CaptureBinding.capture()
        self._t0 = time.monotonic()
        self._first_ms: int | None = None
        self._count = 0
        self._done = False
        self._done_lock = CaptureLock()
        # An unread stream is a call still open: its capture must be able to say so.
        self._call_done: Callable[[], bool] = lambda: False
        try:
            self._binding.run(self._note_open)
        except Exception as exc:  # noqa: BLE001 -- capture must never fail the workload
            _log.debug("novafabric: could not note an open stream (%s)", type(exc).__name__)
        self._number: int | None = None
        if owed:
            self._owe()

    def _owe(self) -> None:
        global _exit_registered
        number = self._number = next(_open_ids)
        _open_reads[number] = (
            os.getpid(), weakref.ref(self, lambda _ref: _open_reads.pop(number, None)))
        if not _exit_registered:
            # ``nova capture`` never releases its child's capture. Registered at the
            # first such read, so it runs before the handlers installed with the hooks.
            _exit_registered = True
            atexit.register(end_open_reads)

    def belongs_to(self, captures: Collection[LiveCapture], *, unbound: bool) -> bool:
        """True when this read's record is owed to one of *captures*; *unbound* answers
        for a read made in no capture's scope."""
        writer = self._binding.context.copy().run(get_current_writer, None)
        return writer.capture in captures if isinstance(writer, CaptureWriter) else unbound

    def _note_open(self) -> None:
        self._call_done = begin_call(MODEL_CALLS_STREAM)

    def add(self, item: Any) -> None:
        if self._done:  # recorded already: the workload may still be reading
            return
        if self._first_ms is None:
            self._first_ms = int((time.monotonic() - self._t0) * 1000)
        self._count += 1
        try:
            self._acc.add(item)
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            _log.debug("novafabric: could not fold a stream chunk", exc_info=True)

    def finish(self, complete: bool, error: BaseException | None = None) -> None:
        """Record the response, once. A finaliser can call this (see run_unblocked)."""
        run_unblocked(self._finish, complete, error)

    def _finish(self, complete: bool, error: BaseException | None) -> None:
        with self._done_lock:
            if self._done:
                return
            self._done = True
        if self._number is not None:
            _open_reads.pop(self._number, None)
        try:
            if not self._binding.is_live():
                counted = self._call_done()
                self._call_done = lambda: False
                _note_late_drop(self._binding, counted=counted)
                return
            self._binding.run(
                self._on_done, self._acc.response(), self._count, self._first_ms,
                complete, error,
            )
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            _log.debug("novafabric: could not record a streamed response", exc_info=True)
        finally:
            self._call_done()  # after the record: a release in between still marks it


class RecordingStream:
    """Transparent proxy over a sync SDK stream that records it when it ends."""

    def __init__(
        self, inner: Any, accumulator: Any, on_done: OnStreamDone,
        binding: CaptureBinding | None = None,
    ) -> None:
        self._nf_inner = inner
        self._nf_iter: Any = None
        # Bound now, in the creating context: see CaptureBinding.
        self._nf_state = _StreamState(accumulator, on_done, binding)

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        # ``isinstance(stream, openai.Stream)`` answers as it does without capture.
        return type(self._nf_inner)

    def __iter__(self) -> RecordingStream:
        return self

    def __next__(self) -> Any:
        if self._nf_iter is None:
            self._nf_iter = iter(self._nf_inner)
        try:
            item = next(self._nf_iter)
        except StopIteration:
            self._nf_state.finish(complete=True)
            raise
        except Exception as exc:  # the stream failed part-way: record why
            self._nf_state.finish(complete=False, error=exc)
            raise
        except BaseException:
            self._nf_state.finish(complete=False)
            raise
        self._nf_state.add(item)
        return item

    def __enter__(self) -> RecordingStream:
        enter = getattr(self._nf_inner, "__enter__", None)
        if enter is not None:
            enter()
        return self

    def __exit__(self, *exc: Any) -> Any:
        self._nf_state.finish(complete=False)
        exit_ = getattr(self._nf_inner, "__exit__", None)
        return exit_(*exc) if exit_ is not None else None

    def close(self) -> Any:
        self._nf_state.finish(complete=False)
        close = getattr(self._nf_inner, "close", None)
        return close() if close is not None else None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_nf_"):
            raise AttributeError(name)
        return getattr(self._nf_inner, name)

    def __del__(self) -> None:
        try:
            self._nf_state.finish(complete=False)
        except Exception:  # noqa: BLE001
            # A finaliser must not raise, and a collected stream has no caller to report to.
            pass


class AsyncRecordingStream:
    """Transparent proxy over an async SDK stream that records it when it ends."""

    def __init__(
        self, inner: Any, accumulator: Any, on_done: OnStreamDone,
        binding: CaptureBinding | None = None,
    ) -> None:
        self._nf_inner = inner
        self._nf_iter: Any = None
        # Bound now, in the creating context: see CaptureBinding.
        self._nf_state = _StreamState(accumulator, on_done, binding)

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        # ``isinstance(stream, openai.Stream)`` answers as it does without capture.
        return type(self._nf_inner)

    def __aiter__(self) -> AsyncRecordingStream:
        return self

    async def __anext__(self) -> Any:
        if self._nf_iter is None:
            self._nf_iter = self._nf_inner.__aiter__()
        try:
            item = await self._nf_iter.__anext__()
        except StopAsyncIteration:
            self._nf_state.finish(complete=True)
            raise
        except Exception as exc:  # the stream failed part-way: record why
            self._nf_state.finish(complete=False, error=exc)
            raise
        except BaseException:  # cancelled or interrupted: abandoned, not failed
            self._nf_state.finish(complete=False)
            raise
        self._nf_state.add(item)
        return item

    async def __aenter__(self) -> AsyncRecordingStream:
        enter = getattr(self._nf_inner, "__aenter__", None)
        if enter is not None:
            await enter()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        self._nf_state.finish(complete=False)
        exit_ = getattr(self._nf_inner, "__aexit__", None)
        return (await exit_(*exc)) if exit_ is not None else None

    async def close(self) -> Any:
        self._nf_state.finish(complete=False)
        close = getattr(self._nf_inner, "close", None)
        return (await close()) if close is not None else None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_nf_"):
            raise AttributeError(name)
        return getattr(self._nf_inner, name)

    def __del__(self) -> None:
        try:
            self._nf_state.finish(complete=False)
        except Exception:  # noqa: BLE001
            # A finaliser must not raise, and a collected stream has no caller to report to.
            pass


def is_sync_stream(obj: Any) -> bool:
    """A sync SDK stream object (iterable, not a response with choices/content).

    Never raises: ``hasattr`` swallows only ``AttributeError``, and a proxy
    whose ``__getattr__`` raises anything else must not reach the workload.
    """
    try:
        return hasattr(obj, "__iter__") and hasattr(obj, "__next__") and not isinstance(
            obj, (str, bytes, dict, list, tuple)
        )
    except Exception:  # noqa: BLE001 -- capture must never block the workload
        return False


def is_async_stream(obj: Any) -> bool:
    """An async SDK stream object. Never raises (see :func:`is_sync_stream`)."""
    try:
        return hasattr(obj, "__aiter__")
    except Exception:  # noqa: BLE001 -- capture must never block the workload
        return False


def streaming_block(chunk_count: int, first_token_ms: int | None) -> dict[str, Any]:
    """The ``nova.streaming`` block of a model-call record."""
    return {"streamed": True, "chunk_count": chunk_count, "first_token_ms": first_token_ms}


def attach_stream_fragments(record: dict[str, Any], accumulator: Any) -> None:
    """Record where the stream *accumulator* folded was cut, and that its reply
    was too long to keep whole. Never raises."""
    truncated = getattr(accumulator, "truncated", None)
    if isinstance(truncated, str):
        record.setdefault("extensions", {})[RESPONSE_TRUNCATED_EXT] = truncated
    build = getattr(accumulator, "fragments_extension", None)
    if build is None:
        return
    try:
        value = build()
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        _log.debug("novafabric: could not record stream fragments", exc_info=True)
        return
    record.setdefault("extensions", {})[STREAM_FRAGMENTS_EXT] = value


def note_not_streamed(record: dict[str, Any], request: dict[str, Any]) -> None:
    """Say that a recorded response was not a stream (``STREAMED_EXT``: false).

    A record with neither this nor ``nova.streaming`` was made before capture said
    so: replay treats it as unknown, never as "not streamed". A request that asked for
    a stream is never marked, also when the reply was not recognised as one."""
    extra = request.get("extra_body")
    asked = request.get("stream") or (isinstance(extra, Mapping) and extra.get("stream"))
    if ("nova.streaming" not in record and not asked
            and record.get("gen_ai.response.choices")):
        record.setdefault("extensions", {})[STREAMED_EXT] = False


def attach_stream_info(
    record: dict[str, Any], stream_info: tuple[int, int | None, bool] | None
) -> None:
    """Mark a record folded from a stream (``nova.streaming``; ADR-0304). Call it once
    the reply is on the record: one that did not run to its end is trimmed here."""
    if stream_info is None:
        return
    count, first_ms, complete = stream_info
    record["nova.streaming"] = streaming_block(count, first_ms)
    if not complete:
        mark_broken_reply(record)


def mark_broken_reply(record: dict[str, Any]) -> None:
    """Flag a stream that did not run to its end, and leave out the end of a reply the
    provider did not finish (``_broken_reply``); replay then says it is incomplete."""
    extensions = record.setdefault("extensions", {})
    extensions[STREAM_COMPLETE_EXT] = False
    if trim_broken_reply(record, max_chars=CUT_TAIL_CHARS):
        extensions.setdefault(RESPONSE_TRUNCATED_EXT, (
            "the stream stopped before the reply was finished; "
            "the record holds it without its unfinished last word"
        ))
