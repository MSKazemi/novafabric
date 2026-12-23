"""A replay reads one record per newline and says which lines it skipped."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from novafabric.replay._engine import _read_jsonl


def test_unicode_separators_stay_in_their_record_and_a_bad_line_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stream = tmp_path / "tool-calls.jsonl"
    good = '{"id":"a","r":"x\u2028y"}\r\n{"id":"b","r":"\x85\u2029"}\n'
    stream.write_bytes(good.encode("utf-8"))
    with caplog.at_level(logging.WARNING):
        assert [r["id"] for r in _read_jsonl(stream)] == ["a", "b"]
    assert not caplog.records

    stream.write_bytes((good + "not json\n").encode("utf-8"))
    with caplog.at_level(logging.WARNING):
        assert [r["id"] for r in _read_jsonl(stream)] == ["a", "b"]
    assert "skipped 1 line(s)" in caplog.text
    assert "line 3" in caplog.text
