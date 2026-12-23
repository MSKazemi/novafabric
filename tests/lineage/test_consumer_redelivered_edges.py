"""A redelivered lineage event adds no second PRODUCED or SPAWNED_BY edge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("kuzu")
pytest.importorskip("pyarrow")

import kuzu  # noqa: E402

from novafabric.lineage.consumer import LineageConsumer  # noqa: E402


def _edge(src: str, dst: str, edge_type: str) -> dict[str, Any]:
    return {"src": src, "dst": dst, "edge_type": edge_type, "source_event_id": "e1"}


def test_a_repeated_edge_is_written_once_and_a_different_one_kept(tmp_path: Path) -> None:
    consumer = LineageConsumer(kuzu_path=str(tmp_path / "lineage.kuzu"))
    conn = kuzu.Connection(kuzu.Database(consumer.kuzu_path))
    spawned = _edge("r1", "r2", "SPAWNED_BY")
    produced = _edge("r1", "a1", "PRODUCED")
    assert consumer.bulk_insert_edges([spawned, produced, produced], conn) == 2
    assert consumer.bulk_insert_edges([spawned, produced], conn) == 0
    assert consumer.bulk_insert_edges([_edge("r1", "a2", "PRODUCED")], conn) == 1
    res = conn.execute("MATCH ()-[e:LineageEdge]->() RETURN count(e)")
    assert res.get_next() == [3]
