"""``messages.with_raw_response.create`` records the reply, and replay still refuses it.

The SDK returns an HTTP response wrapper, so the record had the request only: no reply,
no usage and no word that anything was missing. The reply is now read from the wrapper's
own ``parse()`` (cached by the SDK, so the workload gets the same object), only when the
SDK has already read the body. A streamed body is left alone and the record says so.
Such a record is on its own API surface, which no replay queue serves: replay cannot
build the wrapper, and a served ``create`` must never be handed this reply.
"""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.replay._contract import model_queues
from novafabric.replay._servability import NOT_SERVABLE, classify

SURFACE = "io.novafabric.api_surface"
RAW_SURFACE = "anthropic.messages.with_raw_response"
REQUEST: dict[str, Any] = {
    "model": "claude-x", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}],
}
SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


MESSAGE = ns(
    id="msg_1", type="message", model="claude-x-1", stop_reason="tool_use",
    content=[ns(type="text", text="Hello"),
             ns(type="tool_use", id="tu_1", name="lookup", input={"q": "x"})],
    usage=ns(input_tokens=3, output_tokens=7,
             cache_read_input_tokens=13, cache_creation_input_tokens=11),
)


class HttpResponse:
    """An ``httpx`` response: ``_content`` exists only once the body has been read."""

    def __init__(self, read: bool) -> None:
        if read:
            self._content = b"{}"


class ApiResponse:
    def __init__(self, *, read: bool = True, parsed: Any = MESSAGE) -> None:
        self.http_response = HttpResponse(read)
        self.parsed = parsed
        self.parse_calls = 0

    def parse(self) -> Any:
        self.parse_calls += 1
        if isinstance(self.parsed, Exception):
            raise self.parsed
        return self.parsed


class AsyncApiResponse(ApiResponse):
    async def parse(self) -> Any:  # type: ignore[override]
        return super().parse()


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


def _raw_kwargs(**extra: Any) -> dict[str, Any]:
    return {**REQUEST, "extra_headers": {"X-Stainless-Raw-Response": "raw"}, **extra}


def _record(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    jsonschema.validate(record, SCHEMA)
    return record


def _call(writer: CapsuleWriter, response: Any, **extra: Any) -> Any:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    return hook._intercept(lambda **kw: response, **_raw_kwargs(**extra))


def _assert_full_reply(record: dict[str, Any]) -> None:
    (choice,) = record["gen_ai.response.choices"]
    assert choice["message"]["content"] == "Hello"
    assert choice["message"]["tool_calls"] == [
        {"id": "tu_1", "name": "lookup", "arguments": {"q": "x"}}]
    assert record["gen_ai.response.model"] == "claude-x-1"
    assert record["gen_ai.response.id"] == "msg_1"
    assert record["gen_ai.usage.input_tokens"] == 3
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["nova.usage"] == {
        "input_tokens": 3, "output_tokens": 7, "cached_tokens": 13, "cache_write_tokens": 11}
    assert record["extensions"][SURFACE] == RAW_SURFACE
    assert RESPONSE_NOT_RECORDED_EXT not in record["extensions"]


def test_a_raw_response_call_records_the_reply(writer: CapsuleWriter) -> None:
    response = ApiResponse()
    assert _call(writer, response) is response
    _assert_full_reply(_record(writer))


def test_an_async_raw_response_call_records_the_reply(writer: CapsuleWriter) -> None:
    response = AsyncApiResponse()

    async def create(**kwargs: Any) -> Any:
        return response

    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    assert asyncio.run(hook._intercept_async(create, _raw_kwargs())) is response
    _assert_full_reply(_record(writer))


def test_a_raw_response_record_is_never_served(writer: CapsuleWriter) -> None:
    _call(writer, ApiResponse())
    record = _record(writer)
    assert not any(model_queues([record]).values())
    assert classify([record]) == [NOT_SERVABLE]


@pytest.mark.parametrize(
    ("response", "extra"),
    [
        (ApiResponse(read=False), {}),  # with_streaming_response: the body is unread
        (ApiResponse(), {"stream": True}),  # raw SSE: parse() would hand out the stream
        (ApiResponse(parsed=ValueError("bad body")), {}),
        (ApiResponse(parsed="<html>"), {}),
        (object(), {}),
    ],
    ids=["unread", "streamed", "parse-raises", "not-a-message", "no-wrapper"],
)
def test_an_unreadable_raw_response_says_it_was_not_recorded(
    writer: CapsuleWriter, response: Any, extra: dict[str, Any],
) -> None:
    assert _call(writer, response, **extra) is response
    record = _record(writer)
    assert record["gen_ai.response.choices"] == []
    assert record["extensions"][RESPONSE_NOT_RECORDED_EXT]
    assert record["status"] == "success"


@pytest.mark.parametrize("extra", [{}, {"stream": True}], ids=["unread", "streamed"])
def test_a_body_the_workload_has_not_read_is_never_parsed(
    writer: CapsuleWriter, extra: dict[str, Any],
) -> None:
    response = ApiResponse(read=bool(extra))
    _call(writer, response, **extra)
    assert response.parse_calls == 0
