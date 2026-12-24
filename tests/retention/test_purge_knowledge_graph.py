"""A purge removes the run from the knowledge graph and its ingest tracker."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("kuzu")

from novafabric.kg.capsule_ingest import ingest_capsule_dir  # noqa: E402
from novafabric.kg.ingest_tracker import IngestTracker  # noqa: E402
from novafabric.kg.isolated import IsolatedKG, KGBusyError  # noqa: E402
from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.retention.derived import drop_derived_rows, graph_entry  # noqa: E402
from novafabric.server import capsule_delete  # noqa: E402


def _capsule(store: Path, run_id: str) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    call = {"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "m"}
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
    return capsule


def _kg_path(store: Path) -> Path:
    path = store / ".nova" / "kg" / "nova_kg.kuzu"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _purge(store: Path, run_id: str) -> None:
    graph = graph_entry(store / run_id)
    capsule_delete.execute_delete(
        store,
        run_id,
        None,
        drop_rows=lambda: drop_derived_rows(run_id, store / run_id, graph=graph),
        reap=False,
    )


def _query(store: KGStore, cypher: str) -> list[list[Any]]:
    result: Any = store._conn.execute(cypher)
    rows = []
    while result.has_next():
        rows.append(list(result.get_next()))
    return rows


def test_purge_removes_only_that_run_from_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    store = tmp_path / "capsules"
    graph = KGStore(_kg_path(store))
    graph.init_schema()
    pipeline = KGIngestionPipeline(graph)
    tracker = IngestTracker(_kg_path(store).parent / "ingest_tracker.db")
    for run_id in ("run-gone", "run-kept"):
        capsule = _capsule(store, run_id)
        ingest_capsule_dir(pipeline, capsule)
        tracker.mark(str(capsule.resolve()))
    graph.close()

    _purge(store, "run-gone")

    graph = KGStore(_kg_path(store), read_only=True)
    keys = _query(graph, "MATCH (c:EdgeContribution) RETURN c.id")
    edges = _query(
        graph, "MATCH ()-[e:CALLS]->() RETURN e.call_count, e.representative_capsule_ids"
    )
    graph.close()
    assert keys == [["CALLS|a|m|run-kept"]]
    assert edges == [[1, "run-kept"]]
    assert tracker.all_paths() == [str((store / "run-kept").resolve())]
    tracker.close()


def test_a_graph_that_cannot_be_written_keeps_the_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    store = tmp_path / "capsules"
    capsule = _capsule(store, "run-gone")
    _kg_path(store).write_bytes(b"not a kuzu database" * 512)

    with pytest.raises(capsule_delete.DeleteFailedError):
        _purge(store, "run-gone")

    assert (capsule / "capsule.yaml").is_file()


def _agent_capsule(
    store: Path, name: str, agent: str, tool: str, run_id: str | None = None
) -> Path:
    """A capsule of its own *agent*, in the directory *name*; every agent calls model ``m``."""
    capsule = store / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id or name}\n")
    model = {"event_type": "ModelCallCompleted", "agent_id": agent, "model_id": "m"}
    call = {"event_type": "ToolCallCompleted", "agent_id": agent, "tool_name": tool}
    (capsule / "model-calls.jsonl").write_text(json.dumps(model) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n")
    return capsule


def _ingest(store: Path, *capsules: Path) -> None:
    graph = KGStore(_kg_path(store))
    graph.init_schema()
    pipeline = KGIngestionPipeline(graph)
    for capsule in capsules:
        ingest_capsule_dir(pipeline, capsule)
    graph.close()


def _graph(store: Path) -> dict[str, Any]:
    graph = KGStore(_kg_path(store), read_only=True)
    found: dict[str, Any] = {
        label: sorted(row[0] for row in _query(graph, f"MATCH (n:{label}) RETURN n.id"))
        for label in ("Agent", "Model", "Tool", "MCPServer")
    }
    found["contributions"] = sorted(
        {
            str(row[0]).rsplit("|", 1)[1]
            for row in _query(graph, "MATCH (c:EdgeContribution) RETURN c.id")
        }
    )
    found["issues"] = graph.get_audit()["issues"]
    graph.close()
    return found


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    return tmp_path / "capsules"


def test_purge_deletes_the_edges_and_nodes_only_that_run_used(store: Path) -> None:
    _ingest(
        store,
        _agent_capsule(store, "run-gone", "agent-gone", "srv:secret_tool"),
        _agent_capsule(store, "run-kept", "agent-kept", "other_tool"),
    )

    _purge(store, "run-gone")

    assert _graph(store) == {
        "Agent": ["agent-kept"],
        "Model": ["m"],  # the other run calls it too
        "Tool": ["other_tool"],
        "MCPServer": [],
        "contributions": ["run-kept"],
        "issues": [],
    }


def test_purge_goes_by_the_manifest_run_id_not_the_directory_name(store: Path) -> None:
    _ingest(
        store,
        _agent_capsule(store, "renamed-copy", "agent-b", "tool_b", run_id="run-b"),
        _agent_capsule(store, "run-b", "agent-other", "tool_o", run_id="run-other"),
    )

    _purge(store, "run-b")  # the directory named like the other capsule's run

    assert _graph(store)["Agent"] == ["agent-b"]
    _purge(store, "renamed-copy")
    assert _graph(store)["Agent"] == []


def test_a_run_another_capsule_in_the_store_has_stays_in_the_graph(store: Path) -> None:
    _ingest(
        store,
        _agent_capsule(store, "run-a", "agent-a", "tool_a"),
        _agent_capsule(store, "copy", "agent-a", "tool_a", run_id="run-a"),
    )

    _purge(store, "run-a")

    assert _graph(store)["Agent"] == ["agent-a"]
    _purge(store, "copy")
    assert _graph(store)["Agent"] == []


def test_counts_added_without_a_run_key_stay(store: Path) -> None:
    _ingest(store, _agent_capsule(store, "run-gone", "a", "t"))
    graph = KGStore(_kg_path(store))
    pipeline = KGIngestionPipeline(graph)
    # As the NATS consumer adds it: no contribution key.
    pipeline.ingest_event(
        {"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "m",
         "capsule_id": "run-gone"}
    )
    pipeline.flush_to_store()
    graph.close()

    _purge(store, "run-gone")

    graph = KGStore(_kg_path(store), read_only=True)
    edges = _query(
        graph, "MATCH ()-[e:CALLS]->() RETURN e.call_count, e.representative_capsule_ids"
    )
    graph.close()
    assert edges == [[1, ""]]
    assert _graph(store)["Tool"] == []  # the keyed tool call was all that used it


def test_a_forget_that_fails_midway_changes_nothing(store: Path) -> None:
    _ingest(store, _agent_capsule(store, "run-gone", "a", "t"))
    before = _graph(store)
    graph = KGStore(_kg_path(store))
    real = graph._conn

    class _FailsOnNodeDelete:
        def execute(self, query: str, *args: Any) -> Any:
            if "DELETE n" in query:
                raise RuntimeError("disk full")
            return real.execute(query, *args)

        def close(self) -> None:
            real.close()

    graph._conn = _FailsOnNodeDelete()
    with pytest.raises(RuntimeError, match="disk full"):
        graph.forget_run(["run-gone"])
    graph.close()

    assert _graph(store) == before


@pytest.mark.parametrize("busy_times", [1, 100])
def test_purge_waits_a_little_for_a_busy_graph(
    store: Path, monkeypatch: pytest.MonkeyPatch, busy_times: int
) -> None:
    _ingest(store, _agent_capsule(store, "run-gone", "a", "t"))
    calls: list[str] = []
    real = IsolatedKG.call

    def busy_first(self: IsolatedKG, *args: Any) -> Any:
        calls.append(args[1])
        if len(calls) <= busy_times:
            raise KGBusyError("the store is locked by another process")
        return real(self, *args)

    monkeypatch.setattr(IsolatedKG, "call", busy_first)
    monkeypatch.setattr("novafabric.retention.derived._GRAPH_BUSY_PAUSE_S", 0.0)

    if busy_times == 1:
        _purge(store, "run-gone")
        assert len(calls) == 2
        assert not (store / "run-gone").exists()
    else:
        with pytest.raises(capsule_delete.DeleteFailedError):
            _purge(store, "run-gone")
        assert (store / "run-gone").is_dir()
