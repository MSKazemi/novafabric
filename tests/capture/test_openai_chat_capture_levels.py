"""What the OpenAI sync Chat Completions path records at each capture level today.

Characterization tests: they pin the current behaviour of one capture path (the
real ``openai`` SDK over an ``httpx.MockTransport``, with every capture hook
installed by :func:`~novafabric.capture.hooks.install_all`, into a real
:class:`~novafabric.capture.capsule.CapsuleWriter`) so that a later change to
what this path keeps has to change a test on purpose.

Today the capture level (``NOVA_CAPTURE_LEVEL``) does not change what this path
records: request messages, response text, tool-call arguments and SDK error
detail are stored at every level, as ``LEVEL_EFFECTS`` documents for wire-level
model calls. Each record is compared across levels with its volatile fields
(ids, timestamps, durations) masked.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.record_roles import LOGICAL_CALL_ID_EXT, RECORD_ROLE_EXT
from novafabric.policies.capture_level import LEVEL_EFFECTS, CaptureLevel

httpx = pytest.importorskip("httpx")
openai = pytest.importorskip("openai")

SPAN = "0" * 16
PROMPT = "characterization prompt text 4f1c"
SYSTEM = "characterization system text 77ad"
REPLY = "characterization reply text 9b02"
TOOL_ARGUMENT = "characterization tool argument 3e5a"
ERROR_DETAIL = "characterization error detail c0d4"

#: Every value ``NOVA_CAPTURE_LEVEL`` can take, plus unset and an unknown value.
LEVELS: tuple[str | None, ...] = (None, "minimal", "standard", "forensic", "air_gapped", "bogus")

MESSAGES = [
    {"role": "system", "content": SYSTEM},
    {"role": "user", "content": PROMPT},
]


def _completion(*, tool_call: bool = False) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": None if tool_call else REPLY}
    if tool_call:
        message["tool_calls"] = [{
            "id": "call_1", "type": "function",
            "function": {"name": "lookup", "arguments": json.dumps({"q": TOOL_ARGUMENT})},
        }]
    return {
        "id": "chatcmpl-char", "object": "chat.completion", "created": 1, "model": "gpt-4o",
        "choices": [{"index": 0, "message": message,
                     "finish_reason": "tool_calls" if tool_call else "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


def _client(handler: Callable[[Any], Any]) -> Any:
    return openai.OpenAI(
        api_key="sk-test", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None,
    call: Callable[[Any], Any], handler: Callable[[Any], Any],
) -> list[dict[str, Any]]:
    """Run *call* once under a real capture at *level*; return the model-call records."""
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    writer = CapsuleWriter(f"run-{level or 'unset'}", tmp_path / (level or "unset"))
    writer.open()
    token = install_all(writer, SPAN)
    try:
        call(_client(handler))
    finally:
        uninstall_all(token)
    text = (writer.capsule_dir / "model-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line]


def _masked(record: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(record))
    for key in ("model_call_id", "started_at", "finished_at", "duration_ms"):
        out.pop(key, None)
    out.get("extensions", {}).pop(LOGICAL_CALL_ID_EXT, None)
    return out


def _chat(client: Any) -> Any:
    return client.chat.completions.create(model="gpt-4o", messages=MESSAGES, stop=["END"])


def _ok(request: Any) -> Any:
    return httpx.Response(200, json=_completion())


def _tool_call(request: Any) -> Any:
    return httpx.Response(200, json=_completion(tool_call=True))


def _bad_request(request: Any) -> Any:
    return httpx.Response(400, json={"error": {"message": ERROR_DETAIL, "type": "invalid"}})


def _raising_chat(client: Any) -> None:
    with pytest.raises(openai.BadRequestError):
        _chat(client)


def test_level_effects_still_say_wire_model_calls_keep_content() -> None:
    """The documented effect these tests pin: the level does not gate model-call content."""
    assert "Wire-level model calls still store full prompts and responses" in (
        LEVEL_EFFECTS[CaptureLevel.STANDARD]
    )


@pytest.mark.parametrize("level", LEVELS)
def test_sync_chat_stores_request_and_reply_at_every_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    records = _capture(tmp_path, monkeypatch, level, _chat, _ok)

    roles = [r["extensions"][RECORD_ROLE_EXT] for r in records]
    assert roles == ["transport", "logical"]
    transport, logical = records
    assert logical["gen_ai.request.messages"] == MESSAGES
    assert logical["gen_ai.response.choices"] == [{
        "index": 0, "message": {"role": "assistant", "content": REPLY}, "finish_reason": "stop",
    }]
    assert logical["gen_ai.request.stop_sequences"] == ["END"]
    assert logical["gen_ai.usage.input_tokens"] == 7
    assert transport["gen_ai.request.messages"] == MESSAGES
    assert transport["gen_ai.response.choices"] == []


@pytest.mark.parametrize("level", LEVELS)
def test_sync_chat_stores_tool_call_arguments_at_every_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    records = _capture(tmp_path, monkeypatch, level, _chat, _tool_call)

    logical = records[-1]
    (choice,) = logical["gen_ai.response.choices"]
    assert choice["message"]["tool_calls"] == [
        {"id": "call_1", "name": "lookup", "arguments": {"q": TOOL_ARGUMENT}}
    ]
    assert choice["finish_reason"] == "tool_calls"


@pytest.mark.parametrize("level", LEVELS)
def test_sync_chat_error_detail_is_stored_at_every_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    records = _capture(tmp_path, monkeypatch, level, _raising_chat, _bad_request)

    logical = records[-1]
    assert logical["status"] == "error"
    assert logical["error"]["type"] == "BadRequestError"
    assert ERROR_DETAIL in logical["error"]["message"]
    assert ERROR_DETAIL in json.dumps(logical["extensions"]["io.novafabric.sdk_error"])
    assert logical["gen_ai.request.messages"] == MESSAGES


@pytest.mark.parametrize(
    ("call", "handler"),
    [(_chat, _ok), (_chat, _tool_call), (_raising_chat, _bad_request)],
    ids=["reply", "tool-call", "error"],
)
def test_sync_chat_records_are_identical_at_every_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    call: Callable[[Any], Any], handler: Callable[[Any], Any],
) -> None:
    """With ids and times masked, every level writes the same records."""
    by_level = {
        str(level): [_masked(r) for r in _capture(tmp_path, monkeypatch, level, call, handler)]
        for level in LEVELS
    }
    baseline = by_level["None"]
    assert len(baseline) == 2
    for level, records in by_level.items():
        assert records == baseline, level


def _stream_ok(request: Any) -> Any:
    chunk = {"id": "chatcmpl-char", "object": "chat.completion.chunk", "created": 1,
             "model": "gpt-4o"}
    events = [
        {**chunk, "choices": [{"index": 0, "finish_reason": None,
                               "delta": {"role": "assistant", "content": REPLY}}]},
        {**chunk, "choices": [{"index": 0, "finish_reason": "stop", "delta": {}}]},
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def _response_ok(request: Any) -> Any:
    return httpx.Response(200, json={
        "id": "resp_char", "object": "response", "created_at": 1, "model": "gpt-4o",
        "status": "completed", "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
        "output": [{
            "type": "message", "id": "msg_char", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": REPLY, "annotations": []}],
        }],
        "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10,
                  "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens_details": {"reasoning_tokens": 0}},
    })


def _streamed_chat(client: Any) -> None:
    for _chunk in client.chat.completions.create(model="gpt-4o", messages=MESSAGES, stream=True):
        pass


def _responses(client: Any) -> None:
    client.responses.create(model="gpt-4o", input=PROMPT)


def _async_client(handler: Callable[[Any], Any]) -> Any:
    return openai.AsyncOpenAI(
        api_key="sk-test", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _async_chat(_sync_client: Any) -> None:
    async def run() -> None:
        async with _async_client(_ok) as client:
            await client.chat.completions.create(model="gpt-4o", messages=MESSAGES)

    asyncio.run(run())


def _async_responses(_sync_client: Any) -> None:
    async def run() -> None:
        async with _async_client(_response_ok) as client:
            await client.responses.create(model="gpt-4o", input=PROMPT)

    asyncio.run(run())


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize(
    ("call", "handler"),
    [(_streamed_chat, _stream_ok), (_async_chat, _ok), (_responses, _response_ok),
     (_async_responses, _response_ok)],
    ids=["stream", "async-chat", "responses", "async-responses"],
)
def test_the_other_openai_paths_store_request_and_reply_at_every_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None,
    call: Callable[[Any], Any], handler: Callable[[Any], Any],
) -> None:
    stored = json.dumps(_capture(tmp_path, monkeypatch, level, call, handler))

    assert PROMPT in stored
    assert REPLY in stored
