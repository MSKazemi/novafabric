"""A purge finds the derived rows by the manifest run_id, and keeps a run still stored."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.retention.derived import drop_derived_rows, graph_entry


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    for var in ("NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH", "NOVA_KG_PATH"):
        monkeypatch.delenv(var, raising=False)
    return home


def _capsule(home: Path, name: str, run_id: str) -> Path:
    capsule = home / "capsules" / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    return capsule


def _seed(home: Path, run_id: str, holder: Path) -> None:
    """The rows of *run_id* in every store, its runs-cache row held by *holder*."""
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
    with sqlite3.connect(home / "registry.db") as registry:
        ensure_runs_cache(registry)
        registry.execute(
            "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)",
            (run_id, str(holder.resolve())),
        )
    registry.close()
    with sqlite3.connect(home / "metadata.db") as metadata:
        metadata.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT)")
        metadata.execute("INSERT INTO runs VALUES (?)", (run_id,))
    metadata.close()


def _runs(home: Path) -> tuple[list[str], list[str], list[str]]:
    """The run ids with lineage edges, a runs-cache row and a metadata row."""
    found = []
    for name, sql in (
        ("registry.db", "SELECT capsule_run_id FROM lineage_edges"),
        ("registry.db", "SELECT run_id FROM runs_cache"),
        ("metadata.db", "SELECT run_id FROM runs"),
    ):
        conn = sqlite3.connect(home / name)
        found.append(sorted(row[0] for row in conn.execute(sql)))
        conn.close()
    return found[0], found[1], found[2]


def _purge(capsule: Path) -> None:
    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule))


def test_a_renamed_capsule_is_purged_by_its_manifest_run_id(home: Path) -> None:
    renamed = _capsule(home, "renamed-dir", "run-gone")
    kept = _capsule(home, "run-kept", "run-kept")
    _seed(home, "run-gone", renamed)
    _seed(home, "run-kept", kept)

    _purge(renamed)

    assert _runs(home) == (["run-kept"], ["run-kept"], ["run-kept"])


def test_a_run_another_capsule_still_has_stays(home: Path) -> None:
    original = _capsule(home, "run-shared", "run-shared")
    copy = _capsule(home, "copy-dir", "run-shared")
    _seed(home, "run-shared", copy)

    _purge(original)

    assert _runs(home) == (["run-shared"], ["run-shared"], ["run-shared"])


def test_a_listing_row_of_the_purged_copy_goes(home: Path) -> None:
    """It shows that capsule's manifest; the next index scan lists the one that stays."""
    original = _capsule(home, "run-shared", "run-shared")
    _capsule(home, "copy-dir", "run-shared")
    _seed(home, "run-shared", original)

    _purge(original)

    assert _runs(home) == (["run-shared"], [], ["run-shared"])


def test_a_directory_named_as_another_stored_run_keeps_that_run(home: Path) -> None:
    misnamed = _capsule(home, "run-other", "run-gone")
    other = _capsule(home, "other-dir", "run-other")
    _seed(home, "run-gone", misnamed)
    _seed(home, "run-other", other)

    _purge(misnamed)

    assert _runs(home) == (["run-other"], ["run-other"], ["run-other"])


def test_a_graph_already_purged_still_clears_by_the_manifest_run_id(home: Path) -> None:
    renamed = _capsule(home, "renamed-dir", "run-gone")
    _seed(home, "run-gone", renamed)

    drop_derived_rows(renamed.name, renamed, graph=graph_entry(renamed), in_graph=False)

    assert _runs(home) == ([], [], [])
