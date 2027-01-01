"""A system card never counts or skips what it could not read."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.system_card import SystemCardError, SystemCardGenerator


def _capsule(tmp_path: Path, name: str, content: str) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r\n")
    (capsule / name).write_text(content)
    return capsule


@pytest.mark.parametrize("line", ["junk", "[1]", "7", '{"edge_type": "consumed"'])
def test_a_lineage_line_that_is_no_record_is_not_counted_as_an_edge(
    tmp_path: Path, line: str
) -> None:
    capsule = _capsule(tmp_path, "lineage.jsonl", '{"edge_type": "consumed"}\n' + line + "\n")

    with pytest.raises(SystemCardError, match="lineage.jsonl line 2"):
        SystemCardGenerator().build_card(capsule)


def test_an_eval_result_nested_too_deeply_is_refused_by_name(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "eval_result.json", "[" * 100_000)

    with pytest.raises(SystemCardError, match="eval_result.json"):
        SystemCardGenerator().build_card(capsule)
