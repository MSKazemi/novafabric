"""What the stream body signature leaves out: Bedrock's top-level padding, nothing else."""

from __future__ import annotations

from novafabric.capture.hooks._aws_eventstream import encode_message
from novafabric.capture.hooks._stream_body import eventstream_signature, ndjson_signature

_HEADERS = [(":event-type", "contentBlockDelta"), (":message-type", "event")]


def _frame(payload: str) -> dict[str, str]:
    signature = eventstream_signature(encode_message(_HEADERS, payload.encode()))
    assert signature is not None
    return signature


def _line(payload: str) -> dict[str, str]:
    signature = ndjson_signature(payload.encode() + b"\n")
    assert signature is not None
    return signature


def test_a_top_level_padding_field_of_a_frame_is_left_out() -> None:
    """The control for the two tests below: here a ``p`` makes no difference."""
    bare = _frame('{"delta":{"text":"a"}}')
    assert _frame('{"delta":{"text":"a"},"p":"abc"}') == bare
    assert _frame('{"p":"abcdefgh","delta":{"text":"a"}}') == bare


def test_a_nested_p_of_a_frame_is_signed() -> None:
    bare = _frame('{"delta":{"text":"a"}}')
    nested = _frame('{"delta":{"text":"a","p":"x"}}')
    assert nested != bare
    # By length, as every content string is: the values are not what is compared.
    assert _frame('{"delta":{"text":"a","p":"xyz"}}') != nested


def test_a_top_level_p_of_an_ndjson_line_is_signed() -> None:
    """Padding is a Bedrock frame field: in an NDJSON line ``p`` is a field like any other."""
    bare = _line('{"done":false}')
    padded = _line('{"done":false,"p":"x"}')
    assert padded != bare
    assert _line('{"done":false,"p":"xyz"}') != padded
