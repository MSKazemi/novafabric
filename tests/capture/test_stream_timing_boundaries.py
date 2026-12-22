"""What ``nova.streaming.first_token_ms`` times, per capture path, on a fake clock.

These tests pin the boundaries the value has today (documented in
``docs/user-guide.md``, "Streaming timing"). Despite its name it is not the time
from the request to the first output token on the SDK-hook and Ollama paths.
Changing a boundary changes the meaning of a recorded value, so it must be a
deliberate decision, not a side effect.
"""

from __future__ import annotations

import asyncio
import json
import types
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _anthropic, _httpx, _openai, _sdk_streams
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._openai import OpenAIHook

RUN_ID = "01KSTREAMTIMING00000000000"

REQUEST_START = 0
STREAM_RETURNED = 100
METADATA_EVENT = 120
FIRST_OUTPUT = 250
STREAM_END = 400


class Clock:
    """A monotonic clock moved by hand, in exact milliseconds."""

    def __init__(self) -> None:
        self.ms = REQUEST_START

    def at(self, ms: int) -> None:
        assert ms >= self.ms, "a monotonic clock never goes back"
        self.ms = ms

    def monotonic(self) -> Fraction:
        # A Fraction, so (end - start) * 1000 truncates to the exact millisecond.
        return Fraction(self.ms, 1000)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    # Only the hook modules see it: asyncio and httpx keep the real clock.
    for module in (_sdk_streams, _openai, _anthropic, _httpx):
        monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=fake.monotonic))
    return fake


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    w.open()
    return w


def records(writer: CapsuleWriter) -> list[dict[str, Any]]:
    path = writer.capsule_dir / "model-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def ns(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: ns(v) for k, v in value.items()})
    if isinstance(value, list):
        return [ns(v) for v in value]
    return value


