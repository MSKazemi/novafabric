"""Clusters of the topology view get real, stable places, and a failure is not silent."""

from __future__ import annotations

import asyncio
import math
import random
import time
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from novafabric.serve.topology import cluster_layout, topology_extractor
from novafabric.serve.topology.cluster_store import ClusterStore
from novafabric.serve.topology.delta_buffer import DeltaBuffer
from novafabric.serve.topology.topology_extractor import TopologyExtractor

RUNS_PER_MODEL = 49


def _edges(nodes: int) -> list[tuple[str, str]]:
    """*nodes* nodes: runs that share a model, and one run in ten that calls a second one."""
    models = nodes // (RUNS_PER_MODEL + 1)
    edges = []
    for i in range(nodes - models):
        edges.append((f"run:{i:05d}", f"model:{i % models}"))
        if i % 10 == 0:
            edges.append((f"run:{i:05d}", f"model:{(i + 1) % models}"))
    return edges


def _pass(path: Path, edges: list[tuple[str, str]]) -> tuple[TopologyExtractor, ClusterStore]:
    store = ClusterStore(db_path=path)
    extractor = TopologyExtractor(store, DeltaBuffer())
    extractor._schedule_louvain = lambda: None  # type: ignore[method-assign]
    for source, target in edges:
        extractor.add_agent(source)
        extractor.add_agent(target)
        extractor.add_edge(source, target)
    asyncio.run(extractor.run_louvain_pass())
    return extractor, store


def _centres(store: ClusterStore) -> dict[int, tuple[float, float]]:
    rows = store._read("SELECT cluster_id, centroid_x, centroid_y FROM cluster_layer")
    return {c: (x, y) for c, x, y in rows}


def _nodes(store: ClusterStore) -> dict[str, tuple[int, float, float]]:
    rows = store._read("SELECT node_id, cluster_id, pos_x, pos_y FROM agent_nodes")
    return {n: (c, x, y) for n, c, x, y in rows}


@pytest.mark.parametrize("nodes", [400, 600, 1000])
def test_no_two_clusters_share_a_point_and_members_stay_in_theirs(
    tmp_path: Path, nodes: int
) -> None:
    extractor, store = _pass(tmp_path / "t.duckdb", _edges(nodes))
    centres, members = _centres(store), _nodes(store)
    assert extractor.problem is None
    assert len(members) == nodes
    assert len(centres) > 3
    for a, b in combinations(centres.values(), 2):
        assert math.dist(a, b) >= cluster_layout.MIN_GAP
    assert len({(x, y) for _, x, y in members.values()}) == nodes
    for cid, x, y in members.values():
        assert math.dist((x, y), centres[cid]) <= cluster_layout.MEMBER_RADIUS + 1e-9


def test_the_same_graph_gets_the_same_layout_in_whatever_order_it_arrives(
    tmp_path: Path,
) -> None:
    edges = _edges(600)
    shuffled = edges.copy()
    random.Random(7).shuffle(shuffled)
    _, first = _pass(tmp_path / "a.duckdb", edges)
    _, second = _pass(tmp_path / "b.duckdb", shuffled)
    assert _centres(first) == _centres(second)
    assert _nodes(first) == _nodes(second)


def test_more_clusters_than_the_force_layout_takes_are_still_apart() -> None:
    total = cluster_layout.MAX_FORCE_CLUSTERS + 300
    sizes = dict.fromkeys(range(total), 2)
    links = {(i, i + 1): 1 for i in range(0, total - 1, 2)}
    placement = cluster_layout.place_clusters(sizes, links)
    assert placement.computed
    assert placement.centres.keys() == sizes.keys()
    gap = min(math.dist(a, b) for a, b in combinations(placement.centres.values(), 2))
    assert gap >= cluster_layout.MIN_GAP


def test_clusters_that_the_force_layout_stacks_are_moved_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cluster_layout, "_force", lambda graph, seed: dict.fromkeys(graph, (3.0, 4.0))
    )
    centres = cluster_layout.place_clusters(dict.fromkeys(range(40), 1), {}).centres
    assert centres[0] == (3.0, 4.0)
    for a, b in combinations(centres.values(), 2):
        assert math.dist(a, b) >= cluster_layout.MIN_GAP


