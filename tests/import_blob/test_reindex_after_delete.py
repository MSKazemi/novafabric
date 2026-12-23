"""An import's reindex does not write back a run that was deleted meanwhile."""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from novafabric.import_blob import service
from novafabric.import_blob.models import ReindexInfo
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.registry.store import get_connection
from novafabric.serve import capsule_loader

RUN_ID = "01RUNRACE"


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / RUN_ID
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n")
    edge = {
        "edge_id": "e-1",
        "edge_type": "produced_by",
        "source": {"kind": "artifact", "artifact_ref": {"path": "a.bin"}},
        "target": {"kind": "run", "run_id": RUN_ID},
        "direction": "source_to_target",
        "emitter": {"name": "other-tool", "version": "1"},
        "capsule_run_id": RUN_ID,
        "schema_version": "0.1.0",
        "created_at": "2026-10-24T00:00:00Z",
    }
    (capsule / "lineage.jsonl").write_text(json.dumps(edge) + "\n")
    return capsule


def _reindex(tmp_path: Path, capsule: Path) -> tuple[ReindexInfo, int, int]:
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    ensure_runs_cache(conn)
    info = ReindexInfo()
    service._reindex_capsule(capsule, conn, info, db)
    conn.close()
    with sqlite3.connect(db) as check:
        runs = check.execute("SELECT COUNT(*) FROM runs_cache").fetchone()[0]
        edges = check.execute("SELECT COUNT(*) FROM lineage_edges").fetchone()[0]
    return info, runs, edges


def test_an_imported_capsule_is_indexed(tmp_path: Path) -> None:
    info, runs, edges = _reindex(tmp_path, _capsule(tmp_path))

    assert (runs, edges) == (1, 1)
    assert info.runs_cache_rows == 1


def test_a_run_deleted_during_reindex_is_not_written_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    load = capsule_loader.load_capsule_manifest

    def load_then_delete(path: Path) -> dict[str, object]:
        manifest = load(path)
        shutil.rmtree(path)  # a delete lands after the lineage and manifest reads
        return manifest

    monkeypatch.setattr(capsule_loader, "load_capsule_manifest", load_then_delete)

    info, runs, edges = _reindex(tmp_path, capsule)

    assert (runs, edges) == (0, 0)
    assert info.runs_cache_rows == 0
