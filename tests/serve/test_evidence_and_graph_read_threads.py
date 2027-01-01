"""Evidence and graph reads have their own threads, and leave the shared pool alone."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.kg.isolated import IsolatedKG  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402

TOKEN = "server-token-0123456789abcdef"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    # The status route asks the graph worker only when a graph is there.
    (tmp_path / "graph.kuzu").touch()
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "graph.kuzu"))
    base = tmp_path / "capsules"
    base.mkdir()
    return TestClient(
        serve_app.create_app(
            token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None
        ),
        raise_server_exceptions=False,
    )


def test_the_evidence_list_is_read_in_the_evidence_threads(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[str] = []

    def listing(**_: Any) -> tuple[list[Any], int]:
        threads.append(threading.current_thread().name)
        return [], 0

    monkeypatch.setattr(serve_app, "_list_evidence_bundles", listing)

    assert client.get("/api/evidence", headers=AUTH).status_code == 200
    assert [name.startswith("nova-evidence") for name in threads] == [True]


def test_a_graph_query_waits_in_the_graph_threads(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[str] = []

    def call(self: IsolatedKG, *_: Any) -> Any:
        threads.append(threading.current_thread().name)
        return {}

    monkeypatch.setattr(IsolatedKG, "call", call)

    client.get("/api/kg/status", headers=AUTH)

    assert threads
    assert all(name.startswith("nova-graph") for name in threads)
