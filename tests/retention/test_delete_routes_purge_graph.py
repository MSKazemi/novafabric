"""The delete routes purge the knowledge graph off the event loop, once per batch."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("kuzu")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.kg.capsule_ingest import ingest_capsule_dir  # noqa: E402
from novafabric.kg.ingest_tracker import IngestTracker  # noqa: E402
from novafabric.kg.isolated import IsolatedKG, KGBusyError  # noqa: E402
from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.retention import derived  # noqa: E402
from novafabric.serve.app import create_app as create_dashboard  # noqa: E402
from novafabric.server import capsule_delete, deps  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import capsules as routes  # noqa: E402

RUNS = ("run-one", "run-two")
TOKEN = "local-token-" + "a" * 32
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


def _seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two capsules of different agents, both in the graph beside their store."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in (
        "NOVA_KG_PATH",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_METADATA_DB_PATH",
        "NOVAFABRIC_CAPSULE_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    capsules = home / "capsules"
    kg_path = capsules / ".nova" / "kg" / "nova_kg.kuzu"
    kg_path.parent.mkdir(parents=True)
    graph = KGStore(kg_path)
    graph.init_schema()
    pipeline = KGIngestionPipeline(graph)
    for run_id in RUNS:
        capsule = capsules / run_id
        capsule.mkdir()
        (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
        call = {"event_type": "ModelCallCompleted", "agent_id": run_id, "model_id": "m"}
        (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
        ingest_capsule_dir(pipeline, capsule)
    graph.close()
    IngestTracker(kg_path.parent / "ingest_tracker.db").close()
    return capsules


def _tracked(capsules: Path) -> list[str]:
    tracker = IngestTracker(capsules / ".nova" / "kg" / "ingest_tracker.db")
    paths = sorted(Path(p).name for p in tracker.all_paths())
    tracker.close()
    return paths


def _agents(capsules: Path) -> list[str]:
    graph = KGStore(capsules / ".nova" / "kg" / "nova_kg.kuzu", read_only=True)
    agents = sorted(row[0] for row in graph._rows("MATCH (a:Agent) RETURN a.id"))
    graph.close()
    return agents


def _delete(tmp_path: Path, capsules: Path, route: str) -> Any:
    if route == "dashboard":
        app = create_dashboard(
            capsule_dir=capsules, token=TOKEN, db_path=tmp_path / "server.db", static_dir=None
        )
    else:
        config = ServerConfig.model_validate({"db_path": str(tmp_path / "server.db")})
        config.local_token = TOKEN
        app = create_server(config)
        app.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    with TestClient(app, base_url="http://127.0.0.1:4321") as client:
        if route == "dashboard":
            return client.delete(f"/api/runs/{RUNS[0]}", headers=HEADERS)
        if route == "v0":
            return client.delete(f"/v0/capsules/{RUNS[0]}", headers=HEADERS)
        return client.post(
            "/v0/capsules/bulk-delete", json={"run_ids": list(RUNS)}, headers=HEADERS
        )


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_purges_the_graph_in_the_delete_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    calls: list[tuple[str, list[str]]] = []
    real = derived._forget_keys

    def record(kg_path: Path, keys: list[str]) -> None:
        calls.append((threading.current_thread().name, keys))
        real(kg_path, keys)

    monkeypatch.setattr(derived, "_forget_keys", record)

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    gone = RUNS if route == "bulk" else RUNS[:1]
    # One worker call, also for a batch; a batch purges again after its deletes.
    assert len(calls) == (2 if route == "bulk" else 1)
    for thread, keys in calls:
        assert thread.startswith("nova-delete")
        assert {k for k in keys if not k.startswith("/")} == set(gone)
    assert not any((capsules / run_id).exists() for run_id in gone)
    assert _agents(capsules) == sorted(set(RUNS) - set(gone))


def test_auto_ingest_is_kept_off_a_bulk_batch_until_its_deletes_are_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    seen: list[list[str]] = []
    real = capsule_delete.execute_delete

    def watch(*args: Any, **kwargs: Any) -> Any:
        seen.append(_tracked(capsules))
        return real(*args, **kwargs)

    monkeypatch.setattr(capsule_delete, "execute_delete", watch)

    res = _delete(tmp_path, capsules, "bulk")

    assert res.status_code == 200, res.text
    assert seen == [sorted(RUNS), sorted(RUNS)]
    assert _tracked(capsules) == []


def test_a_bulk_delete_keeps_every_capsule_when_the_graph_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    calls: list[list[str]] = []

    def refuse(_kg_path: Path, keys: list[str]) -> None:
        calls.append(keys)
        raise OSError("graph is read-only")

    monkeypatch.setattr(derived, "_forget_keys", refuse)

    res = _delete(tmp_path, capsules, "bulk")

    assert [r["outcome"] for r in res.json()["results"]] == ["error", "error"], res.text
    assert all((capsules / run_id / "capsule.yaml").is_file() for run_id in RUNS)
    assert len(calls) == 1
    assert "read-only" not in res.text


def _bulk_delete_with_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsules: Path, hook: Any
) -> Any:
    """Bulk delete both runs; *hook* gets the route's graph-purge calls, numbered from 1."""
    real = derived.forget_in_knowledge_graph
    calls: list[int] = []

    def hooked(entries: Any, *args: Any) -> None:
        calls.append(1)
        hook(len(calls), lambda: real(entries, *args))

    monkeypatch.setattr(routes, "forget_in_knowledge_graph", hooked)
    return _delete(tmp_path, capsules, "server-bulk")


