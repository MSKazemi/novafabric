"""A line of a lineage source that is not a JSON object costs an edge: say how many."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from novafabric.lineage._writer import LineageWriter


@pytest.mark.parametrize("name", ["assets.jsonl", "produced.jsonl"])
def test_torn_lines_are_counted_in_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    good = '{"asset_ref": "model:a@1", "path": "out.txt"}'
    (tmp_path / name).write_text(f'{good}\n{{"asset_ref": "mo\nnull\n\n')

    with caplog.at_level(logging.WARNING, logger="novafabric.lineage._writer"):
        edges = LineageWriter(tmp_path, "r1", version="0").infer()

    assert len(edges) == 1
    messages = [r.getMessage() for r in caplog.records]
    assert [m for m in messages if name in m and "2 line(s)" in m], messages


def test_no_warning_for_a_clean_source(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "assets.jsonl").write_text('{"asset_ref": "model:a@1"}\n\n')

    with caplog.at_level(logging.WARNING, logger="novafabric.lineage._writer"):
        LineageWriter(tmp_path, "r1", version="0").infer()

    assert caplog.records == []
