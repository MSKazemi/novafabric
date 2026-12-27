"""Model, usage, finish reason and failure that a reply states are not lost.

Through the OpenAI and Anthropic SDK hooks and on raw HTTP (``httpx``). Every value is the
provider's own; one it did not send stays absent.
"""

from __future__ import annotations

import json
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.cost.pricing_catalog import measured_tokens
from novafabric.replay._contract import is_replayable_model_call
from novafabric.replay._dispatcher import _openai_chat_payload

httpx = pytest.importorskip("httpx")

SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())
HOST = "https://api.openai.com/v1"


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


def _record(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    jsonschema.validate(record, SCHEMA)
    return record


def ns(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: ns(v) for k, v in value.items()})
    if isinstance(value, list):
        return [ns(v) for v in value]
    return value


def _sdk_chat(writer: CapsuleWriter, reply: Any, **kwargs: Any) -> Any:
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    return hook._intercept(lambda **kw: reply, "", model="m", messages=[], **kwargs)


def _wire(
    writer: CapsuleWriter, body: Any, *, url: str = f"{HOST}/chat/completions",
    method: str = "POST",
) -> dict[str, Any]:
    """One raw ``httpx`` call answered 200 with *body* (a JSON value, or SSE events)."""
    if isinstance(body, tuple):
        content = "".join(
            f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in body).encode()
        headers = {"content-type": "text/event-stream"}
    else:
        content, headers = json.dumps(body).encode(), {"content-type": "application/json"}
    token = install_all(writer, "0" * 16)
    try:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=content, headers=headers))
        with httpx.Client(transport=transport) as client:
            client.request(method, url, json={"model": "m"} if method == "POST" else None)
    finally:
        uninstall_all(token)
    return _record(writer)


# ── finish reasons outside the OpenAI vocabulary ─────────────────────────────

OTHER_SPELLINGS = [
    ("model_length", "length"),
    ("eos", "stop"),
    ("insufficient_system_resource", "error"),
    ("aborted", "error"),
]


def _completion(finish: str) -> Any:
    return ns({"id": "c1", "model": "m", "usage": None, "choices": [
        {"index": 0, "finish_reason": finish,
         "message": {"role": "assistant", "content": "hi", "tool_calls": None}}]})


@pytest.mark.parametrize(("raw", "canonical"), OTHER_SPELLINGS)
def test_sdk_maps_the_finish_reason_and_replay_serves_the_providers_own(
    writer: CapsuleWriter, raw: str, canonical: str
) -> None:
    _sdk_chat(writer, _completion(raw))
    record = _record(writer)
    assert record["gen_ai.response.finish_reasons"] == [canonical]
    assert record["gen_ai.response.choices"][0]["finish_reason"] == canonical
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == [raw]
    assert _openai_chat_payload(record)["choices"][0]["finish_reason"] == raw


# ── usage a provider reports under its own name ──────────────────────────────


