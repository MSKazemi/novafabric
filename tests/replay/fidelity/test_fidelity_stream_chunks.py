"""A chunk or block without a compared string is served as it arrived, or not compared.

Registered in ``PREREGISTRATION-stream-followups.md``, part A. A real SDK reads a stream from
a loopback server, the run is captured and replayed, and the ``stream_bytes`` check must not
be equal for anything replay did not serve back.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.hooks._sdk_streams import (
    AnthropicStreamAccumulator,
    attach_stream_fragments,
)
from novafabric.replay._dispatcher import _anthropic_events
from novafabric.replay._fidelity import stream_bytes_check
from novafabric.replay._stream_bytes import StreamPlan

pytest.importorskip("openai")

from replay.test_stream_fragments_replay import (  # noqa: E402
    EXT,
    TEXT,
    _capture,
    _chat_events,
    _records,
    _replay,
    _Server,
    _sse_responses,
    env,
    server,
)

__all__ = ["env", "server"]

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

ARGUMENTS = ['{"city":', '"Paris"}']

#: Every delta (chat) or event type (Responses) the SDK hands the workload, in order: the
#: oracle for "served as it arrived". Read by nothing in NovaFabric.
SHAPE_AGENT = """
import json, os
import openai

client = openai.OpenAI(
    api_key="sk-test-not-a-key", base_url=os.environ["AGENT_URL"], max_retries=0
)
seen = []
if os.environ["AGENT_KIND"] == "chat":
    messages = [{"role": "user", "content": "q"}]
    for chunk in client.chat.completions.create(model="m", messages=messages, stream=True):
        for choice in chunk.choices:
            seen.append([choice.delta.model_dump(exclude_none=True), choice.finish_reason])
else:
    for event in client.responses.create(model="m", input="q", stream=True):
        seen.append(event.type)
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump(seen, handle)
"""


def _chunk(delta: dict[str, Any]) -> dict[str, Any]:
    return {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}


def _role_alone() -> list[dict[str, Any]]:
    events = _chat_events(ARGUMENTS)
    events[0] = _chunk({"role": "assistant"})
    return events


def _role_with_tool() -> list[dict[str, Any]]:
    events = _chat_events(ARGUMENTS)
    tool = events[1 + len(TEXT)]["choices"][0]["delta"]["tool_calls"]
    first = _chunk({"role": "assistant", "content": None, "tool_calls": tool})
    return [first, *events[2 + len(TEXT):]]


def _extra_field(field: str) -> list[dict[str, Any]]:
    events = _chat_events(ARGUMENTS)
    events.insert(1, _chunk({field: "hmm"}))
    return events


def _with_in_progress() -> list[dict[str, Any]]:
    events = _sse_responses(ARGUMENTS)
    events.insert(1, {**events[0], "type": "response.in_progress"})
    return [{**e, "sequence_number": i} for i, e in enumerate(events)]


@pytest.mark.parametrize(
    ("kind", "events"),
    [("chat", _role_alone), ("chat", _role_with_tool), ("responses", _with_in_progress)],
    ids=["role-alone", "role-with-tool-call", "responses-in-progress"],
)
def test_a_chunk_without_text_is_served_as_it_arrived(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server,
    kind: str, events: Any,
) -> None:
    env["agent"].write_text(SHAPE_AGENT)
    server.events = events()
    capsule = _capture(env, monkeypatch, kind)
    captured = json.loads(env["out"].read_text())
    env["out"].unlink()

    fidelity, check = _replay(env, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert json.loads(env["out"].read_text()) == captured
    assert check["equal"] is True, check
    assert fidelity["verdict"] == "faithful", fidelity


@pytest.mark.parametrize("field", ["reasoning_content", "refusal"])
def test_a_chunk_replay_does_not_serve_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, field: str
) -> None:
    server.events = _extra_field(field)
    capsule = _capture(env, monkeypatch, "chat")

    fidelity, check = _replay(env, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert check["equal"] is None, check
    assert "chunks or blocks" in check["note"]
    assert fidelity["verdict"] == "not_compared", fidelity


def test_a_record_without_the_chunk_kinds_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    server.events = _chat_events(ARGUMENTS)
    capsule = _capture(env, monkeypatch, "chat")
    (record,) = _records(capsule)
    del record["extensions"][EXT]["chunk_kinds_sha256"]
    (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")

    fidelity, check = _replay(env, capsule)

    assert check["equal"] is None, check
    assert fidelity["verdict"] == "not_compared", fidelity


# ── Anthropic Messages: thinking, signature and citation blocks ─────────────

MESSAGES_AGENT = """
import json, os
import anthropic

