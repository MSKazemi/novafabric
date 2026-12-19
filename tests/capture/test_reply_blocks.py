"""At ``NOVA_CAPTURE_LEVEL=forensic``, reply blocks other than ``text`` / ``tool_use``
are kept and served back by replay. The default is in ``test_content_blocks_not_recorded.py``.

Seen live on 2026-12-10: a Claude reply of ``thinking``, ``text``, ``tool_use`` was stored as
text and tool call only. A kept block goes through the capsule's redaction like any other
response text, and is served only while it still is what was delivered: a signature covers
the block, so a changed one is withheld with the reason, never served corrupted.
"""

from __future__ import annotations

import json
import logging
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._reply_blocks import MAX_KEPT_BLOCKS
from novafabric.capture.secrets import SecretScannerV0
from novafabric.replay._dispatcher import _anthropic_events, _mock_anthropic_response
from novafabric.replay._intervention import InterventionSpec, apply_intervention

EXT = "io.novafabric.content_blocks"
NOT_RECORDED = "io.novafabric.content_blocks_not_recorded"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
SECRET = "sk-ant-api03-" + "Ab1_" * 10


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


def plain(value: Any) -> Any:
    """A served block (SDK model or attribute object) as JSON-shaped data."""
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_unset=True)
    if isinstance(value, types.SimpleNamespace):
        return {k: plain(v) for k, v in vars(value).items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


THINKING = {"type": "thinking", "thinking": "weigh it", "signature": "EqQB+c2ln/bmF0dXJl=="}
REDACTED = {"type": "redacted_thinking", "data": "ZGF0YQ=="}
SERVER_TOOL = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search",
               "input": {"query": "x"}}
TEXT = {"type": "text", "text": "ok"}
TOOL = {"type": "tool_use", "id": "toolu_1", "name": "f", "input": {"a": 1}}


def reply(*content: dict[str, Any]) -> Any:
    return ns(id="m", model="claude-x", stop_reason="end_turn",
              content=[ns(**block) for block in content],
              usage=ns(input_tokens=1, output_tokens=2))


def make_writer(tmp_path: Path, **kwargs: Any) -> CapsuleWriter:
    w = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path, **kwargs)
    w.open()
    return w


@pytest.fixture(autouse=True)
def opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    return make_writer(tmp_path)