def test_groq_stream_usage_through_the_sdk_hook(writer: CapsuleWriter) -> None:
    usage = {"prompt_tokens": 6, "completion_tokens": 8, "total_tokens": 14}
    chunks = [
        ns({"id": "c1", "model": "m", "usage": None, "choices": [
            {"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]}),
        types.SimpleNamespace(
            id="c1", model="m", usage=None, choices=[], x_groq={"id": "r", "usage": usage}),
    ]
    list(_sdk_chat(writer, iter(chunks), stream=True))
    record = _record(writer)
    assert record["nova.usage"] == {"input_tokens": 6, "output_tokens": 8, "total_tokens": 14}
    assert record["gen_ai.usage.input_tokens"] == 6
    assert record["gen_ai.usage.output_tokens"] == 8


def test_groq_stream_usage_on_raw_http(writer: CapsuleWriter) -> None:
    chunk = {"object": "chat.completion.chunk", "model": "m",
             "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
             "x_groq": {"usage": {"prompt_tokens": 6, "completion_tokens": 8}}}
    record = _wire(writer, (chunk, "[DONE]"),
                   url="https://api.groq.com/openai/v1/chat/completions")
    assert record["nova.usage"] == {"input_tokens": 6, "output_tokens": 8}
    assert record["gen_ai.usage.output_tokens"] == 8


@pytest.mark.parametrize(
    ("usage", "field", "count"),
    [
        ({"reasoning_tokens": 90}, "reasoning_tokens", 90),  # Perplexity
        ({"prompt_tokens_details": {"cache_write_tokens": 3}}, "cache_write_tokens", 3),
    ],
    ids=["perplexity-reasoning", "openrouter-cache-write"],
)
def test_provider_usage_counts_are_named_usage(
    writer: CapsuleWriter, usage: dict[str, Any], field: str, count: int
) -> None:
    body = {"object": "chat.completion", "model": "m", "choices": [],
            "usage": {"prompt_tokens": 5, "completion_tokens": 9, **usage}}
    block = _wire(writer, body)["nova.usage"]
    assert block[field] == count
    assert "extra" not in block


def test_the_reasoning_detail_wins_over_a_top_level_count(writer: CapsuleWriter) -> None:
    body = {"object": "chat.completion", "model": "m", "choices": [],
            "usage": {"prompt_tokens": 5, "completion_tokens": 99, "reasoning_tokens": 0,
                      "completion_tokens_details": {"reasoning_tokens": 90}}}
    block = _wire(writer, body)["nova.usage"]
    assert block["reasoning_tokens"] == 90  # SGLang sends 0 at the top by default
    assert "extra" not in block


# ── an error inside an HTTP 200 reply ────────────────────────────────────────

ERROR = {"code": 502, "message": "quoted prompt text"}
ERROR_REPLIES: list[tuple[str, Any, str]] = [
    ("error-body", {"error": ERROR, "user_id": "u"}, "502"),
    ("anthropic-envelope",
     {"type": "error", "error": {"type": "overloaded_error", "message": "m"}},
     "overloaded_error"),
    ("choice-error", {"object": "chat.completion", "model": "m", "choices": [
        {"index": 0, "finish_reason": "error", "error": ERROR,
         "message": {"role": "assistant", "content": "part"}}]}, "502"),
    ("failed-response", {"object": "response", "status": "failed", "model": "m",
                         "error": {"code": "server_error", "message": "m"}}, "server_error"),
    ("chat-sse", ({"object": "chat.completion.chunk", "model": "m", "error": ERROR,
                   "choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]},), "502"),
    ("anthropic-sse",
     ({"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 1}}},
      {"type": "error", "error": {"type": "overloaded_error", "message": "m"}}),
     "overloaded_error"),
    ("responses-sse-event",
     ({"type": "error", "code": "rate_limit_exceeded", "message": "m"},), "rate_limit_exceeded"),
    ("responses-sse-failed",
     ({"type": "response.failed", "response": {
         "object": "response", "status": "failed", "model": "m", "error": None}},),
     "ResponseError"),
    ("groq-x-groq-error",
     ({"object": "chat.completion.chunk", "model": "m", "choices": [],
       "x_groq": {"error": "over capacity"}},), "ResponseError"),
]


@pytest.mark.parametrize(
    ("body", "kind"), [r[1:] for r in ERROR_REPLIES], ids=[r[0] for r in ERROR_REPLIES])
def test_an_error_inside_a_200_reply_is_a_failed_call(
    writer: CapsuleWriter, body: Any, kind: str
) -> None:
    record = _wire(writer, body)
    assert record["status"] == "error"
    assert record["error"] == {
        "type": kind, "message": "the HTTP 200 reply reports an error", "traceback_ref": None}
    assert is_replayable_model_call(record)  # the recorded bytes are still served


@pytest.mark.parametrize(
    ("body", "method"),
    [
        ({"object": "response", "status": "completed", "model": "m", "error": None,
          "output": []}, "POST"),
        ({"object": "chat.completion", "model": "m", "choices": [], "error": None}, "POST"),
        # A resource that reports an earlier job's failure: this call succeeded.
        ({"object": "fine_tuning.job", "status": "failed", "error": ERROR}, "POST"),
        ({"name": "operations/1", "done": True, "error": ERROR}, "POST"),
        ({"object": "response", "status": "failed", "model": "m", "error": ERROR}, "GET"),
    ],
    ids=["completed-response", "null-error", "job-resource", "operation", "read-back"],
)
def test_a_reply_that_is_not_a_failed_call_stays_a_success(
    writer: CapsuleWriter, body: dict[str, Any], method: str
) -> None:
    record = _wire(writer, body, url=f"{HOST}/things/1", method=method)
    assert record["status"] == "success"
    assert "error" not in record


# ── Responses and legacy completions on raw HTTP ─────────────────────────────


def _response(status: str = "completed", **extra: Any) -> dict[str, Any]:
    return {
        "object": "response", "model": "gpt-5-2026-01-01", "status": status,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}],
        "usage": {"input_tokens": 5, "output_tokens": 9, "total_tokens": 14,
                  "input_tokens_details": {"cached_tokens": 4}},
        **extra,
    }


RESPONSE_USAGE = {
    "input_tokens": 5, "output_tokens": 9, "total_tokens": 14, "cached_tokens": 4}


@pytest.mark.parametrize(
    ("body", "finish"),
    [
        (_response(), "stop"),
        (_response("incomplete", incomplete_details={"reason": "max_output_tokens"}), "length"),
        (_response(output=[{"type": "function_call", "name": "f", "call_id": "1",
                            "arguments": "{}"}]), "tool_calls"),
        (({"type": "response.created",
           "response": {"object": "response", "model": "gpt-5-2026-01-01",
                        "status": "in_progress", "output": [], "usage": None}},
          {"type": "response.completed", "response": _response()}), "stop"),
    ],
    ids=["completed", "incomplete", "tool-call", "sse"],
)
def test_raw_responses_keep_model_usage_and_finish_reason(
    writer: CapsuleWriter, body: Any, finish: str
) -> None:
    record = _wire(writer, body, url=f"{HOST}/responses")
    assert record["gen_ai.response.model"] == "gpt-5-2026-01-01"
    assert record["nova.usage"] == RESPONSE_USAGE
    assert record["gen_ai.usage.input_tokens"] == 5
    assert record["gen_ai.usage.output_tokens"] == 9
    assert record["gen_ai.response.finish_reasons"] == [finish]


def test_an_unknown_incomplete_reason_records_no_finish_reason(writer: CapsuleWriter) -> None:
    body = _response("incomplete", incomplete_details={"reason": "something_new"})
    record = _wire(writer, body, url=f"{HOST}/responses")
    assert "gen_ai.response.finish_reasons" not in record


def test_reading_a_stored_response_back_counts_no_usage(writer: CapsuleWriter) -> None:
    record = _wire(writer, _response(), url=f"{HOST}/responses/resp_1", method="GET")
    assert record["gen_ai.response.model"] == "gpt-5-2026-01-01"
    assert record["nova.usage"] == {}
    assert measured_tokens(record) == (None, None)


@pytest.mark.parametrize(
    "body",
    [
        _response(output=[{"type": "custom_tool_call", "name": "f", "call_id": "1",
                           "input": "x"}]),
        _response(output=[{"type": "computer_call", "call_id": "1"}]),
        _response("incomplete", incomplete_details={"reason": "max_output_tokens"},
                  output=[{"type": "function_call", "name": "f", "call_id": "1",
                           "arguments": "{"}]),
    ],
    ids=["custom-tool-call", "computer-call", "cut-function-call"],
)
def test_raw_responses_record_the_finish_reason_the_sdk_hook_records(
    tmp_path: Path, body: dict[str, Any]
) -> None:
    records = []
    for run_id in ("01HXAY7M5JZ8R7K4P9DPBYK2WA", "01HXAY7M5JZ8R7K4P9DPBYK2WB"):
        w = CapsuleWriter(run_id=run_id, base_dir=tmp_path)
        w.open()
        records.append(w)
    raw = _wire(records[0], body, url=f"{HOST}/responses")
    hook = OpenAIHook(writer=records[1], parent_span_id="0" * 16)
    hook._intercept_surface("responses", lambda **kw: ns(body), "", {"model": "m"})
    sdk = _record(records[1])
    assert raw["gen_ai.response.finish_reasons"] == sdk["gen_ai.response.finish_reasons"]


def test_cancelling_a_stored_response_counts_no_usage(writer: CapsuleWriter) -> None:
    record = _wire(writer, _response(), url=f"{HOST}/responses/resp_1/cancel")
    assert record["gen_ai.response.model"] == "gpt-5-2026-01-01"
    assert record["nova.usage"] == {}
    assert measured_tokens(record) == (None, None)


@pytest.mark.parametrize("streamed", [False, True], ids=["buffered", "sse"])
def test_raw_legacy_completions_keep_model_usage_and_finish_reason(
    writer: CapsuleWriter, streamed: bool
) -> None:
    body: Any = {
        "object": "text_completion", "model": "gpt-3.5-turbo-instruct",
        "choices": [{"index": 0, "text": "hi", "finish_reason": "length"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 9},
    }
    record = _wire(writer, (body, "[DONE]") if streamed else body, url=f"{HOST}/completions")
    assert record["gen_ai.response.model"] == "gpt-3.5-turbo-instruct"
    assert record["nova.usage"] == {"input_tokens": 5, "output_tokens": 9}
    assert record["gen_ai.response.finish_reasons"] == ["length"]


# ── a cut Anthropic SDK stream ───────────────────────────────────────────────


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "exhausted"])
def test_a_cut_anthropic_stream_records_no_output_count(
    writer: CapsuleWriter, closed: bool
) -> None:
    events = [
        ns({"type": "message_start", "message": {
            "id": "msg_1", "model": "claude-x",
            "usage": {"input_tokens": 3, "output_tokens": 1}}}),
        ns({"type": "content_block_start", "index": 0,
            "content_block": {"type": "text", "text": "hi"}}),
    ]
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    stream = hook._intercept(lambda **kw: iter(events), model="m", messages=[], stream=True)
    if closed:
        next(stream)
        stream.close()
    else:
        list(stream)
    record = _record(writer)
    assert record["nova.usage"] == {"input_tokens": 3}
    assert measured_tokens(record) == (3, None)
