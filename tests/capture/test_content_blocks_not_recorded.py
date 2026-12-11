"""A reply block the capsule does not keep is named on the record and at replay.

Seen live on 2026-12-10: a Claude reply of ``thinking``, ``text``, ``tool_use`` was stored as
text and tool call only, and mocked replay served it back without saying a block was gone.
"""

from __future__ import annotations

import json
import logging
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.replay._dispatcher import _mock_anthropic_response

EXT = "io.novafabric.content_blocks_not_recorded"
SECRET = "chain of thought that must not be stored"


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


def record_of(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def reply(*content: Any) -> Any:
    return ns(id="m", model="claude-x", stop_reason="end_turn", content=list(content),
              usage=ns(input_tokens=1, output_tokens=2))


def capture(writer: CapsuleWriter, response: Any) -> dict[str, Any]:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: response, model="claude-x", messages=[], max_tokens=5)
    return record_of(writer)


THINKING = ns(type="thinking", thinking=SECRET, signature="sig")
TEXT = ns(type="text", text="ok")


def test_blocks_that_are_not_kept_are_counted_by_type_without_their_content(
    writer: CapsuleWriter,
) -> None:
    record = capture(writer, reply(THINKING, ns(type="redacted_thinking", data=SECRET), TEXT,
                                   THINKING))

    assert record["extensions"][EXT] == {"thinking": 2, "redacted_thinking": 1}
    assert SECRET not in json.dumps(record)


def test_a_reply_of_text_and_tool_use_carries_no_marker(writer: CapsuleWriter) -> None:
    record = capture(writer, reply(TEXT, ns(type="tool_use", id="t", name="f", input={})))

    assert EXT not in record["extensions"]


def test_a_streamed_reply_is_marked_too(writer: CapsuleWriter) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    events = [
        ns(type="message_start", message=ns(id="m", model="claude-x", usage=ns(input_tokens=1))),
        ns(type="content_block_start", index=0, content_block=ns(type="thinking")),
        ns(type="content_block_delta", index=0, delta=ns(type="thinking_delta", thinking=SECRET)),
        ns(type="content_block_start", index=1, content_block=ns(type="text", text="")),
        ns(type="content_block_delta", index=1, delta=ns(type="text_delta", text="ok")),
        ns(type="message_delta", delta=ns(stop_reason="end_turn"), usage=ns(output_tokens=2)),
    ]

    class Stream:
        """The shape of an SDK ``Stream``: an iterator with ``close``."""

        def __init__(self) -> None:
            self._events = iter(events)

        def __iter__(self) -> Any:
            return self

        def __next__(self) -> Any:
            return next(self._events)

        def close(self) -> None:
            return None

    stream = hook._intercept(lambda **kw: Stream(), model="claude-x", messages=[],
                             max_tokens=5, stream=True)
    assert len(list(stream)) == len(events)
    record = record_of(writer)

    assert record["extensions"][EXT] == {"thinking": 1}
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "ok"
    assert SECRET not in json.dumps(record)


def test_replay_says_that_the_served_reply_is_missing_blocks(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    record = capture(writer, reply(THINKING, TEXT))

    with caplog.at_level(logging.WARNING):
        served = _mock_anthropic_response(record)

    assert [block.type for block in served.content] == ["text"]
    assert "thinking" in caplog.text


def test_replay_of_a_complete_record_is_quiet(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    record = capture(writer, reply(TEXT))

    with caplog.at_level(logging.WARNING):
        _mock_anthropic_response(record)

    assert caplog.text == ""