def record_of(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = (writer.capsule_dir / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def capture(writer: CapsuleWriter, *content: dict[str, Any]) -> dict[str, Any]:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(lambda **kw: reply(*content), model="claude-x", messages=[], max_tokens=5)
    return record_of(writer)


def served(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [plain(block) for block in _mock_anthropic_response(record).content]


def test_every_block_is_served_back_in_its_place(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    content = [THINKING, REDACTED, TEXT, SERVER_TOOL, TOOL, THINKING]
    record = capture(writer, *content)

    with caplog.at_level(logging.WARNING):
        assert served(record) == content

    assert caplog.text == ""
    assert NOT_RECORDED not in record["extensions"]


def test_a_reply_of_thinking_only_is_served_without_an_added_text_block(
    writer: CapsuleWriter,
) -> None:
    assert served(capture(writer, THINKING)) == [THINKING]


def test_a_reply_of_text_and_tool_use_carries_no_kept_blocks(writer: CapsuleWriter) -> None:
    record = capture(writer, TEXT, TOOL)

    assert EXT not in record["extensions"]
    assert served(record) == [TEXT, TOOL]


def _streamed_events() -> list[Any]:
    def start(index: int, **block: Any) -> Any:
        return ns(type="content_block_start", index=index, content_block=ns(**block))

    def delta(index: int, **fields: Any) -> Any:
        return ns(type="content_block_delta", index=index, delta=ns(**fields))

    def stop(index: int) -> Any:
        return ns(type="content_block_stop", index=index)

    return [
        ns(type="message_start", message=ns(id="m", model="claude-x", usage=ns(input_tokens=1))),
        start(0, type="thinking", thinking="", signature=""),
        delta(0, type="thinking_delta", thinking="weigh it"),
        delta(0, type="signature_delta", signature=THINKING["signature"]),
        stop(0),
        start(1, type="redacted_thinking", data=REDACTED["data"]),
        stop(1),
        start(2, type="server_tool_use", id="srvtoolu_1", name="web_search", input={}),
        delta(2, type="input_json_delta", partial_json='{"query": "x"}'),
        stop(2),
        start(3, type="text", text=""),
        delta(3, type="text_delta", text="ok"),
        stop(3),
        ns(type="message_delta", delta=ns(stop_reason="end_turn"), usage=ns(output_tokens=2)),
    ]


def capture_stream(writer: CapsuleWriter, events: list[Any]) -> dict[str, Any]:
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

    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    stream = hook._intercept(lambda **kw: Stream(), model="claude-x", messages=[],
                             max_tokens=5, stream=True)
    assert len(list(stream)) == len(events)
    return record_of(writer)


def block_events(events: list[Any]) -> list[tuple[Any, ...]]:
    """``(type, index, block or delta)`` of the content events of a stream."""
    out = []
    for event in events:
        kind = event.type
        if kind.startswith("content_block"):
            held = getattr(event, "content_block", None) or getattr(event, "delta", None)
            out.append((kind, event.index, plain(held) if held is not None else None))
    return out


def test_a_streamed_reply_is_served_back_with_its_blocks(writer: CapsuleWriter) -> None:
    events = _streamed_events()
    record = capture_stream(writer, events)

    assert block_events(_anthropic_events(record)) == block_events(events)


def test_a_stream_cut_inside_a_thinking_block_serves_what_was_delivered(
    writer: CapsuleWriter,
) -> None:
    record = capture_stream(writer, _streamed_events()[:3])

    got = block_events(_anthropic_events(record, partial=True))

    assert [kind for kind, _, _ in got] == ["content_block_start", "content_block_delta"]
    assert got[1][2] == {"type": "thinking_delta", "thinking": "weigh it"}


def scan(writer: CapsuleWriter) -> None:
    SecretScannerV0(writer.capsule_dir, RUN_ID).scan_and_redact()


def test_a_secret_in_a_thinking_block_is_redacted_and_the_block_withheld(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    capture(writer, {**THINKING, "thinking": f"the key is {SECRET}"}, TEXT)
    scan(writer)
    record = record_of(writer)

    assert SECRET not in (writer.capsule_dir / "model-calls.jsonl").read_text()
    (entry,) = record["extensions"][EXT]
    assert "[REDACTED:anthropic-api-key]" in entry["block"]["thinking"]
    assert "sha256" not in entry, "a digest would commit to the secret"
    with caplog.at_level(logging.WARNING):
        assert served(record) == [TEXT]
    assert "thinking" in caplog.text and "redaction rule" in caplog.text


def test_a_block_changed_after_capture_is_withheld(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    record = capture(writer, THINKING, TEXT)
    record["extensions"][EXT][0]["block"]["thinking"] = "[masked]"

    with caplog.at_level(logging.WARNING):
        assert served(record) == [TEXT]

    assert "thinking" in caplog.text and "changed" in caplog.text


def test_a_signature_redaction_rewrites_is_withheld_not_served_corrupted(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    # A key with a known form: rules that match those still read a thinking signature.
    signature = "Eq+" + SECRET + "/Qk=="
    capture(writer, {**THINKING, "signature": signature}, TEXT)
    scan(writer)
    record = record_of(writer)
    assert signature not in json.dumps(record)

    with caplog.at_level(logging.WARNING):
        assert served(record) == [TEXT]

    assert "redaction rule" in caplog.text


def test_an_intact_signature_survives_the_capsule_scan(writer: CapsuleWriter) -> None:
    capture(writer, THINKING, REDACTED, TEXT)
    scan(writer)

    assert served(record_of(writer)) == [THINKING, REDACTED, TEXT]


@pytest.mark.parametrize(("at_start", "later", "kept"), [
    ("forensic", "standard", True), ("standard", "forensic", False),
])
def test_the_level_is_read_once_when_the_run_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    at_start: str, later: str, kept: bool,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", at_start)
    writer = make_writer(tmp_path)
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", later)

    hook._intercept(lambda **kw: reply(THINKING, TEXT), model="claude-x", messages=[],
                    max_tokens=5)

    assert (EXT in record_of(writer)["extensions"]) is kept


def test_a_policy_that_withholds_response_text_withholds_the_blocks(tmp_path: Path) -> None:
    writer = make_writer(tmp_path, content_policy=RunContentPolicy(ContentRetention.MINIMIZED))

    record = capture(writer, THINKING, REDACTED, {**TEXT, "text": "the answer"})

    stored = json.dumps(record)
    assert "the answer" not in stored
    for value in (THINKING["thinking"], THINKING["signature"], REDACTED["data"]):
        assert value not in stored
    assert EXT not in record["extensions"]
    assert f"extensions.{EXT}" in record["extensions"]["io.novafabric.content"]["withheld"]


def test_a_block_that_cannot_be_copied_is_counted_and_replay_says_so(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    response = reply(TEXT)
    response.content.insert(0, ns(type="container_upload", file=object()))
    hook._intercept(lambda **kw: response, model="claude-x", messages=[], max_tokens=5)
    record = record_of(writer)

    assert record["extensions"][NOT_RECORDED] == {"container_upload": 1}
    with caplog.at_level(logging.WARNING):
        assert served(record) == [TEXT]
    assert "container_upload" in caplog.text


def test_the_number_of_kept_blocks_is_bounded(writer: CapsuleWriter) -> None:
    record = capture(writer, *[REDACTED] * (MAX_KEPT_BLOCKS + 2))

    assert len(record["extensions"][EXT]) == MAX_KEPT_BLOCKS
    assert record["extensions"][NOT_RECORDED] == {"redacted_thinking": 2}


def test_a_capsule_captured_before_blocks_were_kept_still_replays_and_says_so(
    writer: CapsuleWriter, caplog: pytest.LogCaptureFixture,
) -> None:
    record = capture(writer, TEXT)
    record["extensions"][NOT_RECORDED] = {"thinking": 1}

    with caplog.at_level(logging.WARNING):
        assert served(record) == [TEXT]

    assert "thinking" in caplog.text


def test_a_replaced_response_does_not_carry_the_recorded_blocks(
    writer: CapsuleWriter,
) -> None:
    record = capture(writer, THINKING, TEXT)
    spec = InterventionSpec.model_validate({
        "target": {"stream": "model-calls", "event_index": 0},
        "replace_model_response": "something else",
    })

    (changed,), _, _ = apply_intervention(spec, [record], [])

    assert served(changed) == [{"type": "text", "text": "something else"}]
