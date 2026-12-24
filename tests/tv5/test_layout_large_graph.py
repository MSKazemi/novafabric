"""The 3D layout of a large graph, and what is said when a layout fails."""

from __future__ import annotations

import asyncio
from concurrent.futures import Executor, Future
from pathlib import Path
from typing import Any

import pytest

from novafabric.serve.topology import layout_pipeline_3d
from novafabric.serve.topology.layout_pipeline_3d import LayoutPipeline3D, _compute_layout_3d
from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

TOKEN = "tv5-" + "large-graph"


def _edges(nodes: int) -> list[tuple[str, str]]:
    models = nodes // 50
    return [(f"run:{i:05d}", f"model:{i % models}") for i in range(nodes - models)]


@pytest.mark.parametrize("nodes", [400, 600, 1000])
def test_every_node_has_its_own_place_and_the_layout_repeats(nodes: int) -> None:
    edges = _edges(nodes)
    positions = _compute_layout_3d(edges, {})
    assert len(positions) == nodes
    assert len({tuple(p) for p in positions.values()}) == nodes
    assert all(abs(x) <= 100 and abs(y) <= 100 and abs(z) <= 50 for x, y, z in positions.values())
    assert _compute_layout_3d(edges, {}) == positions


class _Here(Executor):
    """Runs the layout in this process, where the test can make it fail."""

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
        future: Future[Any] = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:  # noqa: BLE001
            future.set_exception(exc)
        return future


def test_a_failed_layout_is_told_to_open_and_later_viewers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from novafabric.serve.topology.router_tv5 import make_tv5_router

    pipeline = LayoutPipeline3D(SnapshotStore3D(tmp_path / "snapshots"))
    pipeline.close()
    pipeline._executor = _Here()  # type: ignore[assignment]
    app = FastAPI()
    app.include_router(
        make_tv5_router(pipeline._store, pipeline, token=TOKEN, start_retention_loop=False)
    )
    told: list[str] = []

    async def failed() -> None:
        told.append("failed")

    pipeline.add_failure_callback(failed)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as client:

        def problem() -> str | None:
            answer = client.get("/api/tv5/windows", headers=auth)
            assert answer.status_code == 200
            value: str | None = answer.headers.get("X-Nova-Topology-Problem")
            return value

        assert problem() is None
        with monkeypatch.context() as patch:
            patch.setattr(layout_pipeline_3d, "_compute_layout_3d", _fails)
            assert asyncio.run(pipeline.compute_snapshot([("a", "b")], {}, "w1")) == {}
        assert told == ["failed"]
        assert problem() == "layout"
        assert asyncio.run(pipeline.compute_snapshot([("a", "b")], {}, "w2"))
        assert problem() is None


def _fails(*_args: Any) -> Any:
    raise ModuleNotFoundError("no layout here")