def _broken(*_args: Any, **_kwargs: Any) -> Any:
    raise ModuleNotFoundError("no layout here")


def test_a_failed_layout_uses_a_spiral_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cluster_layout, "_force", _broken)
    extractor, store = _pass(tmp_path / "t.duckdb", _edges(400))
    assert extractor.problem == "layout"
    centres = _centres(store)
    assert len(set(centres.values())) == len(centres) > 3

    monkeypatch.undo()
    asyncio.run(extractor.run_louvain_pass())
    assert extractor.problem is None


def test_a_failed_grouping_keeps_the_old_clusters_says_so_and_tells_the_viewer_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extractor, store = _pass(tmp_path / "t.duckdb", _edges(400))
    before = _centres(store)
    seq = extractor._delta_buffer.checkpoint()["seq"]
    monkeypatch.setattr(topology_extractor, "group_nodes", _broken)
    asyncio.run(extractor.run_louvain_pass())
    asyncio.run(extractor.run_louvain_pass())
    assert extractor.problem == "grouping"
    assert _centres(store) == before
    events = [e["type"] for e in extractor._delta_buffer.replay_since(seq)]
    assert events.count("topology_reset") == 1


def test_a_graph_that_grows_during_a_pass_is_grouped_whole(tmp_path: Path) -> None:
    """The pass asked for at the end of a seed was dropped while an earlier one ran."""
    store = ClusterStore(db_path=tmp_path / "t.duckdb")
    extractor = TopologyExtractor(store, DeltaBuffer())
    edges = _edges(300)

    async def seed() -> None:
        done = asyncio.Event()
        extractor.on_louvain_complete = done.set
        for source, target in edges:
            extractor.add_agent(source)
            extractor.add_agent(target)
            extractor.add_edge(source, target)
            await asyncio.sleep(0)
        await extractor.run_louvain_pass()
        while extractor._louvain_running:
            done.clear()
            await asyncio.wait_for(done.wait(), 60)

    asyncio.run(seed())
    assert sum(c["agent_count"] for c in store.list_clusters()) == extractor.node_count() == 300


def test_the_server_names_the_problem_with_the_clusters_it_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsules = tmp_path / "runs"
    for n in range(6):
        run = capsules / f"run-{n}"
        run.mkdir(parents=True)
        (run / "capsule.yaml").write_text(f"run_id: run-{n}\nexit_code: 0\n", encoding="utf-8")
        (run / "model-calls.jsonl").write_text(
            f'{{"model_call_id": "c{n}", "gen_ai.request.model": "m{n % 2}"}}\n', encoding="utf-8"
        )
    monkeypatch.setenv("NOVA_DASHBOARD_DUCKDB_PATH", str(tmp_path / "topology.duckdb"))
    token = "topology-" + "problem"
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}
    app = create_app(
        token=token, capsule_dir=capsules, db_path=tmp_path / "registry.db",
        static_dir=None, topology_enabled=True,
    )
    with TestClient(app) as client:

        def seed_until(expected: str | None) -> bool:
            # A seed during a running pass (the one of the start, for instance) is answered
            # by that pass, which may have grouped before the patch: seed again.
            end = time.monotonic() + 30
            while time.monotonic() < end:
                assert client.post("/api/topology/seed", headers=headers).status_code == 200
                answer = client.get("/topology/clusters", headers=headers)
                assert answer.status_code == 200
                if answer.headers.get("X-Nova-Topology-Problem") == expected:
                    return True
                time.sleep(0.05)
            return False

        assert seed_until(None)
        with monkeypatch.context() as patch:
            patch.setattr(topology_extractor, "group_nodes", _broken)
            assert seed_until("grouping")
        with monkeypatch.context() as patch:
            patch.setattr(cluster_layout, "_force", _broken)
            assert seed_until("layout")
        assert seed_until(None)
