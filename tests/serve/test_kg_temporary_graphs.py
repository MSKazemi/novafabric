"""The temporary Kùzu graphs of POST /api/kg/attack-path and /api/kg/blast-radius.

They are built inside the server process, so two properties matter: the event loop
keeps answering while one is built, and no database path is ever opened twice.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

kuzu = pytest.importorskip("kuzu")

from novafabric.kg.spkg.graph_store import SpkgGraphStore  # noqa: E402

TOKEN = "test-token-kg-temp-graphs"
H = {"host": "127.0.0.1:4321"}
AUTH = {**H, "Authorization": f"Bearer {TOKEN}"}

ROUTES = [
    ("/api/kg/attack-path", {"from_entity": "run:a", "to_entity": "tool:b"}),
    ("/api/kg/blast-radius", {"entity": "run:a"}),
]


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "runs" / "run-x"
    cap.mkdir(parents=True)
    edge = {
        "edge_type": "executes",
        "source": {"kind": "run", "ref": "a"},
        "target": {"kind": "tool", "ref": "b"},
        "created_at": "2026-07-02T14:00:00.000000Z",
        "capsule_run_id": "run-x",
    }
    (cap / "lineage.jsonl").write_text(json.dumps(edge) + "\n", encoding="utf-8")
    return cap


@pytest.fixture()
def client(capsule: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        capsule_dir=capsule.parent,
        token=TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    # Entered, so that every request shares one event loop, as under uvicorn.
    with TestClient(app) as entered:
        yield entered


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_health_answers_while_a_temporary_graph_is_built(
    route: str,
    body: dict[str, str],
    client: TestClient,
    capsule: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release = threading.Event(), threading.Event()
    released_in_time: list[bool] = []
    real_ingest = SpkgGraphStore.ingest_edges

    def held_ingest(self: SpkgGraphStore, edges: Any) -> int:
        entered.set()
        released_in_time.append(release.wait(timeout=10))
        return real_ingest(self, edges)

    monkeypatch.setattr(SpkgGraphStore, "ingest_edges", held_ingest)
    with ThreadPoolExecutor(max_workers=1) as pool:
        graph = pool.submit(
            client.post, route, json={"capsule_path": str(capsule), **body}, headers=AUTH
        )
        assert entered.wait(timeout=10)
        assert client.get("/api/health", headers=AUTH).status_code == 200
        release.set()
        assert graph.result(timeout=30).json()["ok"] is True
    # False when the health route was only answered after the handler gave up waiting.
    assert released_in_time == [True]


def test_temporary_graphs_never_open_a_path_twice(
    client: TestClient, capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Path] = []
    real_database = kuzu.Database

    def recording_database(path: str, *args: Any, **kwargs: Any) -> Any:
        # A path that already exists would be a database somebody opened before.
        assert not Path(path).exists()
        opened.append(Path(path))
        return real_database(path, *args, **kwargs)

    monkeypatch.setattr(kuzu, "Database", recording_database)
    for route, body in ROUTES * 3:
        r = client.post(route, json={"capsule_path": str(capsule), **body}, headers=AUTH)
        assert r.json()["ok"] is True, r.text
    assert len(opened) == len(set(opened)) == 6
    assert not any(path.parent.exists() for path in opened)


def test_temporary_graphs_are_built_one_at_a_time(
    client: TestClient, capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each open Kùzu database reserves terabytes of address space, so as many as
    # there are requests would exhaust it.
    first_in, second_in = threading.Event(), threading.Event()
    overlapped: list[bool] = []
    real_ingest = SpkgGraphStore.ingest_edges

    def held_ingest(self: SpkgGraphStore, edges: Any) -> int:
        if first_in.is_set():
            second_in.set()
        else:
            first_in.set()
            overlapped.append(second_in.wait(timeout=1))
        return real_ingest(self, edges)

    monkeypatch.setattr(SpkgGraphStore, "ingest_edges", held_ingest)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = [
            pool.submit(
                client.post, route, json={"capsule_path": str(capsule), **body}, headers=AUTH
            )
            for route, body in ROUTES
        ]
        assert all(a.result(timeout=30).json()["ok"] is True for a in answers)
    assert overlapped == [False]
