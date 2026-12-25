"""One ``lineage.jsonl`` line nested too deeply skips that capsule, not the folder."""
from __future__ import annotations

from pathlib import Path

from novafabric.lineage._importer import index_capsule_lineage


def test_a_line_nested_too_deeply_is_a_warning_not_a_crash(tmp_path: Path) -> None:
    cap = tmp_path / "01RUNDEEP"
    cap.mkdir()
    # The JSON decoder raises RecursionError, which is not a ValueError.
    (cap / "lineage.jsonl").write_text("[" * 200_000 + "]" * 200_000 + "\n")

    result = index_capsule_lineage(cap, db_path=tmp_path / "lineage.db")

    assert result.invalid
    assert result.edges_indexed == 0
