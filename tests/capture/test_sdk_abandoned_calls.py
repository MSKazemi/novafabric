"""A call the workload gives up on still leaves a model-call record.

Two ways one was lost: a cancelled or interrupted call (not an ``Exception``), and
an OpenAI ``.stream()`` helper left early, whose ``close`` closes the HTTP
response rather than the stream the hook wrapped.
"""

from __future__ import annotations

import asyncio
import types
from typing import Any

from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._openai import OpenAIHook, _closing
from novafabric.capture.hooks._sdk_streams import (
    AsyncRecordingStream,
    OpenAIChatStreamAccumulator,
    RecordingStream,
)

REQUEST = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


class Writer:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_model_call(self, record: dict[str, Any]) -> None:
        self.records.append(record)


def _raises(exc: BaseException) -> Any:
    def call(**_: Any) -> Any:
        raise exc

    return call


def _raises_async(exc: BaseException) -> Any:
    async def call(**_: Any) -> Any:
        raise exc

    return call


def _swallow(call: Any) -> None:
    try:
        call()
    except (KeyboardInterrupt, asyncio.CancelledError):
        return
    raise AssertionError("the exception must reach the workload")


def test_cancelled_and_interrupted_calls_are_recorded_as_errors() -> None:
    writer = Writer()
    openai_hook = OpenAIHook(writer, "s")  # type: ignore[arg-type]
    anthropic_hook = AnthropicHook(writer, "s")  # type: ignore[arg-type]
    interrupted, cancelled = KeyboardInterrupt(), asyncio.CancelledError()

    _swallow(lambda: openai_hook._intercept_surface(
        "chat", _raises(interrupted), "", dict(REQUEST)))
    _swallow(lambda: asyncio.run(openai_hook._intercept_async(
        "chat", _raises_async(cancelled), "", dict(REQUEST))))
    _swallow(lambda: anthropic_hook._intercept(_raises(interrupted), **REQUEST))
    _swallow(lambda: asyncio.run(anthropic_hook._intercept_async(
        _raises_async(cancelled), dict(REQUEST))))

    assert [(r["status"], r["error"]["type"]) for r in writer.records] == [
        ("error", "KeyboardInterrupt"), ("error", "CancelledError"),
    ] * 2


class Raw:
    """An SDK ``Stream`` of one chunk, then more that the workload never reads."""

    def __init__(self) -> None:
        self._chunks = iter([{"choices": [{"index": 0, "delta": {"content": "Hel"}}]}] * 3)

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        return next(self._chunks)

    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        return next(self._chunks)


def _stream(cls: Any, done: list[tuple[int, bool]]) -> Any:
    return cls(Raw(), OpenAIChatStreamAccumulator(),
               lambda _r, count, _ms, complete, _e: done.append((count, complete)))


def test_closing_a_stream_helper_records_what_it_delivered() -> None:
    done: list[tuple[int, bool]] = []
    closed: list[Any] = []
    helper = types.SimpleNamespace(_raw_stream=_stream(RecordingStream, done))
    next(helper._raw_stream)

    close = _closing(closed.append, False)
    close(helper)
    close(helper)

    assert done == [(1, False)]  # once, however often it is closed
    assert closed == [helper, helper]  # the SDK's own close still runs


def test_closing_an_async_stream_helper_records_what_it_delivered() -> None:
    done: list[tuple[int, bool]] = []
    closed: list[Any] = []

    async def original(inner: Any) -> None:
        closed.append(inner)

    async def run() -> Any:
        helper = types.SimpleNamespace(_raw_stream=_stream(AsyncRecordingStream, done))
        await helper._raw_stream.__anext__()
        await _closing(original, True)(helper)
        return helper

    helper = asyncio.run(run())

    assert done == [(1, False)]
    assert closed == [helper]


def test_closing_a_helper_the_hook_did_not_open_only_closes_it() -> None:
    closed: list[Any] = []
    helper = types.SimpleNamespace(_raw_stream=Raw())

    _closing(closed.append, False)(helper)

    assert closed == [helper]
