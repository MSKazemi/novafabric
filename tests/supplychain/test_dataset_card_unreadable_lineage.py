"""``--from-capsule`` must not sign a history that silently omits unreadable lines."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.supplychain.dataset_card import DatasetCardError, transforms_from_capsule

_EDGE = json.dumps({"edge_type": "derived", "edge_id": "e1"})


@pytest.mark.parametrize("bad_line", ['{"edge_type": "derived", "edge_', "[1]"])
def test_cli_refuses_a_lineage_line_it_cannot_read(tmp_path: Path, bad_line: str) -> None:
    (tmp_path / "lineage.jsonl").write_text(f"{_EDGE}\n{bad_line}\n", encoding="utf-8")
    out = tmp_path / "card.json"

    result = CliRunner().invoke(
        app,
        ["dataset", "provenance-card", "dataset:x@1", "--source", "oci://x",
         "--version", "1", "--hash", "a" * 64, "--from-capsule", str(tmp_path),
         "--out", str(out)],
    )

    assert result.exit_code == 2, result.output
    assert "line 2" in result.output
    assert not out.exists()
    with pytest.raises(DatasetCardError):
        transforms_from_capsule(tmp_path, require_every_line=True)


def test_blank_lines_are_not_unreadable(tmp_path: Path) -> None:
    (tmp_path / "lineage.jsonl").write_text(f"\n{_EDGE}\n\n", encoding="utf-8")

    assert len(transforms_from_capsule(tmp_path, require_every_line=True)) == 1
