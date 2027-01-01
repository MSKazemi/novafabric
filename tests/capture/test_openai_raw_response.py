"""``with_raw_response`` on the OpenAI SDK records what holds no reply text.

The SDK returns an HTTP response wrapper, so the record had the request only: no
token counts, which left every non-streaming ``langchain-openai`` call without usage.
The reply is read from the wrapper's own ``parse()``, only when the SDK has already
read the body. Its text is stored only by a run that opted in (``forensic``), and no
replay queue serves the record either way.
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
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.replay._contract import model_queues, refused_surface

SURFACE = "io.novafabric.api_surface"
REPLY = "CANARY-REPLY"
REQUEST: dict[str, Any] = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


COMPLETION = ns(
    id="chatcmpl-1", model="m-1",
    usage={"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18},
    choices=[ns(index=0, finish_reason="tool_calls", message=ns(
        role="assistant", content=REPLY,
        tool_calls=[ns(id="t1", type="function",
                       function=ns(name="lookup", arguments=json.dumps({"q": REPLY})))],
    ))],
)
RESPONSE = ns(
    id="resp_1", model="m-1", status="failed", error=ns(code="server_error", message=REPLY),
    output=[], usage={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
)


class ApiResponse:
    """The SDK's wrapper: ``_content`` exists only once the body has been read."""

    def __init__(self, parsed: Any, *, read: bool = True) -> None:
        self.http_response = ns(**({"_content": b"{}"} if read else {}))
        self.parsed = parsed
        self.parse_calls = 0

    def parse(self) -> Any:
        self.parse_calls += 1
        return self.parsed


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


def _raw(**extra: Any) -> dict[str, Any]:
    return {**REQUEST, "extra_headers": {"X-Stainless-Raw-Response": "true"}, **extra}


def _record(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    jsonschema.validate(record, SCHEMA)
    return record


def _call(writer: CapsuleWriter, wrapper: Any, **kwargs: Any) -> dict[str, Any]:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    assert hook._intercept(lambda **kw: wrapper, "", **_raw(**kwargs)) is wrapper
    return _record(writer)


def test_the_counts_are_recorded_and_the_reply_is_not(writer: CapsuleWriter) -> None:
    record = _call(writer, ApiResponse(COMPLETION))

    assert record["nova.usage"] == {"input_tokens": 13, "output_tokens": 5, "total_tokens": 18}
    assert record["gen_ai.response.model"] == "m-1"
    assert record["gen_ai.response.id"] == "chatcmpl-1"
    assert record["gen_ai.response.finish_reasons"]
    assert record["gen_ai.response.choices"] == []
    assert record["extensions"][RESPONSE_NOT_RECORDED_EXT]
    assert REPLY not in json.dumps(record)


def test_a_forensic_run_records_the_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The level is the one the run started with, so it is set before the writer opens.
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()

    record = _call(writer, ApiResponse(COMPLETION))

    assert record["gen_ai.response.choices"][0]["message"]["content"] == REPLY
    assert RESPONSE_NOT_RECORDED_EXT not in record["extensions"]


def test_a_raw_response_record_is_never_served(
    writer: CapsuleWriter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    record = _call(writer, ApiResponse(COMPLETION))

    assert record["extensions"][SURFACE] == "openai.chat.completions.with_raw_response"
    assert not any(model_queues([record]).values())
    assert "with_raw_response" in str(refused_surface(record))


@pytest.mark.parametrize("wrapper", [ApiResponse(COMPLETION, read=False), ApiResponse("text")])
def test_a_body_that_is_unread_or_no_reply_is_left_alone(
    writer: CapsuleWriter, wrapper: ApiResponse,
) -> None:
    record = _call(writer, wrapper)

    assert record["gen_ai.response.choices"] == []
    assert record["extensions"][RESPONSE_NOT_RECORDED_EXT]
    assert record["nova.usage"] == {}
    assert wrapper.parse_calls == (0 if not hasattr(wrapper.http_response, "_content") else 1)


def test_a_streamed_body_is_never_parsed(writer: CapsuleWriter) -> None:
    wrapper = ApiResponse(COMPLETION)

    _call(writer, wrapper, stream=True)

    assert wrapper.parse_calls == 0


def test_a_failed_response_is_recorded_as_failed_without_its_message(
    writer: CapsuleWriter,
) -> None:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    wrapper = ApiResponse(RESPONSE)

    asyncio.run(hook._intercept_async(
        "responses", _async_returning(wrapper), "", _raw(input="hi")))
    record = _record(writer)

    assert record["status"] == "error"
    assert record["error"]["type"] == "server_error"
    assert record["extensions"][SURFACE] == "openai.responses.with_raw_response"
    assert REPLY not in json.dumps(record)


def _async_returning(value: Any) -> Any:
    async def call(**kwargs: Any) -> Any:
        return value

    return call
