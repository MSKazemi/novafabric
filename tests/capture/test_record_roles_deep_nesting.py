"""A ``model-calls.jsonl`` line nested deeper than ``json.loads`` decodes is malformed.

``json.loads`` raises ``RecursionError`` (not ``ValueError``) for such a line, and
the stream reader caught only ``ValueError``: the error escaped every reader,
``nova capture``'s ``model_call_count`` and the dashboard's model-call views
included. The line is now kept as raw text like any other malformed line.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.capture.record_roles import (
    count_logical_model_calls_in_file,
    non_counting_model_call_ids,
    read_logical_model_calls,
)

_DEPTH = 200_000
_DEEP_LINE = "[" * _DEPTH + "]" * _DEPTH


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "01HZZZZZZZZZZZZZZZZZZZZZZZ"
    capsule.mkdir()
    record = {"model_call_id": "mc-1", "gen_ai.request.model": "m"}
    (capsule / "model-calls.jsonl").write_text(
        json.dumps(record) + "\n" + _DEEP_LINE + "\n", encoding="utf-8"
    )
    return capsule / "model-calls.jsonl"


def test_the_count_treats_the_line_as_one_unparseable_call(tmp_path: Path) -> None:
    # A malformed non-blank line counts as one call (the documented rule).
    assert count_logical_model_calls_in_file(_capsule(tmp_path)) == 2


def test_the_reader_skips_the_line(tmp_path: Path) -> None:
    records = read_logical_model_calls(_capsule(tmp_path))
    assert [r["model_call_id"] for r in records] == ["mc-1"]


def test_the_required_reader_skips_it_too(tmp_path: Path) -> None:
    records = read_logical_model_calls(_capsule(tmp_path), required=True)
    assert [r["model_call_id"] for r in records] == ["mc-1"]


def test_non_counting_ids_are_computed(tmp_path: Path) -> None:
    assert non_counting_model_call_ids(_capsule(tmp_path)) == set()
