"""Replay chain and time travel say when a limit cut them; time travel walks ``depth``."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.serve.app import create_app

ASOF = "2100-01-01T00:00:00Z"


def _chain(store: LineageStore, hops: int) -> None:
    """r0 replayed from r1, which was replayed from r2, and so on."""
    for i in range(hops):
        store.insert_edge(
            LineageEdge(
                edge_type="replayed_from",
                source={"kind": "run", "run_id": f"r{i}"},
                target={"kind": "run", "run_id": f"r{i + 1}"},
                confidence="observed",
                capsule_run_id=f"r{i}",
            )
        )


def test_replay_chain_cut_only_past_the_step_limit(tmp_path: Path) -> None:
    store = LineageStore(tmp_path / "l.db")
    _chain(store, 101)

    assert len(store.replay_chain("r0")) == 100
    assert store.replay_chain_cut("r0")
    assert not store.replay_chain_cut("r1")  # exactly 100 steps left


def test_time_travel_walks_depth_hops_both_ways(tmp_path: Path) -> None:
    store = LineageStore(tmp_path / "l.db")
    _chain(store, 6)

    def sources(depth: int) -> set[str]:
        return {r["source_ref"] for r in store.time_travel("r3", ASOF, depth=depth)}

    assert sources(1) == {"r2", "r3"}
    assert sources(2) == {"r1", "r2", "r3", "r4"}
    assert sources(9) == {f"r{i}" for i in range(6)}
    assert store.time_travel("r3", "2000-01-01T00:00:00Z", depth=9) == []


def test_time_travel_route_reports_the_depth_cut(tmp_path: Path) -> None:
    db_path = tmp_path / "registry.db"
    _chain(LineageStore(db_path), 3)
    client = TestClient(create_app(token="t", capsule_dir=tmp_path, db_path=db_path))

    def get(depth: int) -> tuple[int, bool]:
        body = client.get(
            "/api/lineage/time-travel/r0",
            params={"at": ASOF, "depth": depth},
            headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
        ).json()
        return len(body["ancestors"]), body["truncated"]

    assert get(2) == (2, True)
    assert get(3) == (3, False)