def _chat(delta: dict[str, Any], finish: str | None = None) -> Any:
    return ns({"id": "c", "model": "m", "usage": None,
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


#: Per surface: a metadata-only first event, the first output, the end.
EVENTS: dict[str, list[tuple[int, Any]]] = {
    "openai-chat": [
        (METADATA_EVENT, _chat({"role": "assistant", "content": ""})),
        (FIRST_OUTPUT, _chat({"content": "Hi"})),
        (STREAM_END, _chat({}, "stop")),
    ],
    "openai-responses": [
        (METADATA_EVENT, ns({"type": "response.created",
                             "response": {"id": "r", "model": "m"}})),
        (FIRST_OUTPUT, ns({"type": "response.output_text.delta", "delta": "Hi"})),
        (STREAM_END, ns({"type": "response.completed", "response": {
            "id": "r", "model": "m", "status": "completed", "usage": None,
            "output": []}})),
    ],
    "anthropic": [
        (METADATA_EVENT, ns({"type": "message_start", "message": {
            "id": "a", "model": "m", "usage": {"input_tokens": 1, "output_tokens": 0}}})),
        (FIRST_OUTPUT, ns({"type": "content_block_delta", "index": 0,
                           "delta": {"type": "text_delta", "text": "Hi"}})),
        (STREAM_END, ns({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                         "usage": {"output_tokens": 1}})),
    ],
}


class TimedStream:
    """A sync and async SDK-like stream whose events arrive at set times."""

    def __init__(
        self, clock: Clock, events: list[tuple[int, Any]], error: Exception | None = None
    ) -> None:
        self._clock = clock
        self._events = list(events)
        self._error = error

    def _next(self, stop: type[BaseException]) -> Any:
        if not self._events:
            if self._error is not None:
                raise self._error
            raise stop
        at, item = self._events.pop(0)
        self._clock.at(max(at, self._clock.ms))
        return item

    def __iter__(self) -> TimedStream:
        return self

    def __next__(self) -> Any:
        return self._next(StopIteration)

    def __aiter__(self) -> TimedStream:
        return self

    async def __anext__(self) -> Any:
        return self._next(StopAsyncIteration)


def run_stream(
    surface: str, mode: str, writer: CapsuleWriter, clock: Clock, inner: TimedStream,
    *, start_reading_at: int = STREAM_RETURNED,
) -> None:
    """One streamed call through the SDK hook: request at 0, stream back at 100."""
    kwargs: dict[str, Any] = {"model": "m", "messages": [], "stream": True}

    def create(**_kw: Any) -> TimedStream:
        clock.at(STREAM_RETURNED)
        return inner

    async def create_async(**_kw: Any) -> TimedStream:
        return create()

    openai_surface = "responses" if surface == "openai-responses" else "chat"

    if mode == "sync":
        if surface == "anthropic":
            stream = AnthropicHook(writer=writer, parent_span_id="0" * 16)._intercept(
                create, **kwargs)
        else:
            stream = OpenAIHook(writer=writer, parent_span_id="0" * 16)._intercept_surface(
                openai_surface, create, "", kwargs)
        clock.at(start_reading_at)
        list(stream)
        return

    async def go() -> None:
        if surface == "anthropic":
            stream = await AnthropicHook(
                writer=writer, parent_span_id="0" * 16
            )._intercept_async(create_async, kwargs)
        else:
            stream = await OpenAIHook(
                writer=writer, parent_span_id="0" * 16
            )._intercept_async(openai_surface, create_async, "", kwargs)
        clock.at(start_reading_at)
        async for _ in stream:
            pass

    asyncio.run(go())


SURFACES = pytest.mark.parametrize("surface", list(EVENTS))
MODES = pytest.mark.parametrize("mode", ["sync", "async"])


@SURFACES
@MODES
def test_sdk_value_runs_from_the_returned_stream_to_the_first_event_of_any_kind(
    surface: str, mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    run_stream(surface, mode, writer, clock, TimedStream(clock, EVENTS[surface]))
    (record,) = records(writer)
    # 120 - 100: not 250 (request to first output), nor 120 (request to first event).
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED
    # duration_ms has a different origin: it does start at the request.
    assert record["duration_ms"] == STREAM_END - REQUEST_START
    assert record["nova.streaming"]["chunk_count"] == len(EVENTS[surface])


@SURFACES
@MODES
def test_sdk_value_is_set_by_a_stream_that_delivered_only_metadata(
    surface: str, mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    run_stream(surface, mode, writer, clock, TimedStream(clock, EVENTS[surface][:1]))
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED


@MODES
def test_sdk_value_includes_the_workloads_delay_before_it_reads(
    mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    run_stream("openai-chat", mode, writer, clock,
               TimedStream(clock, EVENTS["openai-chat"]), start_reading_at=900)
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == 900 - STREAM_RETURNED


@MODES
@pytest.mark.parametrize("error", [None, ConnectionError("dropped")])
def test_sdk_value_is_null_when_no_event_was_delivered(
    mode: str, error: Exception | None, writer: CapsuleWriter, clock: Clock
) -> None:
    inner = TimedStream(clock, [], error=error)
    if error is None:
        run_stream("openai-chat", mode, writer, clock, inner)
    else:
        with pytest.raises(ConnectionError):
            run_stream("openai-chat", mode, writer, clock, inner)
    (record,) = records(writer)
    assert record["nova.streaming"] == {
        "streamed": True, "chunk_count": 0, "first_token_ms": None}


@pytest.mark.parametrize(("pieces", "first_object_at"), [
    # An object with no output yet still counts.
    ([(METADATA_EVENT, b'{"message":{"role":"assistant","content":""},"done":false}\n'),
      (FIRST_OUTPUT, b'{"message":{"content":"Hi"},"done":true}\n')], METADATA_EVENT),
    # Bytes alone do not: the value waits for the first complete NDJSON object.
    ([(METADATA_EVENT, b'{"message":{"content":"Hi"},'),
      (FIRST_OUTPUT, b'"done":true}\n')], FIRST_OUTPUT),
])
def test_ollama_value_runs_from_the_response_headers_to_the_first_object(
    pieces: list[tuple[int, bytes]], first_object_at: int,
    writer: CapsuleWriter, clock: Clock,
) -> None:
    class Body(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for at, data in pieces:
                clock.at(at)
                yield data

    def handler(request: httpx.Request) -> httpx.Response:
        clock.at(STREAM_RETURNED)
        return httpx.Response(200, stream=Body())

    hook = HttpxHook(writer=writer, parent_span_id="0" * 16)
    hook.install()
    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with client.stream("POST", "http://127.0.0.1:11434/api/chat",
                               json={"model": "m", "messages": []}) as response:
                list(response.iter_bytes())
    finally:
        hook.uninstall()
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == first_object_at - STREAM_RETURNED


# --- the Anthropic messages.stream() helper, early ends and non-text streams ---


class _HelperStream:
    """What ``MessageStreamManager.__enter__`` returns: the event stream is ``_raw_stream``."""

    def __init__(self, raw: TimedStream) -> None:
        self._raw_stream = raw

    def __iter__(self) -> Iterator[Any]:
        return iter(self._raw_stream)

    def __aiter__(self) -> Any:
        return self._raw_stream.__aiter__()


class _HelperManager:
    """A sync and async manager that opens its stream when it is entered."""

    def __init__(self, clock: Clock, raw: TimedStream) -> None:
        self._clock = clock
        self._raw = raw

    def __enter__(self) -> _HelperStream:
        self._clock.at(STREAM_RETURNED)
        return _HelperStream(self._raw)

    def __exit__(self, *exc: Any) -> None:
        return None

    async def __aenter__(self) -> _HelperStream:
        return self.__enter__()

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _run_helper(
    mode: str, writer: CapsuleWriter, clock: Clock, raw: TimedStream, *, created_at: int = 0,
    enter_at: int = 0,
) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    kwargs: dict[str, Any] = {"model": "m", "messages": []}
    clock.at(created_at)
    if mode == "sync":
        manager = _anthropic._RecordingManager(_HelperManager(clock, raw), hook, kwargs)
        clock.at(enter_at)
        with manager as stream:
            list(stream)
        return

    async def go() -> None:
        manager = _anthropic._AsyncRecordingManager(_HelperManager(clock, raw), hook, kwargs)
        clock.at(enter_at)
        async with manager as stream:
            async for _ in stream:
                pass

    asyncio.run(go())


@MODES
def test_helper_value_runs_from_the_opened_stream_to_the_first_event_of_any_kind(
    mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    _run_helper(mode, writer, clock, TimedStream(clock, EVENTS["anthropic"]))
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED
    assert record["duration_ms"] == STREAM_END - REQUEST_START


@MODES
def test_helper_value_does_not_count_the_time_before_the_manager_is_entered(
    mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    # The manager exists at 0 and is entered at 50: the request goes out at 50, and the
    # stream is open at 100. Neither earlier moment is part of the value.
    _run_helper(mode, writer, clock, TimedStream(clock, EVENTS["anthropic"]),
                created_at=0, enter_at=50)
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED


def test_a_stream_of_tool_call_deltas_only_still_gets_a_value(
    writer: CapsuleWriter, clock: Clock
) -> None:
    """Any first event counts: the value times an item, not text."""
    tool_call = _chat({"tool_calls": [{"index": 0, "id": "t", "type": "function",
                                       "function": {"name": "f", "arguments": "{}"}}]})
    events = [(FIRST_OUTPUT, tool_call), (STREAM_END, _chat({}, "tool_calls"))]
    run_stream("openai-chat", "sync", writer, clock, TimedStream(clock, events))
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == FIRST_OUTPUT - STREAM_RETURNED


def test_a_stream_closed_after_its_first_event_keeps_the_value_and_is_incomplete(
    writer: CapsuleWriter, clock: Clock
) -> None:
    def create(**_kw: Any) -> TimedStream:
        clock.at(STREAM_RETURNED)
        return TimedStream(clock, EVENTS["openai-chat"])

    stream = OpenAIHook(writer=writer, parent_span_id="0" * 16)._intercept_surface(
        "chat", create, "", {"model": "m", "messages": [], "stream": True})
    clock.at(STREAM_RETURNED)
    next(stream)
    stream.close()
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED
    assert record["nova.streaming"]["chunk_count"] == 1
    assert record["extensions"]["io.novafabric.stream_complete"] is False


@MODES
def test_an_error_after_the_first_event_keeps_the_value(
    mode: str, writer: CapsuleWriter, clock: Clock
) -> None:
    inner = TimedStream(clock, EVENTS["openai-chat"][:2], error=ConnectionError("dropped"))
    with pytest.raises(ConnectionError):
        run_stream("openai-chat", mode, writer, clock, inner)
    (record,) = records(writer)
    assert record["nova.streaming"]["first_token_ms"] == METADATA_EVENT - STREAM_RETURNED
    assert record["nova.streaming"]["chunk_count"] == 2
