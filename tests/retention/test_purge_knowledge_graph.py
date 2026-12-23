"""A purge removes the run from the knowledge graph and its ingest tracker."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("kuzu")

from novafabric.kg.capsule_ingest import ingest_capsule_dir  # noqa: E402
from novafabric.kg.ingest_tracker import IngestTracker  # noqa: E402
from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.retention.derived import drop_derived_rows  # noqa: E402
from novafabric.server import capsule_delete  # noqa: E402


def _capsule(store: Path, run_id: str) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    call = {"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "m"}
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
    return capsule


def _kg_path(store: Path) -> Path:
    path = store / ".nova" / "kg" / "nova_kg.kuzu"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _purge(store: Path, run_id: str) -> None:
    capsule_delete.execute_delete(
        store,
        run_id,
        None,
        drop_rows=lambda: drop_derived_rows(run_id, store / run_id),
        reap=False,
    )


def _query(store: KGStore, cypher: str) -> list[list[Any]]:
    result: Any = store._conn.execute(cypher)
    rows = []
    while result.has_next():
        rows.append(list(result.get_next()))
    return rows


def test_purge_removes_only_that_run_from_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    store = tmp_path / "capsules"
    graph = KGStore(_kg_path(store))
    graph.init_schema()
    pipeline = KGIngestionPipeline(graph)
    tracker = IngestTracker(_kg_path(store).parent / "ingest_tracker.db")
    for run_id in ("run-gone", "run-kept"):
        capsule = _capsule(store, run_id)
        ingest_capsule_dir(pipeline, capsule)
        tracker.mark(str(capsule.resolve()))
    graph.close()

    _purge(store, "run-gone")

    graph = KGStore(_kg_path(store), read_only=True)
    keys = _query(graph, "MATCH (c:EdgeContribution) RETURN c.id")
    edges = _query(
        graph, "MATCH ()-[e:CALLS]->() RETURN e.call_count, e.representative_capsule_ids"
    )
    graph.close()
    assert keys == [["CALLS|a|m|run-kept"]]
    assert edges == [[1, "run-kept"]]
    assert tracker.all_paths() == [str((store / "run-kept").resolve())]
    tracker.close()


def test_a_graph_that_cannot_be_written_keeps_the_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    store = tmp_path / "capsules"
    capsule = _capsule(store, "run-gone")
    _kg_path(store).write_bytes(b"not a kuzu database" * 512)

    with pytest.raises(capsule_delete.DeleteFailedError):
        _purge(store, "run-gone")

    assert (capsule / "capsule.yaml").is_file()
