"""A model call records the request as it was sent, not as it looks later.

A streamed call is recorded when its stream ends. A chat loop that keeps one
history list appends the reply to it while reading, so a record built from the
live list holds messages the provider never received, and mocked replay then
reports a changed request for a call that did not change.
"""

from __future__ import annotations

import asyncio
from typing import Any

from capture.test_anthropic_stream_helper import EVENTS, Messages, RawStream, fake_sdk, hook
from capture.test_sdk_stream_capture import CHUNKS, FakeAsyncStream, FakeStream, records, writer
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._otel_genai import request_snapshot

__all__ = ["fake_sdk", "hook", "writer"]  # fixtures

_QUESTION = {"role": "user", "content": "hi"}


def _talk_over(history: list[dict[str, Any]], stream: Any) -> None:
    """What a chat loop does to its own history while it reads the reply."""
    history.append({"role": "assistant", "content": ""})
    for _ in stream:
        history[-1]["content"] += "x"
    history[0]["content"] = "edited"


def test_streamed_chat_keeps_the_messages_that_were_sent(writer: CapsuleWriter) -> None:
    openai = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    history = [dict(_QUESTION)]
    stream = openai._intercept(
        lambda **kw: FakeStream(CHUNKS), "", model="m", messages=history, stream=True
    )
    _talk_over(history, stream)
    (record,) = records(writer)
    assert record["gen_ai.request.messages"] == [_QUESTION]


def test_streamed_responses_call_keeps_the_input_that_was_sent(writer: CapsuleWriter) -> None:
    openai = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    history = [dict(_QUESTION)]
    stream = openai._intercept_surface(
        "responses", lambda **kw: FakeStream([]), "",
        {"model": "m", "input": history, "stream": True},
    )
    _talk_over(history, stream)
    (record,) = records(writer)
    assert record["gen_ai.request.messages"] == [_QUESTION]


def test_streamed_anthropic_call_keeps_the_messages_that_were_sent(
    writer: CapsuleWriter,
) -> None:
    anthropic = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    history = [dict(_QUESTION)]

    async def create(**kwargs: Any) -> FakeAsyncStream:
        return FakeAsyncStream([])

    async def run() -> None:
        stream = await anthropic._intercept_async(
            create, {"model": "claude-x", "max_tokens": 5, "messages": history, "stream": True}
        )
        history.append({"role": "assistant", "content": "later"})
        async for _ in stream:
            pass

    asyncio.run(run())
    (record,) = records(writer)
    assert record["gen_ai.request.messages"] == [_QUESTION]


def test_the_stream_helper_keeps_the_messages_that_were_sent(
    hook: Any, writer: CapsuleWriter
) -> None:
    Messages.next_raw = RawStream(EVENTS)
    history = [dict(_QUESTION)]
    with Messages().stream(model="claude-x", max_tokens=5, messages=history) as stream:
        _talk_over(history, stream)
    (record,) = records(writer)
    assert record["gen_ai.request.messages"] == [_QUESTION]


def test_a_snapshot_copies_containers_and_consumes_no_iterator() -> None:
    tools: list[dict[str, Any]] = [{"name": "f"}]
    pending = iter([_QUESTION])
    loop: list[Any] = []
    loop.append(loop)
    kwargs = {"tools": tools, "messages": pending, "metadata": loop, "stop": ("a", "b")}

    sent = request_snapshot(kwargs)
    tools[0]["name"] = "changed"

    assert sent["tools"] == [{"name": "f"}]
    assert sent["messages"] is pending and next(pending) == _QUESTION
    assert sent["metadata"] is not loop and sent["metadata"][0] is sent["metadata"]
    assert sent["stop"] == ("a", "b")
