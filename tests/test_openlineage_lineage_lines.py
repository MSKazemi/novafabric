"""OpenLineage export reads ``lineage.jsonl`` one ``\\n``-terminated record at a time."""
from __future__ import annotations

import json
from pathlib import Path

from novafabric.lineage._openlineage import build_events_from_capsule


def _outputs(capsule_dir: Path, lineage: str) -> list[str]:
    (capsule_dir / "capsule.yaml").write_text("run_id: R2\ncommand: [a]\nexit_code: 0\n")
    (capsule_dir / "lineage.jsonl").write_text(lineage, encoding="utf-8")
    return [o["name"] for o in build_events_from_capsule(capsule_dir)[1]["outputs"]]


def test_u2028_in_a_path_does_not_drop_the_output(tmp_path: Path) -> None:
    edge = {
        "edge_type": "produced_by",
        "source": {
            "kind": "artifact",
            "artifact_ref": {"capsule_run_id": "R2", "path": "x\u2028y"},
        },
    }
    lineage = json.dumps(edge, ensure_ascii=False) + "\n"
    assert _outputs(tmp_path, lineage) == ["artifact:R2:x\u2028y"]


def test_lines_that_are_not_edges_are_left_out(tmp_path: Path) -> None:
    assert _outputs(tmp_path, '[1]\nnull\n{"edge_type": \n') == []
