"""A replayed Responses API stream has the event sequence that was delivered.

Capture records the event type names, their order and which rebuilt output item each
belongs to; no content. Replay rebuilds the events from the record and puts them in that
order. A record that does not say, or an order the record cannot fill, is served with the
generated sequence.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.capture.hooks import _stream_fragments
from novafabric.capture.hooks._openai import responses_choice
from novafabric.capture.hooks._sdk_streams import (
    OpenAIResponsesStreamAccumulator,
    attach_stream_fragments,
)
from novafabric.replay._dispatcher import _responses_events
from novafabric.replay._stream_bytes import StreamPlan

pytest.importorskip("openai")

EXT = _stream_fragments.STREAM_FRAGMENTS_EXT


def _message(text: str) -> dict[str, Any]:
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def _call(n: int, arguments: str) -> dict[str, Any]:
    return {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": "f",
            "arguments": arguments, "status": "completed"}


def _completed(*output: dict[str, Any]) -> dict[str, Any]:
    return {"type": "response.completed",
            "response": {"id": "r", "model": "m", "status": "completed", "output": list(output)}}


def _text(index: int, delta: str) -> dict[str, Any]:
    return {"type": "response.output_text.delta", "output_index": index, "delta": delta}


def _arguments(index: int, delta: str) -> dict[str, Any]:
    return {"type": "response.function_call_arguments.delta", "output_index": index,
            "delta": delta}


def _item(kind: str, index: int, item: dict[str, Any]) -> dict[str, Any]:
    return {"type": f"response.output_item.{kind}", "output_index": index, "item": item}


def _record(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The parts of a model-call record capture writes for a stream of *events*."""
    accumulator = OpenAIResponsesStreamAccumulator()
    for event in events:
        accumulator.add(event)
    choice, _ = responses_choice(accumulator.response())
    assert choice is not None
    record: dict[str, Any] = {
        "nova.streaming": {"streamed": True, "chunk_count": len(events)},
        "gen_ai.response.choices": [choice],
    }
    attach_stream_fragments(record, accumulator)
    return record


def _served(record: dict[str, Any], *, partial: bool = False) -> tuple[list[Any], StreamPlan]:
    plan = StreamPlan(record)
    return _responses_events(record, partial=partial, plan=plan), plan


def _types(events: list[Any]) -> list[str]:
    return [event.type for event in events]


#: A stream that skipped the content-part and ``.done`` events replay would generate.
SPARSE = [
    {"type": "response.created", "response": {"id": "r", "model": "m"}},
    _item("added", 0, _message("")),
    _text(0, "Hel"),
    _text(0, "lo"),
    _completed(_message("Hello")),
]


def test_the_delivered_event_sequence_is_served() -> None:
    events, plan = _served(_record(SPARSE))

    assert _types(events) == [event["type"] for event in SPARSE]
    assert [event.sequence_number for event in events] == list(range(len(SPARSE)))
    assert [e.delta for e in events if e.type == "response.output_text.delta"] == ["Hel", "lo"]
    assert plan.outcome() == "exact"


def test_events_of_an_item_the_record_does_not_hold_are_left_out() -> None:
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "s3cr3t"}
    events = [
        SPARSE[0],
        _item("added", 0, reasoning),
        {"type": "response.reasoning_summary_text.delta", "output_index": 0, "delta": "s3cr3t"},
        _item("done", 0, reasoning),
        _item("added", 1, _message("")),
        _text(1, "ok"),
        _completed(reasoning, _message("ok")),
    ]
    record = _record(events)

    served, plan = _served(record)

    assert _types(served) == ["response.created", "response.output_item.added",
                              "response.output_text.delta", "response.completed"]
    # The item's place in the rebuilt response, which holds no reasoning item.
    assert [e.output_index for e in served[1:3]] == [0, 0]
    assert "s3cr3t" not in str(record)
    assert plan.outcome() == "other_chunks"


