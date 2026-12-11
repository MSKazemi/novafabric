"""A damaged evidence line is skipped, whatever way it is damaged (AIBOM exporter).

``AIBOMExporter._read_jsonl`` promises that a damaged line never fails the export.
It caught only ``JSONDecodeError``, so a line holding an integer over Python's
digit limit (``ValueError``) or nested deeper than the parser follows
(``RecursionError``) failed the whole BOM instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.compliance.export.aibom import AIBOMExporter


@pytest.mark.parametrize(
    "damaged",
    [
        "{ not json",
        '{"n": ' + "9" * 5000 + "}",
        "[" * 100_000 + "]" * 100_000,
    ],
    ids=["not-json", "huge-integer", "deeper-than-the-parser"],
)
def test_damaged_model_call_line_is_skipped(tmp_path: Path, damaged: str) -> None:
    capsule_dir = tmp_path / "cap"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text("run_id: R1\n", encoding="utf-8")
    (capsule_dir / "model-calls.jsonl").write_text(
        json.dumps({"gen_ai.response.model": "good-model"}) + "\n" + damaged + "\n",
        encoding="utf-8",
    )

    doc = AIBOMExporter().build_aibom(capsule_dir)

    models = [c for c in doc.components if c.type == "machine-learning-model"]
    assert [m.name for m in models] == ["good-model"]


def test_damaged_tool_call_line_is_skipped(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "cap"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text("run_id: R1\n", encoding="utf-8")
    (capsule_dir / "tool-calls.jsonl").write_text(
        json.dumps({"tool_name": "search"})
        + "\n"
        + '{"tool_name": "x", "n": '
        + "9" * 5000
        + "}\n",
        encoding="utf-8",
    )

    specs = AIBOMExporter()._tool_specs(capsule_dir)

    assert [s["name"] for s in specs] == ["search"]
