"""A consumption recorded twice is one ``consumed`` edge."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._openlineage import build_events_from_capsule
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, unique_consumed
from novafabric.lineage._writer import LineageWriter
from novafabric.lineage.analytics._graph import build_nx_graph

_LINE = '{"asset_ref": "m@1", "registry": "local"}\n'
_REVOKED = '{"asset_ref": "m@1", "registry": "local", "status_at_consumption": "revoked"}\n'


def _capsule(root: Path, assets: str) -> Path:
    capsule = root / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: R1\nexit_code: 0\n")
    (capsule / "assets.jsonl").write_text(assets)
    return capsule


def _edge(edge_id: str) -> LineageEdge:
    return LineageEdge(
        edge_id=edge_id,
        edge_type="consumed",
        source={"kind": "run", "run_id": "R1"},
        target={"kind": "asset", "asset_ref": "m@1", "registry": "local"},
        confidence="observed",
        capsule_run_id="R1",
    )


def test_repeated_input_is_one_edge_with_a_stable_id(tmp_path: Path) -> None:
    writer = LineageWriter(_capsule(tmp_path, _LINE * 3), "R1")
    first, second = writer.infer(), writer.infer()
    assert len(first) == 1
    assert [e.edge_id for e in first] == [e.edge_id for e in second]


def test_a_different_status_at_consumption_is_kept(tmp_path: Path) -> None:
    edges = LineageWriter(_capsule(tmp_path, _LINE + _REVOKED), "R1").infer()
    assert len({e.edge_id for e in edges}) == 2


def test_capsule_written_with_duplicates_indexes_and_exports_once(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _LINE)
    LineageWriter(capsule, "R1").write([_edge("old-1"), _edge("old-2")])
    db = tmp_path / "registry.db"
    for _ in range(2):
        assert index_capsule_lineage(capsule, db_path=db).edges_indexed == 1
    with LineageStore(db) as store:
        assert len(store.all_edges()) == 1
    assert [len(e["inputs"]) for e in build_events_from_capsule(capsule)][-1] == 1


def test_analytics_counts_an_already_stored_duplicate_once(tmp_path: Path) -> None:
    with LineageStore(tmp_path / "registry.db") as store:
        store.insert_edge(_edge("old-1"))
        store.insert_edge(_edge("old-2"))
        assert build_nx_graph(store).number_of_edges() == 1
        assert len(store.all_edges()) == 2  # nothing stored is rewritten


def test_only_consumed_edges_are_collapsed() -> None:
    edges = [_edge("a"), _edge("b")]
    for edge in edges:
        edge.edge_type = "read_memory"
    assert len(unique_consumed(edges)) == 2


@pytest.mark.parametrize(("stored", "added"), [(False, 1), (True, 0)])
def test_janusgraph_skips_an_edge_id_it_holds(stored: bool, added: int) -> None:
    pytest.importorskip("gremlin_python")
    from novafabric.lineage.backends.janusgraph import JanusGraphLineageStore

    store = JanusGraphLineageStore("ws://127.0.0.1:1/gremlin")
    g: Any = MagicMock()
    vertex = g.V.return_value.has.return_value
    vertex.outE.return_value.has.return_value.hasNext.return_value = stored
    store._connect = lambda: None  # type: ignore[method-assign]
    store._g = g
    store.insert(_edge("e1"))
    assert vertex.addE.call_count == added


def test_kuzu_consumer_does_not_append_a_stored_consumption(tmp_path: Path) -> None:
    kuzu = pytest.importorskip("kuzu")
    pytest.importorskip("pyarrow")
    from novafabric.lineage.consumer import LineageConsumer

    path = str(tmp_path / "consumer.kuzu")
    consumer = LineageConsumer(kuzu_path=path)
    conn = kuzu.Connection(kuzu.Database(path))
    read = {"src": "a1", "dst": "R1", "edge_type": "CONSUMED_BY", "source_event_id": "e1"}
    assert consumer.bulk_insert_edges([read, {**read, "source_event_id": "e2"}], conn) == 1
    assert consumer.bulk_insert_edges([read], conn) == 0
    assert consumer.bulk_insert_edges([{**read, "src": "a2"}], conn) == 1
