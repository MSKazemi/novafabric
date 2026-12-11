"""A lineage.jsonl line that is JSON but not an object is skipped, like a non-JSON line.

Bug: ``transforms_from_capsule`` skipped lines that were not JSON, but a line
that parsed to an array, string or number reached ``edge.get(...)`` and raised
AttributeError, so ``nova dataset provenance-card --from-capsule`` ended in a
traceback on such a capsule.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.supplychain.dataset_card import transforms_from_capsule

_EDGE = {"edge_type": "derived", "edge_id": "e1", "op_type": "filter"}


@pytest.mark.parametrize("bad_line", ['["derived"]', '"derived"', "42", "null", "true"])
def test_a_non_object_line_is_skipped_and_the_valid_edges_kept(
    tmp_path: Path, bad_line: str
) -> None:
    (tmp_path / "lineage.jsonl").write_text(
        bad_line + "\n" + json.dumps(_EDGE) + "\n", encoding="utf-8"
    )

    transforms = transforms_from_capsule(tmp_path)

    assert [t.op for t in transforms] == ["derived"]
    assert transforms[0].produced_edge == "e1"


def test_only_non_object_lines_give_an_empty_history(tmp_path: Path) -> None:
    (tmp_path / "lineage.jsonl").write_text("[1, 2]\n\"x\"\n", encoding="utf-8")

    assert transforms_from_capsule(tmp_path) == []


def test_a_non_json_line_is_still_skipped(tmp_path: Path) -> None:
    (tmp_path / "lineage.jsonl").write_text(
        "{not json\n" + json.dumps(_EDGE) + "\n", encoding="utf-8"
    )

    assert [t.op for t in transforms_from_capsule(tmp_path)] == ["derived"]
