"""A purge finds the derived rows by the manifest run_id, and keeps a run still stored."""
from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.metadata_store.sqlite import SQLiteMetadataStore
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.retention import derived
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.derived import drop_derived_rows, graph_entry
from novafabric.retention.models import (
    Decision,
    ItemKind,
    PlannedDecision,
    RetentionAction,
    SweepItem,
    SweepOutcome,
)
from novafabric.server import capsule_delete


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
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


def test_the_graph_is_purged_before_the_registry_is_locked(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The graph call can retry for seconds: no SQLite write lock is held meanwhile."""
    capsule = _capsule(home, "run-gone", "run-gone")
    _seed(home, "run-gone", capsule)
    probed: list[str] = []

    def write_the_registry(*_args: object) -> None:
        other = sqlite3.connect(home / "registry.db", timeout=0)
        other.execute("BEGIN IMMEDIATE")  # raises while a delete is uncommitted
        other.rollback()
        other.close()
        probed.append("ok")

    monkeypatch.setattr(derived, "forget_in_knowledge_graph", write_the_registry)

    _purge(capsule)

    assert probed == ["ok"]
    assert _runs(home) == ([], [], [])


@pytest.mark.parametrize("written", ["777", "1_000"])
def test_a_run_id_that_is_not_a_string_is_purged(home: Path, written: str) -> None:
    stored = str(int(written))
    renamed = _capsule(home, "renamed-int", written)
    _seed(home, stored, renamed)

    _purge(renamed)

    assert _runs(home) == ([], [], [])


def test_a_copy_that_writes_the_number_another_way_keeps_the_run(home: Path) -> None:
    original = _capsule(home, "renamed-int", "1000")
    _capsule(home, "copy-dir", "1_000")
    _seed(home, "1000", original)

    _purge(original)

    assert _runs(home) == (["1000"], [], ["1000"])


@pytest.mark.parametrize("damaged", ["run_id: [run-kept\n", "- run-kept\n", ""])
def test_a_damaged_manifest_keeps_the_rows_of_its_directory(home: Path, damaged: str) -> None:
    kept = _capsule(home, "run-kept", "run-kept")
    (kept / "capsule.yaml").write_text(damaged)
    misnamed = _capsule(home, "other-dir", "run-kept")
    _seed(home, "run-kept", kept)

    _purge(misnamed)

    assert _runs(home) == (["run-kept"], ["run-kept"], ["run-kept"])


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs an unreadable file"
)
def test_a_manifest_that_cannot_be_read_keeps_the_rows(home: Path) -> None:
    original = _capsule(home, "dir-a", "run-shared")
    unreadable = _capsule(home, "dir-b", "run-shared")
    _seed(home, "run-shared", unreadable)
    (unreadable / "capsule.yaml").chmod(0)
    try:
        _purge(original)
    finally:
        (unreadable / "capsule.yaml").chmod(0o600)

    assert _runs(home) == (["run-shared"], ["run-shared"], ["run-shared"])


@pytest.mark.parametrize("copies", [0, 1])
def test_tenant_metadata_rows_stay_while_another_capsule_has_the_run(
    home: Path, copies: int
) -> None:
    run_id, tenant = str(uuid.uuid4()), uuid.uuid4()
    _capsule(home, run_id, run_id)
    if copies:
        _capsule(home, "copy-dir", run_id)
    store = SQLiteMetadataStore(home / "metadata.db")
    store.bootstrap()
    with sqlite3.connect(home / "metadata.db") as conn:
        columns = conn.execute("PRAGMA table_info(runs)").fetchall()
        values = {name: "x" for _, name, _, required, _, _ in columns if required}
        values |= {"run_id": run_id, "tenant_id": str(tenant)}
        marks = ",".join("?" * len(values))
        conn.execute(f"INSERT INTO runs ({','.join(values)}) VALUES ({marks})", list(values.values()))
    conn.close()

    outcome = capsule_delete.execute_delete(
        home / "capsules", run_id, None, store=store, tenant_id=tenant, reap=False
    )

    conn = sqlite3.connect(home / "metadata.db")
    left = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    conn.close()
    assert (left, outcome.metadata_rows_removed) == (copies, 1 - copies)


def _due(home: Path, name: str) -> PlannedDecision:
    """A plan entry that purges the capsule *name*."""
    now = datetime.now(tz=timezone.utc)
    return PlannedDecision(
        item=SweepItem(
            item_id=name,
            item_kind=ItemKind.CAPSULE,
            created_at=now - timedelta(days=400),
            path=home / "capsules" / name,
        ),
        binding_id="b",
        matched_binding_ids=["b"],
        action=RetentionAction.PURGE,
        due_at=now - timedelta(days=1),
        decision=Decision.DUE,
        reason="due",
    )


def test_a_sweep_reads_the_other_manifests_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("run-one", "run-two"):
        _seed(home, name, _capsule(home, name, name))
    bystander = _capsule(home, "bystander", "bystander")
    reads: list[Path] = []
    real = derived.read_capsule_member_or_none

    def counting(path: Path, **kwargs: object) -> str | None:
        reads.append(path)
        return real(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(derived, "read_capsule_member_or_none", counting)
    plan = [_due(home, name) for name in ("run-one", "run-two")]

    records = SweepExecutor(registry="r", principal="p", audit_log=None).execute(
        plan, dry_run=False
    )

    assert [r.outcome for r in records] == [SweepOutcome.APPLIED] * 2
    assert reads.count(bystander / "capsule.yaml") == 1


#: Manifests of another capsule that may hold any run id: nothing in them says which.
UNKNOWN_MANIFESTS = ['run_id: "bad\\q"\n', 'command: "C:\\q"\n']


def _bad_neighbour(home: Path, manifest: str | None) -> Path:
    """Another capsule: a manifest that does not parse, or (None) a link to nothing."""
    capsule = home / "capsules" / "bad-neighbour"
    capsule.mkdir()
    if manifest is None:
        (capsule / "capsule.yaml").symlink_to(home / "not-there.yaml")
    else:
        (capsule / "capsule.yaml").write_text(manifest)
    return capsule


@pytest.mark.parametrize("manifest", [None, 'run_id: run-else\ncommand: "C:\\q"\n'])
def test_a_bad_manifest_that_cannot_hold_the_run_does_not_keep_its_rows(
    home: Path, manifest: str | None
) -> None:
    purged = _capsule(home, "run-gone", "run-gone")
    _bad_neighbour(home, manifest)
    _seed(home, "run-gone", purged)
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert _runs(home) == ([], [], [])
    assert left == []


def test_a_damaged_manifest_that_states_the_run_id_keeps_the_rows(home: Path) -> None:
    purged = _capsule(home, "dir-a", "run-shared")
    neighbour = _bad_neighbour(home, 'run_id: run-shared\ncommand: "C:\\q"\n')
    _seed(home, "run-shared", neighbour)
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert _runs(home) == (["run-shared"], ["run-shared"], ["run-shared"])
    assert left == []  # they are the other capsule's rows, not a leftover


@pytest.mark.parametrize("manifest", UNKNOWN_MANIFESTS)
def test_rows_kept_on_a_doubt_are_reported(home: Path, manifest: str) -> None:
    purged = _capsule(home, "run-gone", "run-gone")
    _bad_neighbour(home, manifest)
    _seed(home, "run-gone", purged)
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert _runs(home) == (["run-gone"], [], ["run-gone"])
    assert left == ["local-lineage", "local-metadata-store"]
    assert derived.not_erased(kept=left)[:2] == left


def test_a_doubt_without_rows_is_not_reported(home: Path) -> None:
    purged = _capsule(home, "run-gone", "run-gone")
    other = _capsule(home, "run-other", "run-other")
    _bad_neighbour(home, UNKNOWN_MANIFESTS[0])
    _seed(home, "run-other", other)
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert _runs(home) == (["run-other"], ["run-other"], ["run-other"])
    assert left == []


def test_a_graph_that_keeps_the_run_on_a_doubt_is_reported(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    purged = _capsule(home, "run-gone", "run-gone")
    _bad_neighbour(home, UNKNOWN_MANIFESTS[0])
    graph_file = home / "capsules" / ".nova" / "kg" / "nova_kg.kuzu"
    graph_file.parent.mkdir(parents=True)
    graph_file.touch()
    purges: list[list[str]] = []
    monkeypatch.setattr(derived, "_forget_keys", lambda _path, keys: purges.append(keys))
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert purges == [[str(purged.resolve())]]
    assert left == ["knowledge-graph"]


def test_the_delete_command_and_a_sweep_say_the_erasure_is_incomplete(home: Path) -> None:
    for name in ("run-one", "run-two"):
        _seed(home, name, _capsule(home, name, name))
    _bad_neighbour(home, UNKNOWN_MANIFESTS[0])

    deleted = CliRunner().invoke(
        app, ["capsule", "delete", "run-one", "--registry", "r", "--force"]
    )
    records = SweepExecutor(registry="r", principal="p", audit_log=None).execute(
        [_due(home, "run-two")], dry_run=False
    )

    assert deleted.exit_code == 4, deleted.output
    assert "local-lineage, local-metadata-store" in deleted.output
    assert records[0].outcome is SweepOutcome.APPLIED
    assert records[0].not_erased == ["local-lineage", "local-metadata-store"]


#: Manifests of the deleted capsule that do not say which run it has.
UNCLEAR_OWN_MANIFESTS = {
    "states the id, does not parse": 'run_id: run1\ncommand: "C:\\q"\n',
    "cut off in the id": "run_id: [run1\n",
    "not a mapping": "- run1\n",
    "empty": "",
    "no run_id": "status: success\n",
    "undecodable id": b"run_id: run\xff1\n",
    "missing": None,
}


def _unclear(home: Path, manifest: str | bytes | None) -> Path:
    """The capsule of ``run1`` in the directory ``dir1``, its manifest replaced."""
    capsule = _capsule(home, "dir1", "run1")
    _seed(home, "run1", capsule)
    if manifest is None:
        (capsule / "capsule.yaml").unlink()
    else:
        raw = manifest.encode() if isinstance(manifest, str) else manifest
        (capsule / "capsule.yaml").write_bytes(raw)
    return capsule


@pytest.mark.parametrize(
    "manifest", UNCLEAR_OWN_MANIFESTS.values(), ids=UNCLEAR_OWN_MANIFESTS.keys()
)
def test_a_capsule_whose_own_run_is_unclear_is_not_reported_erased(
    home: Path, manifest: str | bytes | None
) -> None:
    capsule = _unclear(home, manifest)
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert _runs(home) == (["run1"], ["run1"], ["run1"])  # not removed on a guess
    assert left == ["local-lineage", "local-metadata-store"]


def test_an_unclear_run_is_named_once_beside_a_doubtful_neighbour(home: Path) -> None:
    capsule = _unclear(home, UNKNOWN_MANIFESTS[0])
    _seed(home, "dir1", capsule)
    _bad_neighbour(home, UNKNOWN_MANIFESTS[1])
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert left == ["local-lineage", "local-metadata-store"]


def test_an_unclear_run_without_rows_left_is_not_reported(home: Path) -> None:
    capsule = _capsule(home, "dir1", "run1")
    _seed(home, "dir1", capsule)
    (capsule / "capsule.yaml").write_text("- run1\n")
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert _runs(home) == ([], [], [])
    assert left == []


def test_a_graph_that_may_hold_an_unclear_run_is_reported(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(home, "dir1", "run1")
    (capsule / "capsule.yaml").write_text("- run1\n")
    graph_file = home / "capsules" / ".nova" / "kg" / "nova_kg.kuzu"
    graph_file.parent.mkdir(parents=True)
    graph_file.touch()
    purges: list[list[str]] = []
    monkeypatch.setattr(derived, "_forget_keys", lambda _path, keys: purges.append(keys))
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert purges == [sorted([str(capsule.resolve()), "dir1"])]  # never "run1"
    assert left == ["knowledge-graph"]


def test_a_postgres_store_is_named_for_an_unclear_run_even_when_rows_went(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    capsule = _unclear(home, "- run1\n")
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    for removed in (0, 1):
        named = derived.not_erased(metadata_rows_removed=removed, kept=left)
        assert named.count("postgresql-metadata-store") == 1


def test_a_legacy_json_manifest_that_gives_the_run_is_complete(home: Path) -> None:
    capsule = _capsule(home, "run1", "run1")
    other = _capsule(home, "run-other", "run-other")
    _seed(home, "run1", capsule)
    _seed(home, "run-other", other)
    (capsule / "capsule.yaml").unlink()
    (capsule / "capsule.json").write_text('{"run_id": "run1"}')
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert _runs(home) == (["run-other"], ["run-other"], ["run-other"])
    assert left == []


def test_the_delete_command_says_an_unclear_run_may_remain(home: Path) -> None:
    capsule = _unclear(home, UNCLEAR_OWN_MANIFESTS["states the id, does not parse"])

    deleted = CliRunner().invoke(app, ["capsule", "delete", "dir1", "--registry", "r", "--force"])

    assert deleted.exit_code == 4, deleted.output
    assert "local-lineage, local-metadata-store" in deleted.output
    assert not capsule.exists()
    assert "local-lineage" in (home.parent / "audit.jsonl").read_text()


def test_the_delete_command_reports_a_healthy_capsule_complete(home: Path) -> None:
    _seed(home, "run1", _capsule(home, "dir1", "run1"))
    _seed(home, "run-other", _capsule(home, "run-other", "run-other"))

    deleted = CliRunner().invoke(app, ["capsule", "delete", "dir1", "--registry", "r", "--force"])

    assert deleted.exit_code == 0, deleted.output
    assert "incomplete" not in deleted.output
    assert _runs(home) == (["run-other"], ["run-other"], ["run-other"])


def test_a_sweep_says_an_unclear_run_may_remain(home: Path) -> None:
    _unclear(home, UNCLEAR_OWN_MANIFESTS["no run_id"])

    records = SweepExecutor(registry="r", principal="p", audit_log=None).execute(
        [_due(home, "dir1")], dry_run=False
    )

    assert records[0].outcome is SweepOutcome.APPLIED
    assert records[0].not_erased == ["local-lineage", "local-metadata-store"]


def test_a_legal_hold_protects_a_capsule_whose_run_is_unclear(home: Path) -> None:
    capsule = _unclear(home, UNCLEAR_OWN_MANIFESTS["states the id, does not parse"])
    held = CliRunner().invoke(app, ["hold", "create", "r", "--reason", "run1"])
    assert held.exit_code == 0, held.output

    deleted = CliRunner().invoke(app, ["capsule", "delete", "dir1", "--registry", "x", "--force"])

    assert deleted.exit_code == 1, deleted.output
    assert "legal hold" in deleted.output
    assert capsule.is_dir()
    assert _runs(home) == (["run1"], ["run1"], ["run1"])


def _reindexed(home: Path, name: str, run_id: str) -> Path:
    """A capsule whose only derived rows are the search rows ``nova search --reindex`` writes."""
    capsule = home / "capsules" / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\ncommand: [find-me]\n")
    result = CliRunner().invoke(app, ["search", "--reindex"])
    assert result.exit_code == 0, result.output
    # The reindex lists the run too; that row is a registry row of the run, not a search row.
    with sqlite3.connect(home / "registry.db") as conn:
        conn.execute("DELETE FROM runs_cache")
    conn.close()
    return capsule


def _search_rows(home: Path) -> tuple[list[str], list[str]]:
    """The run ids with indexed text and with an index-state row."""
    conn = sqlite3.connect(home / "registry.db")
    found = [
        sorted(row[0] for row in conn.execute(f"SELECT run_id FROM {table}"))  # noqa: S608
        for table in ("capsule_docs", "capsule_index_state")
    ]
    conn.close()
    return found[0], found[1]


@pytest.mark.parametrize("table", ["capsule_docs", "capsule_index_state"])
def test_search_index_rows_of_an_unclear_run_are_named(home: Path, table: str) -> None:
    capsule = _reindexed(home, "dir1", "run1")
    (capsule / "capsule.yaml").write_text("- run1\n")
    other = "capsule_index_state" if table == "capsule_docs" else "capsule_docs"
    with sqlite3.connect(home / "registry.db") as conn:
        conn.execute(f"DELETE FROM {other}")  # noqa: S608
    conn.close()

    deleted = CliRunner().invoke(app, ["capsule", "delete", "dir1", "--registry", "r", "--force"])

    assert deleted.exit_code == 4, deleted.output
    assert "local-search-index" in deleted.output
    assert "local-lineage" not in deleted.output


def test_a_reindexed_run_that_is_clear_is_erased_and_not_named(home: Path) -> None:
    capsule = _reindexed(home, "dir1", "run1")
    left: list[str] = []

    drop_derived_rows(capsule.name, capsule, graph=graph_entry(capsule), left=left)

    assert _search_rows(home) == ([], [])
    assert left == []


def test_search_index_rows_kept_on_a_doubt_are_named(home: Path) -> None:
    """The listing row shows the neighbour, so the indexed text of the run stays."""
    purged = _reindexed(home, "run-gone", "run-gone")
    neighbour = _bad_neighbour(home, UNKNOWN_MANIFESTS[0])
    with sqlite3.connect(home / "registry.db") as conn:
        ensure_runs_cache(conn)
        conn.execute(
            "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)",
            ("run-gone", str(neighbour.resolve())),
        )
    conn.close()
    left: list[str] = []

    drop_derived_rows(purged.name, purged, graph=graph_entry(purged), left=left)

    assert _search_rows(home) == (["run-gone"], ["run-gone"])
    assert left == ["local-search-index"]


def test_a_restored_search_index_kept_on_a_doubt_is_named(home: Path) -> None:
    _reindexed(home, "run-gone", "run-gone")
    neighbour = _bad_neighbour(home, UNKNOWN_MANIFESTS[0])
    with sqlite3.connect(home / "registry.db") as conn:
        ensure_runs_cache(conn)
        conn.execute(
            "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)",
            ("run-gone", str(neighbour.resolve())),
        )
    conn.close()
    shutil.rmtree(home / "capsules" / "run-gone")

    remains, unclear = derived.drop_index_rows(
        ["run-gone"],
        registry=home / "registry.db",
        metadata=None,
        stores=[home / "capsules"],
    )

    assert (remains, unclear) == (["local-search-index"], ["bad-neighbour"])
