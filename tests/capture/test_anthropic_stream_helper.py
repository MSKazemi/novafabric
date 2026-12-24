"""The Anthropic ``messages.stream()`` helper is recorded and served back.

The helper posts the request itself instead of calling ``create``, so it recorded
no response and mocked replay refused it. The stand-ins below mimic the SDK's
shape: a manager whose ``__enter__`` returns a stream object that reads its raw
events from ``_raw_stream``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.replay._contract import ReplayEventLog
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import ReplayUnsupportedSurfaceError

HELPER_EXT = "io.novafabric.sdk_helper"
COMPLETE_EXT = "io.novafabric.stream_complete"
REQUEST = {"model": "claude-x", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]}


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


EVENTS = [
    ns(type="message_start", message=ns(id="msg_1", model="claude-x", usage=ns(input_tokens=3))),
    ns(type="content_block_start", index=0, content_block=ns(type="text", text="")),
    ns(type="content_block_delta", index=0, delta=ns(type="text_delta", text="Hel")),
    ns(type="content_block_delta", index=0, delta=ns(type="text_delta", text="lo")),
    ns(type="content_block_start", index=1,
       content_block=ns(type="tool_use", id="tu_1", name="lookup", input={})),
    ns(type="content_block_delta", index=1,
       delta=ns(type="input_json_delta", partial_json='{"q": "x"}')),
    ns(type="message_delta", delta=ns(stop_reason="tool_use"), usage=ns(output_tokens=7)),
    ns(type="message_stop"),
]


class RawStream:
    """An SDK ``Stream``: raw events, ``close``. Counts what was pulled."""

    def __init__(self, events: list[Any], error: Exception | None = None) -> None:
        self._it = iter(events)
        self._error = error
        self.pulled = 0
        self.closed = False

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        try:
            item = next(self._it)
        except StopIteration:
            if self._error is not None:
                raise self._error from None
            raise
        self.pulled += 1
        return item

    def close(self) -> None:
        self.closed = True


class AsyncRawStream(RawStream):
    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        try:
            return self.__next__()
        except StopIteration:
            raise StopAsyncIteration from None

    async def close(self) -> None:  # type: ignore[override]
        self.closed = True


class MessageStream:
    def __init__(self, raw_stream: Any) -> None:
        self._raw_stream = raw_stream

    def __iter__(self) -> Any:
        yield from self._raw_stream

    def close(self) -> None:
        self._raw_stream.close()

    def get_final_text(self) -> str:
        return "".join(e.delta.text for e in self
                       if e.type == "content_block_delta" and e.delta.type == "text_delta")


class MessageStreamManager:
    def __init__(self, api_request: Any, *, output_format: Any = None) -> None:
        self._request = api_request
        self._stream: Any = None

    def __enter__(self) -> Any:
        self._stream = MessageStream(self._request())
        return self._stream

    def __exit__(self, *exc: Any) -> None:
        if self._stream is not None:
            self._stream.close()


class AsyncMessageStream:
    def __init__(self, raw_stream: Any) -> None:
        self._raw_stream = raw_stream

    async def __aiter__(self) -> Any:
        async for item in self._raw_stream:
            yield item

    async def close(self) -> None:
        await self._raw_stream.close()


class AsyncMessageStreamManager:
    def __init__(self, api_request: Any, *, output_format: Any = None) -> None:
        self._request = api_request
        self._stream: Any = None

    async def __aenter__(self) -> Any:
        self._stream = AsyncMessageStream(await self._request)
        return self._stream

    async def __aexit__(self, *exc: Any) -> None:
        if self._stream is not None:
            await self._stream.close()


class Messages:
    #: What the next ``stream()`` call's request returns (or raises).
    next_raw: Any = None

    def create(self, **kwargs: Any) -> Any:
        raise RuntimeError("network reached")

    def stream(self, **kwargs: Any) -> Any:
        def request() -> Any:
            if isinstance(Messages.next_raw, Exception):
                raise Messages.next_raw
            if Messages.next_raw is None:
                raise RuntimeError("network reached")
            return Messages.next_raw

        return MessageStreamManager(request)


class AsyncMessages:
    async def create(self, **kwargs: Any) -> Any:
        raise RuntimeError("network reached")

    def stream(self, **kwargs: Any) -> Any:
        async def request() -> Any:
            if Messages.next_raw is None:
                raise RuntimeError("network reached")
            return Messages.next_raw

        return AsyncMessageStreamManager(request())


@pytest.fixture(autouse=True)
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ("anthropic", "anthropic.resources", "anthropic.resources.messages",
             "anthropic.lib", "anthropic.lib.streaming")
    modules = {name: types.ModuleType(name) for name in names}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(modules[parent], child, module)
    resources = modules["anthropic.resources.messages"]
    resources.Messages = Messages  # type: ignore[attr-defined]
    resources.AsyncMessages = AsyncMessages  # type: ignore[attr-defined]
    streaming = modules["anthropic.lib.streaming"]
    streaming.MessageStreamManager = MessageStreamManager  # type: ignore[attr-defined]
    streaming.AsyncMessageStreamManager = AsyncMessageStreamManager  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic.types", None)
    monkeypatch.setattr(Messages, "next_raw", None)


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


@pytest.fixture
def hook(writer: CapsuleWriter) -> Any:
    h = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    h.install()
    yield h
    h.uninstall()


def records(writer: CapsuleWriter) -> list[dict[str, Any]]:
    path = writer.capsule_dir / "model-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_consumed_stream_records_the_final_message(
    hook: Any, writer: CapsuleWriter,
) -> None:
    raw = Messages.next_raw = RawStream(EVENTS)

    with Messages().stream(**REQUEST) as stream:
        assert list(stream) == EVENTS

    (record,) = records(writer)
    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Hello"
    assert choice["message"]["tool_calls"] == [
        {"id": "tu_1", "name": "lookup", "arguments": {"q": "x"}}
    ]
    assert choice["finish_reason"] == "tool_calls"
    assert record["gen_ai.usage.input_tokens"] == 3
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["gen_ai.response.id"] == "msg_1"
    assert record["extensions"][HELPER_EXT] == "messages.stream"
    assert COMPLETE_EXT not in record["extensions"]
    assert raw.closed


def test_leaving_early_records_what_was_delivered_without_reading_ahead(
    hook: Any, writer: CapsuleWriter,
) -> None:
    raw = Messages.next_raw = RawStream(EVENTS)

    with Messages().stream(**REQUEST) as stream:
        for event in stream:
            if event.type == "content_block_delta":
                break

    assert raw.pulled == 3 and raw.closed
    (record,) = records(writer)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hel"
    assert record["extensions"][COMPLETE_EXT] is False
    assert record["status"] == "success"


def test_an_error_mid_stream_is_raised_and_recorded(
    hook: Any, writer: CapsuleWriter,
) -> None:
    Messages.next_raw = RawStream(EVENTS[:3], error=ConnectionError("reset"))

    with pytest.raises(ConnectionError), Messages().stream(**REQUEST) as stream:
        list(stream)

    (record,) = records(writer)
    assert record["status"] == "error"
    assert record["error"]["type"] == "ConnectionError"
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hel"
    assert record["extensions"][COMPLETE_EXT] is False


def test_a_request_that_fails_is_recorded_as_an_error(
    hook: Any, writer: CapsuleWriter,
) -> None:
    Messages.next_raw = TimeoutError("slow")

    with pytest.raises(TimeoutError), Messages().stream(**REQUEST):
        pass

    (record,) = records(writer)
    assert record["status"] == "error"
    assert record["extensions"][HELPER_EXT] == "messages.stream"


def test_a_manager_that_is_never_entered_records_nothing(
    hook: Any, writer: CapsuleWriter,
) -> None:
    Messages().stream(**REQUEST)

    assert records(writer) == []


def test_the_async_helper_is_recorded(hook: Any, writer: CapsuleWriter) -> None:
    Messages.next_raw = AsyncRawStream(EVENTS)

    async def run() -> int:
        async with AsyncMessages().stream(**REQUEST) as stream:
            return len([e async for e in stream])

    assert asyncio.run(run()) == len(EVENTS)
    (record,) = records(writer)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "Hello"
    assert record["extensions"][HELPER_EXT] == "messages.stream"


def test_uninstall_restores_the_sdk_methods(writer: CapsuleWriter) -> None:
    originals = (Messages.stream, AsyncMessages.stream)
    h = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    h.install()
    assert (Messages.stream, AsyncMessages.stream) != originals
    h.uninstall()
    assert (Messages.stream, AsyncMessages.stream) == originals


# ── replay ───────────────────────────────────────────────────────────────────


def _captured(writer: CapsuleWriter) -> list[dict[str, Any]]:
    h = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    h.install()
    try:
        Messages.next_raw = RawStream(EVENTS)
        with Messages().stream(**REQUEST) as stream:
            list(stream)
    finally:
        h.uninstall()
    Messages.next_raw = None  # a request during replay now fails
    return records(writer)


def test_mocked_replay_serves_a_recorded_stream_helper_call(writer: CapsuleWriter) -> None:
    dispatcher = MockModelDispatcher(_captured(writer), events=ReplayEventLog(None))
    dispatcher.install()
    try:
        with Messages().stream(**REQUEST) as stream:
            assert stream.get_final_text() == "Hello"
    finally:
        dispatcher._patcher.restore()


def test_mocked_replay_serves_the_async_helper(writer: CapsuleWriter) -> None:
    dispatcher = MockModelDispatcher(_captured(writer), events=ReplayEventLog(None))
    dispatcher.install()

    async def run() -> list[str]:
        async with AsyncMessages().stream(**REQUEST) as stream:
            return [e.type async for e in stream]

    try:
        assert asyncio.run(run())[-1] == "message_stop"
    finally:
        dispatcher._patcher.restore()


def test_a_capsule_without_recorded_stream_calls_still_refuses_the_helper(
    writer: CapsuleWriter,
) -> None:
    """Captured before the helper was recorded: the queue holds only ``create``
    answers, and serving one here would hand the call another call's reply."""
    recorded = _captured(writer)
    del recorded[0]["extensions"][HELPER_EXT]
    dispatcher = MockModelDispatcher(recorded, events=ReplayEventLog(None))
    dispatcher.install()
    try:
        with pytest.raises(ReplayUnsupportedSurfaceError):
            Messages().stream(**REQUEST)
    finally:
        dispatcher._patcher.restore()


def test_the_recording_manager_is_still_the_sdk_type(hook: Any) -> None:
    Messages.next_raw = RawStream(EVENTS)

    assert isinstance(Messages().stream(**REQUEST), MessageStreamManager)
    pending = AsyncMessages().stream(**REQUEST)
    assert isinstance(pending, AsyncMessageStreamManager)
    pending._request.close()  # never entered, so never awaited


def test_the_beta_marker_manager_is_still_the_sdk_type() -> None:
    from novafabric.capture.hooks._anthropic import _mark_unserved

    stream = _mark_unserved(lambda: MessageStreamManager(None), "anthropic.beta.messages.stream")

    assert isinstance(stream(), MessageStreamManager)
