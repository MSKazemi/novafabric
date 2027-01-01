"""``GET /api/lineage/edges`` reports the recorded relationships, with their direction.

The console draws an arrow from ``source`` to ``target`` and labels it ``edge_type``.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.serve.app import create_app

_TOKEN = "t" * 32

_RUN = {"kind": "run", "run_id": "run-1"}
_ASSET = {"kind": "asset", "registry": "local", "asset_ref": "m@v1"}
_REPLAY = {"kind": "run", "run_id": "run-2"}

_RECORDED = {
    ("run:run-1", "consumed", "asset:local:m@v1"): (_RUN, _ASSET),
    ("run:run-2", "replayed_from", "run:run-1"): (_REPLAY, _RUN),
    ("asset:local:m@v1", "produced_by", "run:run-2"): (_ASSET, _REPLAY),
}


def test_edges_are_the_recorded_ones_in_their_direction(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    with LineageStore(db) as store:
        for (_, edge_type, _), (source, target) in _RECORDED.items():
            store.insert_edge(
                LineageEdge(
                    edge_type=edge_type,
                    source=source,
                    target=target,
                    confidence="observed",
                    capsule_run_id="run-1",
                )
            )
    runs = tmp_path / "runs"
    runs.mkdir()
    client = TestClient(
        create_app(token=_TOKEN, capsule_dir=runs, db_path=db, static_dir=None)
    )

    answer = client.get(
        "/api/lineage/edges",
        headers={"Authorization": f"Bearer {_TOKEN}", "host": "127.0.0.1:4321"},
    )

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["total"] == len(_RECORDED)
    drawn = {(e["source"], e["edge_type"], e["target"]) for e in body["edges"]}
    assert drawn == set(_RECORDED)
