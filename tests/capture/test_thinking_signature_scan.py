"""The ``signature`` of a thinking block is random base64, so the rules that know a key
only by its length and alphabet match it by chance. In a model-call record those rules
skip that one field; keys with a known prefix are still matched there, and every other
field is scanned with every rule."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.secrets import SecretScannerV0
from novafabric.replay._dispatcher import _mock_anthropic_response

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
EXT = "io.novafabric.content_blocks"
SECRET = "sk-ant-api03-" + "Ab1_" * 10
#: 40 and 32 alphanumerics between base64 punctuation: keys, to the shape-only rules.
RANDOM = "Eq+" + "aB3d" * 10 + "/" + "Zk9q" * 8 + "+Qk=="


def ns(**fields: Any) -> Any:
    return types.SimpleNamespace(**fields)


def thinking(signature: str = RANDOM, text: str = "weigh it") -> dict[str, Any]:
    return {"type": "thinking", "thinking": text, "signature": signature}


@pytest.fixture(autouse=True)
def opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_REPLY_BLOCKS", "1")


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    w.open()
    return w


def capture(
    writer: CapsuleWriter, *content: dict[str, Any], messages: list[Any] | None = None
) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    response = ns(id="m", model="claude-x", stop_reason="end_turn",
                  content=[ns(**block) for block in content],
                  usage=ns(input_tokens=1, output_tokens=2))
    hook._intercept(lambda **kw: response, model="claude-x", messages=messages or [],
                    max_tokens=5)


def scan(writer: CapsuleWriter) -> dict[str, Any]:
    return SecretScannerV0(writer.capsule_dir, RUN_ID).scan_and_redact()


def stored(writer: CapsuleWriter) -> str:
    return (writer.capsule_dir / "model-calls.jsonl").read_text()


def record_of(writer: CapsuleWriter) -> dict[str, Any]:
    (line,) = stored(writer).splitlines()
    return json.loads(line)


def served_types(record: dict[str, Any]) -> list[str]:
    return [block.type for block in _mock_anthropic_response(record).content]


def test_a_random_signature_survives_capture_scan_and_replay(writer: CapsuleWriter) -> None:
    capture(writer, thinking(), {"type": "text", "text": "ok"})
    before = stored(writer)

    proof = scan(writer)

    assert stored(writer) == before
    assert proof["findings"] == []
    record = record_of(writer)
    assert record["extensions"][EXT][0]["block"] == thinking()
    assert served_types(record) == ["thinking", "text"]


def test_a_signature_sent_back_in_the_request_survives(writer: CapsuleWriter) -> None:
    capture(writer, messages=[{"role": "assistant", "content": [thinking()]}])

    assert scan(writer)["findings"] == []
    assert record_of(writer)["gen_ai.request.messages"][0]["content"] == [thinking()]


def test_a_record_longer_than_one_scan_piece_keeps_its_signature(
    writer: CapsuleWriter,
) -> None:
    capture(writer, thinking(), messages=[{"role": "user", "content": "word " * 60_000}])

    assert scan(writer)["findings"] == []
    assert record_of(writer)["extensions"][EXT][0]["block"] == thinking()


@pytest.mark.parametrize("signature", [SECRET, f"{RANDOM}+{SECRET}"])
def test_a_known_key_inside_a_signature_is_redacted_and_the_block_withheld(
    writer: CapsuleWriter, signature: str,
) -> None:
    capture(writer, thinking(signature), {"type": "text", "text": "ok"}, messages=[
        {"role": "assistant", "content": [thinking(signature)]},
    ])

    proof = scan(writer)

    assert SECRET not in stored(writer)
    assert "anthropic-api-key" in {f["rule_id"] for f in proof["findings"]}
    record = record_of(writer)
    assert "sha256" not in record["extensions"][EXT][0]
    assert served_types(record) == ["text"]


def test_a_high_entropy_string_in_the_thinking_text_is_still_caught(
    writer: CapsuleWriter,
) -> None:
    capture(writer, thinking(text=RANDOM), {"type": "text", "text": "ok"})

    assert scan(writer)["findings"]

    record = record_of(writer)
    block = record["extensions"][EXT][0]["block"]
    assert RANDOM not in block["thinking"]
    assert block["signature"] == RANDOM
    assert served_types(record) == ["text"]


@pytest.mark.parametrize("block", [
    {"type": "text", "text": "x", "signature": RANDOM},
    {"type": "redacted_thinking", "signature": RANDOM},
    {"type": "tool_use", "id": "t", "name": "f", "input": thinking()},
])
def test_a_signature_outside_a_thinking_block_is_still_caught(
    writer: CapsuleWriter, block: dict[str, Any],
) -> None:
    capture(writer, messages=[{"role": "assistant", "content": [block]}])

    assert scan(writer)["findings"]
    assert RANDOM not in stored(writer)


def test_the_same_value_elsewhere_in_the_record_is_still_caught(
    writer: CapsuleWriter,
) -> None:
    capture(writer, messages=[
        {"role": "assistant", "content": [thinking()]},
        {"role": "user", "content": RANDOM},
    ])

    assert scan(writer)["findings"]

    first, second = record_of(writer)["gen_ai.request.messages"]
    assert first["content"] == [thinking()]
    assert RANDOM not in second["content"]


def test_another_stream_shaped_like_a_model_call_is_scanned_in_full(
    writer: CapsuleWriter,
) -> None:
    writer.append_tool_call(
        {"gen_ai.request.messages": [{"role": "assistant", "content": [thinking()]}]}
    )

    assert scan(writer)["findings"]
    assert RANDOM not in (writer.capsule_dir / "tool-calls.jsonl").read_text()