def test_the_record_holds_names_and_numbers_only() -> None:
    recorded = _record(SPARSE)["extensions"][EXT]["events"]

    assert recorded == [
        ["response.created", None, 1],
        ["response.output_item.added", 0, 1],
        ["response.output_text.delta", 0, 2],
        ["response.completed", None, 1],
    ]


def test_interleaved_tool_calls_are_served_interleaved() -> None:
    events = [
        SPARSE[0],
        _item("added", 0, _call(1, "")),
        _item("added", 1, _call(2, "")),
        _arguments(0, '{"a":'),
        _arguments(1, '{"b":'),
        _arguments(0, "1}"),
        _arguments(1, "2}"),
        _item("done", 0, _call(1, '{"a":1}')),
        _item("done", 1, _call(2, '{"b":2}')),
        _completed(_call(1, '{"a":1}'), _call(2, '{"b":2}')),
    ]

    served, plan = _served(_record(events))

    assert _types(served) == [event["type"] for event in events]
    assert [(e.output_index, e.delta) for e in served if e.type.endswith(".delta")] == [
        (0, '{"a":'), (1, '{"b":'), (0, "1}"), (1, "2}")]
    assert plan.outcome() == "exact"


def test_a_stream_that_stopped_part_way_serves_what_arrived() -> None:
    events = [SPARSE[0], _text(0, "hi"),
              {"type": "error", "code": "server_error", "message": "x", "sequence_number": 7}]
    record = _record(events)
    record["extensions"]["io.novafabric.stream_error_event"] = events[-1]

    served, _ = _served(record, partial=True)

    assert _types(served) == ["response.created", "response.output_text.delta", "error"]
    assert served[-1].sequence_number == 7


GENERATED = [
    "response.created", "response.output_item.added", "response.content_part.added",
    "response.output_text.delta", "response.output_text.done", "response.content_part.done",
    "response.output_item.done", "response.completed",
]


def test_a_record_that_does_not_say_is_served_as_before() -> None:
    record = _record(SPARSE)
    del record["extensions"][EXT]["events"]

    served, _ = _served(record)

    assert _types(served) == [*GENERATED[:4], "response.output_text.delta", *GENERATED[4:]]


def test_an_order_the_record_cannot_fill_is_not_followed() -> None:
    """A redacted reply no longer has the recorded pieces."""
    record = _record(SPARSE)
    record["gen_ai.response.choices"][0]["message"]["content"] = "[REDACTED]"

    served, plan = _served(record)

    assert _types(served) == GENERATED
    assert plan.outcome() == "differs"


@pytest.mark.parametrize(
    "order",
    [
        "nonsense",
        [],
        [["response.output_text.delta", 0]],
        [["response.created", None, 10**12]],
        [["response.created", None, 1], ["response.completed", None, 1]],  # no text
    ],
)
def test_an_order_capture_would_not_write_is_not_followed(order: Any) -> None:
    record = _record(SPARSE)
    record["extensions"][EXT]["events"] = order

    served, _ = _served(record)

    assert "response.content_part.added" in _types(served)
    assert "".join(
        e.delta for e in served if e.type == "response.output_text.delta") == "Hello"


@pytest.mark.parametrize(
    "output",
    [[_call(1, "{}"), _message("ok")], [_message("o"), _message("k")]],
    ids=["call-before-message", "two-messages"],
)
def test_an_order_the_rebuilt_response_cannot_keep_is_not_recorded(
    output: list[dict[str, Any]],
) -> None:
    events = [SPARSE[0]]
    for index, item in enumerate(output):
        events.append(_item("added", index, item))
        if item["type"] == "message":
            events.append(_text(index, item["content"][0]["text"]))
    events.append(_completed(*output))

    assert "events" not in _record(events)["extensions"][EXT]


def test_the_recorded_order_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_stream_fragments, "MAX_EVENT_RUNS", 3)

    assert "events" not in _record(SPARSE)["extensions"][EXT]
