"""A tool-call line the parser cannot take never fails the capture (fail-open)."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture.spool_sink import SpoolSink, emit_call_events_from_capsule


@pytest.mark.parametrize(
    "bad",
    [b"[" * 200_000, b'{"tool_name":"t","duration_ms":' + b"9" * 5000 + b"}"],
    ids=["deeply-nested", "oversized-integer"],
)
def test_unparseable_tool_call_line_is_skipped(tmp_path: Path, bad: bytes) -> None:
    good = b'{"tool_name":"search","status":"success"}'
    (tmp_path / "tool-calls.jsonl").write_bytes(bad + b"\n" + good + b"\n")
    sink = SpoolSink(tmp_path / "spool")

    emit_call_events_from_capsule(sink, tmp_path, run_id="r", agent_id="a")

    segments = list((tmp_path / "spool").glob("*.jsonl"))
    assert len(segments) == 1
    assert b'"tool_name":"search"' in segments[0].read_bytes()
