"""PROV-JSON ids stay distinct for names that sanitize alike."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from novafabric.compliance.export.prov_json import export_prov_json


def _capsule(tmp_path: Path, edges: list[dict[str, Any]], manifest: Any = None) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "lineage.jsonl").write_text("".join(json.dumps(e) + "\n" for e in edges))
    if manifest:
        (cap / "capsule.yaml").write_text(json.dumps(manifest))
    return cap


def test_runs_that_sanitize_alike_stay_two_activities(tmp_path: Path) -> None:
    edges = [
        {"run_id": "a/b", "from_id": "x", "to_id": "y", "edge_type": "used"},
        {"run_id": "a:b", "from_id": "z", "to_id": "w", "edge_type": "used"},
    ]
    doc = export_prov_json(_capsule(tmp_path, edges, {"run_id": "a/b"}))
    assert len(doc["activity"]) == 2
    assert {u["prov:activity"] for u in doc["used"].values()} == set(doc["activity"])


def test_one_run_stays_one_activity(tmp_path: Path) -> None:
    edges = [{"run_id": "r/1", "from_id": "x", "to_id": "y", "edge_type": "used"}]
    doc = export_prov_json(_capsule(tmp_path, edges, {"run_id": "r/1"}))
    assert list(doc["activity"]) == ["nf:r_1"]


def test_evidence_files_that_sanitize_alike_stay_two_entities(tmp_path: Path) -> None:
    manifest = {"run_id": "r", "evidence_digests": {"a/b": {}, "a:b": {}}}
    doc = export_prov_json(_capsule(tmp_path, [], manifest))
    assert len(doc["entity"]) == 2


def test_colliding_ids_with_a_lone_surrogate_export(tmp_path: Path) -> None:
    edges = [{"from_id": "a\ud800/", "to_id": "a\ud800:"}]
    doc = export_prov_json(_capsule(tmp_path, edges))
    assert len(doc["entity"]) == 2
