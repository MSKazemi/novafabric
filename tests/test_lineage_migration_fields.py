"""Migration from lineage.jsonl keeps every edge and the fields that tell two apart."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import consumed_edge_id
from novafabric.lineage.migration.kit import _parse_lineage_jsonl

_ASSET = {"kind": "asset", "asset_ref": "model@1", "registry": "local"}


def _run(run_id: str) -> dict[str, str]:
    return {"kind": "run", "run_id": run_id}


def test_migration_keeps_both_consumptions_and_their_fields() -> None:
    lines = []
    for status in ("approved", "revoked"):
        facets = {"status_at_consumption": status}
        lines.append(json.dumps({
            "edge_id": consumed_edge_id("R", _run("R"), _ASSET, facets),
            "edge_type": "consumed", "source": _run("R"), "target": _ASSET,
            "facets": facets, "emitter": {"name": "x", "version": "1"},
            "evidence_refs": ["assets.jsonl"], "capsule_run_id": "R",
        }))
    edges, skipped = _parse_lineage_jsonl("\n".join(lines), "R")
    assert skipped == 0
    assert [e.facets["status_at_consumption"] for e in edges if e.facets] == [
        "approved", "revoked",
    ]
    assert edges[0].emitter == {"name": "x", "version": "1"}
    assert edges[0].evidence_refs == ["assets.jsonl"]


def test_migration_gives_an_edge_without_an_id_its_own(tmp_path: Path) -> None:
    lines = [
        json.dumps({"edge_type": "replayed_from", "source": _run(a), "target": _run(b)})
        for a, b in (("A", "B"), ("C", "D"))
    ]
    edges, _ = _parse_lineage_jsonl("\n".join(lines), "R")
    assert edges[0].edge_id == hashlib.sha256(lines[0].encode()).hexdigest()[:26]
    store = LineageStore(db_path=tmp_path / "registry.db")
    for edge in edges:
        store.insert_edge(edge)
    assert len(store.all_edges()) == 2
    store.close()