client = anthropic.Anthropic(
    api_key="sk-ant-test-not-a-key", max_retries=0,
    base_url=os.environ["AGENT_URL"].removesuffix("/v1"),
)
text = []
for event in client.messages.create(
    model="m", max_tokens=8, messages=[{"role": "user", "content": "q"}], stream=True
):
    if event.type == "content_block_delta" and event.delta.type == "text_delta":
        text.append(event.delta.text)
with open(os.environ["AGENT_OUT"], "w") as handle:
    json.dump({"text": "".join(text)}, handle)
"""

_CITATION = {
    "type": "char_location", "cited_text": "c", "document_index": 0,
    "document_title": "d", "start_char_index": 0, "end_char_index": 1,
}


def _block(index: int, block: dict[str, Any], *deltas: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"type": "content_block_start", "index": index, "content_block": block},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def _messages_events(extra: str) -> list[dict[str, Any]]:
    before: list[dict[str, Any]] = []
    if extra == "thinking":
        before = _block(
            0, {"type": "thinking", "thinking": "", "signature": ""},
            {"type": "thinking_delta", "thinking": "hmm"},
            {"type": "signature_delta", "signature": "c2ln"},
        )
    elif extra == "redacted_thinking":
        before = _block(0, {"type": "redacted_thinking", "data": "ZGF0YQ=="})
    deltas: list[dict[str, Any]] = [{"type": "text_delta", "text": piece} for piece in TEXT]
    if extra == "citation":
        deltas.append({"type": "citations_delta", "citation": _CITATION})
    message = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 0},
    }
    return [
        {"type": "message_start", "message": message},
        *before,
        *_block(1 if before else 0, {"type": "text", "text": ""}, *deltas),
        {"type": "message_delta",
         "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 2}},
        {"type": "message_stop"},
    ]


@pytest.mark.parametrize(
    ("extra", "verdict"),
    [("none", "faithful"), ("thinking", "not_compared"),
     ("redacted_thinking", "not_compared"), ("citation", "not_compared")],
)
def test_a_block_replay_does_not_serve_is_not_compared(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server,
    extra: str, verdict: str,
) -> None:
    pytest.importorskip("anthropic")  # not a dependency: the unit test below always runs
    env["agent"].write_text(MESSAGES_AGENT)
    server.events = _messages_events(extra)
    capsule = _capture(env, monkeypatch, "messages")
    assert json.loads(env["out"].read_text()) == {"text": "".join(TEXT)}

    fidelity, check = _replay(env, capsule)

    assert server.hits == 1, "the replay reached the server"
    assert check["equal"] is (True if extra == "none" else None), check
    assert fidelity["verdict"] == verdict, fidelity


@pytest.mark.parametrize(
    ("extra", "equal"),
    [("none", True), ("thinking", None), ("redacted_thinking", None), ("citation", None)],
)
def test_the_recorded_messages_stream_says_which_blocks_it_cannot_serve(
    extra: str, equal: bool | None
) -> None:
    """The same streams through the capture accumulator and the replay builder, no SDK."""
    accumulator = AnthropicStreamAccumulator()
    for event in _messages_events(extra):
        accumulator.add(event)
    record: dict[str, Any] = {
        "nova.streaming": {"streamed": True, "chunk_count": 9},
        "gen_ai.response.choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": "".join(TEXT)}}],
    }
    attach_stream_fragments(record, accumulator)
    plan = StreamPlan(record)

    _anthropic_events(record, plan=plan)

    check = stream_bytes_check([{"event": "stream_served", "bytes": plan.outcome()}])
    assert check is not None and check.equal is equal, check
