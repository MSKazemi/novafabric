"""A streamed reply that broke, or that the caller stopped early, can end in the start
of a secret that no redaction rule matches. The record leaves that unfinished end out.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._broken_reply import finished_part, trim_broken_reply
from novafabric.capture.hooks._ollama import (
    OLLAMA_CHUNKS_EXT,
    OllamaAccumulator,
    apply_response,
)
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._sdk_streams import (
    CUT_TAIL_CHARS,
    RESPONSE_TRUNCATED_EXT,
    STREAM_COMPLETE_EXT,
)
from novafabric.capture.hooks._stream_body import STREAM_BODY_EXT
from novafabric.replay._bedrock_serve import _content_blocks

RUN_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
#: The first characters of a token: too few for any redaction rule.
PARTIAL_KEY = "sk-" + "proj-" + "Ab3dE6"


@pytest.mark.parametrize("text", [
    "", "Hel", "Hello", "The answer is", "capture-", "It is done. ", "Paris 22, Rome 25",
    "Checking the weather.", "你好，世界", "the password is ",
])
def test_an_ordinary_end_is_kept(text: str) -> None:
    assert finished_part(text, CUT_TAIL_CHARS) == text


@pytest.mark.parametrize(("text", "kept"), [
    (f"use {PARTIAL_KEY}", "use "),
    ("see postgres://admin:" + "hunt", "see "),
    ("password: " + "hunter", "password: "),
    ("Authorization: Bearer " + "abcdef", "Authorization: Bearer "),
    ('{"api_key":"' + "abcd", ""),
])
def test_an_end_that_could_start_a_secret_is_left_out(text: str, kept: str) -> None:
    assert finished_part(text, CUT_TAIL_CHARS) == kept


def test_at_most_the_tail_length_is_left_out() -> None:
    assert finished_part("x " + "a1" * 20, 10) == "x " + "a1" * 15


def _chunk(delta: dict[str, Any], finish: str | None = None) -> Any:
    choice = SimpleNamespace(index=0, delta=delta, finish_reason=finish)
    return SimpleNamespace(id="c1", model="m", usage=None, choices=[choice])


class _Stream:
    def __init__(self, chunks: list[Any], *, breaks: bool = False) -> None:
        self._chunks = list(chunks)
        self._breaks = breaks
        self.response = None

    def __iter__(self) -> _Stream:
        return self

    def __next__(self) -> Any:
        if self._chunks:
            return self._chunks.pop(0)
        if self._breaks:
            raise ConnectionError("stream dropped")
        raise StopIteration

    def close(self) -> None:
        pass


def _record(tmp_path: Path, chunks: list[Any], *, breaks: bool = False,
            read: int | None = None) -> dict[str, Any]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    stream = hook._intercept(
        lambda **kw: _Stream(chunks, breaks=breaks), "", model="m", messages=[], stream=True
    )
    if breaks:
        with pytest.raises(ConnectionError):
            list(stream)
    else:
        with stream as opened:
            for _ in range(len(chunks) if read is None else read):
                next(opened)
    line = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()[0]
    record: dict[str, Any] = json.loads(line)
    return record


def test_a_stream_the_caller_stops_leaves_no_start_of_a_secret(tmp_path: Path) -> None:
    chunks = [_chunk({"role": "assistant", "content": "the key is "}),
              _chunk({"content": PARTIAL_KEY}), _chunk({}, "stop")]
    record = _record(tmp_path, chunks, read=2)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "the key is "
    assert record["extensions"][STREAM_COMPLETE_EXT] is False
    assert "unfinished last word" in record["extensions"][RESPONSE_TRUNCATED_EXT]


def test_a_stream_that_breaks_trims_text_and_tool_arguments(tmp_path: Path) -> None:
    call = {"index": 0, "id": "call_1",
            "function": {"name": "f", "arguments": '{"api_key":"' + PARTIAL_KEY}}
    chunks = [_chunk({"role": "assistant", "content": f"calling with {PARTIAL_KEY}"}),
              _chunk({"tool_calls": [call]})]
    record = _record(tmp_path, chunks, breaks=True)
    message = record["gen_ai.response.choices"][0]["message"]
    assert message["content"] == "calling with "
    assert message["tool_calls"][0]["arguments"] == {"_unparsed": ""}
    assert PARTIAL_KEY not in json.dumps(record)


def test_a_reply_the_provider_finished_is_kept_whole(tmp_path: Path) -> None:
    chunks = [_chunk({"role": "assistant", "content": f"use {PARTIAL_KEY}"}),
              _chunk({}, "stop"), _chunk({})]
    record = _record(tmp_path, chunks, read=2)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == f"use {PARTIAL_KEY}"
    assert record["extensions"][STREAM_COMPLETE_EXT] is False
    assert RESPONSE_TRUNCATED_EXT not in record["extensions"]


def test_a_trimmed_ollama_reply_keeps_no_layout_of_the_delivered_one() -> None:
    acc = OllamaAccumulator("ollama.chat")
    acc.add({"model": "m", "done": False, "message": {
        "role": "assistant", "content": f"use {PARTIAL_KEY}", "thinking": f"is {PARTIAL_KEY}",
    }})
    record: dict[str, Any] = {"gen_ai.request.model": "m"}
    apply_response(record, acc, streamed=True, chunk_count=1, first_ms=1, complete=False)
    assert record["gen_ai.response.choices"][0]["message"]["content"] == "use "
    assert record["extensions"]["io.novafabric.ollama.thinking"] == "is "
    assert STREAM_BODY_EXT not in record["extensions"]
    assert OLLAMA_CHUNKS_EXT not in record["extensions"]


def test_a_trimmed_bedrock_layout_still_adds_up_to_the_text() -> None:
    record: dict[str, Any] = {
        "gen_ai.response.choices": [{"index": 0, "finish_reason": None, "message": {
            "role": "assistant", "content": f"one use {PARTIAL_KEY}",
        }}],
        "extensions": {"io.novafabric.bedrock.blocks": [
            {"type": "text", "chars": 4},
            {"type": "text", "chars": 4 + len(PARTIAL_KEY)},
        ]},
    }
    assert trim_broken_reply(record, max_chars=CUT_TAIL_CHARS)
    assert _content_blocks(record) == [{"text": "one "}, {"text": "use "}]
