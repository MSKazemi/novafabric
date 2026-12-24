"""Depth-bounded traversal and records that hold a raw U+2028."""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.eval.experiment_dataset import load_dataset
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage._writer import LineageWriter


def _edge(source: str, target: str) -> LineageEdge:
    return LineageEdge(
        edge_type="replayed_from",
        source={"kind": "run", "run_id": source},
        target={"kind": "run", "run_id": target},
        confidence="observed",
        capsule_run_id=source,
    )


def test_depth_limit_is_reported_only_when_it_cuts(tmp_path: Path) -> None:
    store = LineageStore(tmp_path / "l.db")
    for i in range(3):
        store.insert_edge(_edge(f"r{i}", f"r{i + 1}"))

    assert store.cut_by_depth("r0", None, 2)
    assert not store.cut_by_depth("r0", None, 3)
    assert store.cut_by_depth("r3", None, 2, downstream=True)
    assert not store.cut_by_depth("r3", None, 3, downstream=True)


def test_dense_graph_and_cycle_are_walked_once_per_depth(tmp_path: Path) -> None:
    store = LineageStore(tmp_path / "l.db")
    layers, width = 12, 4  # 4**12 paths: far too slow to enumerate
    for layer in range(layers):
        for a in range(width):
            for b in range(width):
                store.insert_edge(_edge(f"n{layer}_{a}", f"n{layer + 1}_{b}"))
    store.insert_edge(_edge(f"n{layers}_0", "n0_0"))  # closes a cycle

    refs = [r["ref"] for r in store.provenance("n0_0", depth=20)]

    assert len(refs) == len(set(refs)) == layers * width + 1  # the start is on the cycle
    assert len(store.blast_radius("n0_0", depth=20)) == layers * width + 1


def test_u2028_in_a_dataset_item(tmp_path: Path) -> None:
    path = tmp_path / "d.jsonl"
    path.write_text(
        json.dumps({"item_id": "a", "input": "x\u2028y"}, ensure_ascii=False) + "\r\n",
        encoding="utf-8",
    )

    (item,) = load_dataset(path).items

    assert item.input == "x\u2028y"


def test_u2028_in_a_lineage_record_is_imported(tmp_path: Path) -> None:
    capsule = tmp_path / "run-a"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-a\n", encoding="utf-8")
    LineageWriter(capsule, "run-a").write([_edge("run-a", "run\u2028b")])

    result = index_capsule_lineage(capsule, tmp_path / "l.db")

    assert (result.skipped, result.edges_indexed) == (False, 1)
