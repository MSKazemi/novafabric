"""A delete that fails keeps every registry row; one that succeeds removes them all.

The content-search delete used to commit the caller's transaction, so the runs-cache
and search rows, and the lineage of the run ids handled before the last one, were gone
although a later step failed and the capsule was kept.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.query import content_index as ci
from novafabric.retention import derived
from novafabric.retention.derived import drop_derived_rows, drop_index_rows, graph_entry
from novafabric.server import capsule_delete, capsule_index

pytestmark = pytest.mark.skipif(not ci.fts5_available(), reason="needs SQLite FTS5")

IDS = ["renamed-dir", "run-gone"]  # the directory name and the manifest's run id


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stored capsule whose two ids have runs-cache, search and lineage rows."""
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in (
        "NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH", "NOVA_KG_PATH", "NOVAFABRIC_JOBS_DB"
    ):
        monkeypatch.delenv(var, raising=False)
    path = home / "capsules" / IDS[0]
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {IDS[1]}\n")
    for run_id in IDS:
        edge = LineageEdge(
            edge_id=f"e-{run_id}",
            source={"kind": "run", "ref": run_id},
            target={"kind": "model", "ref": f"local:{run_id}-asset"},
            edge_type="consumed",
            confidence="observed",
            capsule_run_id=run_id,
        )
        with LineageStore(home / "registry.db") as store:
            nodes = [node_from_edge_dict(d) for d in (edge.source, edge.target)]
            store.replace_capsule_lineage(nodes, [edge], run_id)
    conn = capsule_index.open_index(home / "registry.db")
    for run_id in IDS:
        conn.execute(
            "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)", (run_id, str(path))
        )
        ci.index_docs(conn, run_id, [ci.Doc(run_id, "trace", "trace.jsonl", 1, "needle")])
    conn.commit()
    conn.close()
    with sqlite3.connect(home / "metadata.db") as metadata:
        metadata.execute("CREATE TABLE runs (run_id TEXT)")
    metadata.close()
    return path


def _registry(capsule: Path) -> Path:
    return capsule.parent.parent / "registry.db"


def _rows(capsule: Path) -> tuple[list[str], list[str], list[str]]:
    """The run ids in the runs cache, the search index and the lineage graph."""
    conn = sqlite3.connect(_registry(capsule))
    try:
        conn.execute("INSERT INTO capsule_fts(capsule_fts, rank) VALUES('integrity-check', 1)")
        conn.rollback()
        cache, docs, edges = (
            sorted(row[0] for row in conn.execute(sql))
            for sql in (
                "SELECT run_id FROM runs_cache",
                "SELECT run_id FROM capsule_docs",
                "SELECT capsule_run_id FROM lineage_edges",
            )
        )
        return cache, docs, edges
    finally:
        conn.close()


def _fail(*_: Any) -> None:
    raise RuntimeError("a later step failed")


@pytest.mark.parametrize("partial_schema", [False, True])
def test_a_later_failure_keeps_every_registry_row(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, partial_schema: bool
) -> None:
    if partial_schema:  # completing it must not commit either
        with sqlite3.connect(_registry(capsule)) as conn:
            conn.execute("DROP TABLE capsule_index_state")
        conn.close()
    graph = graph_entry(capsule)

    with monkeypatch.context() as patched:
        patched.setattr(derived, "remove_run_rows", _fail)
        with pytest.raises(RuntimeError, match="later step"):
            drop_derived_rows(capsule.name, capsule, graph=graph)
    assert _rows(capsule) == (IDS, IDS, IDS)

    left: list[str] = []
    drop_derived_rows(capsule.name, capsule, graph=graph, left=left)
    assert _rows(capsule) == ([], [], [])
    assert left == []  # the search delete still pending is not taken for lineage kept


def test_a_failed_restore_replay_keeps_every_registry_row(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = derived.remove_run_lineage

    def fail_on_the_second(conn: sqlite3.Connection, run_id: str) -> None:
        if run_id == IDS[1]:
            _fail()
        real(conn, run_id)

    with monkeypatch.context() as patched:
        patched.setattr(derived, "remove_run_lineage", fail_on_the_second)
        with pytest.raises(RuntimeError, match="later step"):
            drop_index_rows(IDS, registry=_registry(capsule), metadata=None)
    assert _rows(capsule) == (IDS, IDS, IDS)

    kept = drop_index_rows(IDS, registry=_registry(capsule), metadata=None)
    assert kept == ([], [])
    assert _rows(capsule) == ([], [], [])


def test_a_failed_delete_keeps_search_rows_it_could_not_rebuild(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The routes and the CLI pass a connection too: with indexing off, no re-index heals."""
    monkeypatch.setenv("NOVA_CONTENT_INDEX", "off")
    graph = graph_entry(capsule)

    def delete() -> None:
        conn = capsule_index.open_index(_registry(capsule))
        try:
            capsule_delete.execute_delete(
                capsule.parent,
                capsule.name,
                conn,
                drop_rows=lambda: drop_derived_rows(
                    capsule.name, capsule, _registry(capsule), graph=graph
                ),
            )
        finally:
            conn.close()

    with monkeypatch.context() as patched:
        patched.setattr(derived, "remove_run_rows", _fail)
        with pytest.raises(capsule_delete.DeleteFailedError):
            delete()
    assert capsule.is_dir()
    assert _rows(capsule) == (IDS, IDS, IDS)

    delete()
    assert not capsule.exists()
    assert _rows(capsule) == ([], [], [])


def test_replay_jobs_kept_in_the_registry_file_stay_too(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NOVAFABRIC_JOBS_DB`` may name the registry file: creating a table there commits."""
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(_registry(capsule)))
    with sqlite3.connect(_registry(capsule)) as conn:
        conn.execute("CREATE TABLE in_jobs (id TEXT)")
        conn.execute("INSERT INTO in_jobs VALUES ('job')")
    conn.close()

    def remove_jobs(conn: sqlite3.Connection, _: str) -> list[tuple[str, object]]:
        conn.execute("DELETE FROM in_jobs")
        return []

    monkeypatch.setattr(derived, "remove_replay_jobs", remove_jobs)
    monkeypatch.setattr(derived, "remove_run_rows", _fail)
    with pytest.raises(RuntimeError, match="later step"):
        drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule))

    conn = sqlite3.connect(_registry(capsule))
    assert conn.execute("SELECT id FROM in_jobs").fetchall() == [("job",)]
    conn.close()


def test_a_failed_search_delete_undoes_only_itself(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside a caller's transaction: a half-done one would corrupt the full-text index."""
    conn = capsule_index.open_index(_registry(capsule))
    conn.execute("DELETE FROM runs_cache WHERE run_id = ?", (IDS[0],))
    real = ci._delete_run_rows

    def fail_after(conn: sqlite3.Connection, run_id: str) -> None:
        real(conn, run_id)
        _fail()

    with monkeypatch.context() as patched:
        patched.setattr(ci, "_delete_run_rows", fail_after)
        with pytest.raises(RuntimeError, match="later step"):
            ci.delete_run(conn, IDS[0])
    assert conn.in_transaction
    conn.commit()
    conn.close()
    assert _rows(capsule) == ([IDS[1]], IDS, IDS)


def test_a_search_delete_on_its_own_still_commits(capsule: Path) -> None:
    conn = sqlite3.connect(_registry(capsule))
    ci.delete_run(conn, IDS[0])
    assert not conn.in_transaction
    conn.close()
    assert _rows(capsule) == (IDS, [IDS[1]], IDS)