def test_an_ingest_between_the_batch_purge_and_the_deletes_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    # Listed before the batch is marked, as auto-ingest and `nova kg ingest --all` do.
    pending = [str(capsules / run_id) for run_id in RUNS]
    kg_path = capsules / ".nova" / "kg" / "nova_kg.kuzu"

    def hook(number: int, purge: Any) -> None:
        purge()
        if number == 1:
            IsolatedKG().call(kg_path, "ingest", {"dirs": pending})

    response = _bulk_delete_with_hook(tmp_path, monkeypatch, capsules, hook)

    assert response.json()["summary"]["deleted"] == 2
    assert _agents(capsules) == []


def test_a_second_purge_that_fails_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = _seed(tmp_path, monkeypatch)

    def hook(number: int, purge: Any) -> None:
        if number > 1:
            raise KGBusyError("the store is locked by another process")
        purge()

    body = _bulk_delete_with_hook(tmp_path, monkeypatch, capsules, hook).json()

    assert [(r["outcome"], r["code"]) for r in body["results"]] == [
        ("error", "graph_purge_failed")
    ] * 2
    assert (body["summary"]["deleted"], body["summary"]["errors"]) == (0, 2)
    assert "knowledge-graph" in body["not_erased"]
    assert not any((capsules / run_id).exists() for run_id in RUNS)


def test_a_batch_reads_the_other_manifests_no_more_than_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    bystander = capsules / "bystander"
    bystander.mkdir()
    (bystander / "capsule.yaml").write_text("run_id: bystander\n")
    reads: list[Path] = []
    real = derived.read_capsule_member_or_none

    def counting(path: Path, **kwargs: Any) -> str | None:
        reads.append(path)
        return real(path, **kwargs)

    monkeypatch.setattr(derived, "read_capsule_member_or_none", counting)
    response = _delete(tmp_path, capsules, "server-bulk")

    assert response.json()["summary"]["deleted"] == 2
    # Once for the batch and once for the purge after the deletes.
    assert reads.count(bystander / "capsule.yaml") <= 2


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_names_a_graph_that_may_still_hold_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    neighbour = capsules / "bad-neighbour"
    neighbour.mkdir()
    (neighbour / "capsule.yaml").write_text('run_id: "bad\\q"\n')

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert "knowledge-graph" in res.json()["not_erased"]
    assert _agents(capsules) == sorted(RUNS)
