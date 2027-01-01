"""``restore --force`` keeps what was decided since the set was taken.

A legal hold written beside a linked capsule store stays in force when the link is
replaced, a destination behind a broken link refuses the restore before anything
moves, and a capsule that a retention purge erased does not come back.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO

import pytest
from typer.testing import CliRunner

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.coverage import HOME_CAPSULE_TREES
from novafabric.backup.restore import RestoreError, _not_before, _purged_ids
from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import ErasureHeldReceipt, ErasureReceipt
from novafabric.pii.erasure_audit import audit_erasure
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.derived import drop_index_rows
from novafabric.retention.holds import active_hold_ids, release_hold
from novafabric.retention.models import PURGE_RESIDUE_REASON

_POLICY = (
    "registry: prod\nretention_days: 1\nbindings:\n"
    "  - {id: purge-old, match: {tag: trade}, window: P90D, action: purge}\n"
)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    deks = DEKStore(home / "dek.db")
    deks.get_or_create_dek("subj")
    deks.close()
    return home


def _capsule(store: Path, run_id: str, *, old: bool = False) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True, exist_ok=True)
    age = timedelta(days=400 if old else 0)
    manifest = {
        "run_id": run_id,
        "created_at": (datetime.now(tz=timezone.utc) - age).isoformat(),
        "metadata": {"tags": "trade" if old else "other"},
    }
    (capsule / "capsule.json").write_text(json.dumps(manifest))
    return capsule


def _policy(home: Path) -> None:
    (home / "registries" / "prod").mkdir(parents=True, exist_ok=True)
    (home / "registries" / "prod" / "retention-policy.yaml").write_text(_POLICY)


def _nova(*args: str, exit_code: int = 0) -> None:
    result = CliRunner().invoke(app, list(args), catch_exceptions=False)
    assert result.exit_code == exit_code, result.output


def _purge(exit_code: int = 0) -> None:
    _nova("retention", "apply", "-r", "prod", "--yes", exit_code=exit_code)


def _ledger(root: Path, hold_id: str, *, released_at: str | None = None) -> Path:
    path = root / "reg" / "holds.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"hold_id": hold_id, "registry": "reg", "released_at": released_at}
    with path.open("a") as handle:
        handle.write(json.dumps(record) + "\n")
    return path


def _link_the_store(home: Path, tmp_path: Path, tree: str = "capsules") -> Path:
    """Move ``<home>/<tree>`` to other storage behind a link; return that storage."""
    disk = tmp_path / "mnt" / "x"
    disk.mkdir(parents=True, exist_ok=True)
    (home / tree).rename(disk / tree)
    (home / tree).symlink_to(disk / tree)
    return disk


def _erase(home: Path) -> object:
    deks = DEKStore(home / "dek.db")
    try:
        return deks.erase_subject("subj", [], retention_months=0)
    finally:
        deks.close()


def _step(result: object, name: str) -> str:
    return next(s.detail for s in result.steps if s.name == name)  # type: ignore[attr-defined]


# -- legal holds beside a replaced store link --------------------------------


def test_a_hold_beside_a_replaced_store_link_still_refuses_an_erasure(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")
    (disk / "registries" / "reg" / "retention-policy.yaml").write_text("registry: reg\n")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not (home / "capsules").is_symlink()
    assert "1 legal hold record(s)" in _step(result, "prepare-home")
    assert "retention-policy.yaml" in _step(result, "prepare-home")
    assert isinstance(_erase(home), ErasureHeldReceipt)
    # And it can be released, after which the erasure goes through.
    release_hold("hold-beside", actor="test")
    assert isinstance(_erase(home), ErasureReceipt)


def test_a_released_hold_beside_the_old_store_is_not_carried(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-old", released_at="2026-01-01T00:00:00+00:00")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert not (home / "registries" / "reg").exists()
    assert "legal hold" not in _step(result, "prepare-home")
    assert isinstance(_erase(home), ErasureReceipt)


def test_a_carried_hold_survives_the_ledger_the_set_brings_back(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    ledger = _ledger(home / "registries", "hold-in-set")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    ledger.unlink()  # so the set's ledger is written where the carried line was put
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")

    restore_backup(archive, home=home, force=True)

    assert sorted(active_hold_ids("reg")) == ["hold-beside", "hold-in-set"]


def test_holds_that_cannot_be_read_keep_erasure_refused(home: Path, tmp_path: Path) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _link_the_store(home, tmp_path)
    (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    result = restore_backup(archive, home=home, force=True)

    assert "could not be read" in _step(result, "prepare-home")
    [hold_id] = active_hold_ids()
    assert hold_id.startswith("hold-unread-")
    prepared = next(s for s in result.steps if s.name == "prepare-home")
    assert prepared.command == f"nova hold release {hold_id}"  # printed unfolded
    assert "`nova hold release" not in prepared.detail
    assert isinstance(_erase(home), ErasureHeldReceipt)
    release_hold(hold_id, actor="test")
    assert active_hold_ids() == []


@pytest.mark.parametrize("away", [False, True])
def test_a_second_forced_restore_keeps_the_hold_and_the_held_key(
    home: Path, tmp_path: Path, away: bool
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    receipt = _erase(home)  # each restore brings the key back and replays this erasure
    assert isinstance(receipt, ErasureReceipt)
    audit_erasure("subj", receipt, actor="test", via="nova pii erase")
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")
    if away:
        (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    in_force: list[list[str]] = []
    for _ in range(2):
        result = restore_backup(archive, home=home, force=True)
        # The replay reports the held key instead of destroying it.
        assert "crypto-shred-replay" in [s.name for s in result.steps if not s.ok]
        in_force.append(sorted(active_hold_ids()))
        assert isinstance(_erase(home), ErasureHeldReceipt)
        deks = DEKStore(home / "dek.db")
        assert deks.get_dek("subj") is not None
        deks.close()

    first, second = in_force
    assert first == second  # neither lost nor placed twice
    assert first[0].startswith("hold-unread-") if away else first == ["hold-beside"]


def test_a_broken_external_store_link_refuses_before_anything_moves(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "data" / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    _capsule(store, "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    link = tmp_path / "linked-capsules"
    link.symlink_to(tmp_path / "away" / "capsules")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(link))
    before = sorted(p.name for p in home.iterdir())

    with pytest.raises(RestoreError, match="does not resolve.*Nothing was changed"):
        restore_backup(archive, home=home, force=True)

    assert sorted(p.name for p in home.iterdir()) == before


# -- the same for every capsule tree of the home ------------------------------


def _deletable(store: Path, run_id: str) -> Path:
    capsule = _capsule(store, run_id)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")  # what delete looks for
    return capsule


def _exit_code(*args: str) -> int:
    return CliRunner().invoke(app, list(args), catch_exceptions=False).exit_code


def _delete_run(store: Path, run_id: str) -> int:
    return _exit_code(
        "capsule", "delete", run_id, "-r", "prod", "--force", "--capsule-dir", str(store)
    )


def _erase_run(store: Path) -> int:
    return _exit_code(
        "pii", "erase", "subj", "--retention-months", "0", "--capsule-dir", str(store)
    )


def _has_key(home: Path) -> bool:
    deks = DEKStore(home / "dek.db")
    try:
        return deks.get_dek("subj") is not None
    finally:
        deks.close()


@pytest.mark.parametrize("chain", [False, True])
@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_every_tree_keeps_its_holds_over_repeated_restores(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tree: str, chain: bool
) -> None:
    if tree == "capsules":  # capture writes elsewhere; the home's tree still counts
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "data" / "capsules"))
        _capsule(tmp_path / "data" / "capsules", "other")
    store = home / tree
    _deletable(store, "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path, tree)
    if chain:
        hop = tmp_path / "hop" / tree
        hop.parent.mkdir()
        hop.symlink_to(disk / tree)
        store.unlink()
        store.symlink_to(hop)
    _ledger(disk / "registries", "hold-beside")
    assert _delete_run(store, "run1") != 0
    assert _erase_run(store) == 3

    for _ in range(2):
        result = restore_backup(archive, home=home, force=True)

        assert result.ok, [s for s in result.steps if not s.ok]
        assert not store.is_symlink()
        # Both are tried before either is judged: (delete refused, erase exit code).
        assert (_delete_run(store, "run1") != 0, _erase_run(store)) == (True, 3)
        assert (store / "run1" / "capsule.yaml").is_file()
        assert _has_key(home)
        assert active_hold_ids() == ["hold-beside"]

    # Released, it binds nothing any more.
    release_hold("hold-beside", actor="test")
    assert _delete_run(store, "run1") == 0
    assert not (store / "run1").exists()
    assert _erase_run(store) == 0
    assert not _has_key(home)


def test_without_an_active_hold_a_run_can_be_deleted_after_the_restore(
    home: Path, tmp_path: Path
) -> None:
    _deletable(home / "runs", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path, "runs")
    _ledger(disk / "registries", "hold-old", released_at="2026-01-01T00:00:00+00:00")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "legal hold" not in _step(result, "prepare-home")
    assert _delete_run(home / "runs", "run1") == 0
    assert _erase_run(home / "runs") == 0


def test_an_erasure_is_not_replayed_over_a_hold_beside_the_runs(
    home: Path, tmp_path: Path
) -> None:
    _deletable(home / "runs", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    receipt = _erase(home)
    assert isinstance(receipt, ErasureReceipt)
    audit_erasure("subj", receipt, actor="test", via="nova pii erase")
    disk = _link_the_store(home, tmp_path, "runs")
    _ledger(disk / "registries", "hold-beside")

    result = restore_backup(archive, home=home, force=True)

    assert "crypto-shred-replay" in [s.name for s in result.steps if not s.ok]
    assert _has_key(home)


def test_trees_on_the_same_storage_have_their_holds_copied_once(
    home: Path, tmp_path: Path
) -> None:
    for tree in HOME_CAPSULE_TREES:
        _capsule(home / tree, f"in-{tree}")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    for tree in HOME_CAPSULE_TREES:
        disk = _link_the_store(home, tmp_path, tree)
    _ledger(disk / "registries", "hold-beside")
    (disk / "registries" / "reg" / "retention-policy.yaml").write_text("registry: reg\n")
    alias = tmp_path / "alias"  # another spelling of the same place
    alias.symlink_to(disk)

    result = restore_backup(archive, home=home, force=True, capsule_dir=alias / "capsules")

    detail = _step(result, "prepare-home")
    assert "1 legal hold record(s)" in detail
    assert detail.count("retention-policy.yaml") == 1
    ledger = home / "registries" / "reg" / "holds.jsonl"
    assert len(ledger.read_text().splitlines()) == 1


def test_a_backup_names_the_holds_beside_linked_runs(home: Path, tmp_path: Path) -> None:
    _capsule(home / "runs", "run1")
    disk = _link_the_store(home, tmp_path, "runs")
    _ledger(disk / "registries", "hold-beside")

    result = create_backup(tmp_path / "set.tar.gz", home=home)

    row = next(c for c in result.manifest.coverage if c.component == "legacy-holds")
    assert row.status == "skipped"
    assert str(disk / "registries") in (row.detail or "")


# -- capsules that a retention purge erased ----------------------------------


def test_a_purged_capsule_stays_erased_after_restoring_an_older_set(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _capsule(home / "capsules", "cap-kept")
    (home / "scores" / "cap-old").mkdir(parents=True)
    (home / "scores" / "cap-old" / "seal.jsonl").write_text("{}\n")
    conn = sqlite3.connect(home / "metadata.db")
    conn.execute("CREATE TABLE runs (run_id TEXT)")
    conn.executemany("INSERT INTO runs VALUES (?)", [("cap-old",), ("cap-kept",)])
    conn.commit()
    conn.close()
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    assert not (home / "capsules" / "cap-old").exists()

    first = restore_backup(archive, home=home, force=True)
    # The log that records the purge was moved aside by the first restore.
    second = restore_backup(archive, home=home, force=True)

    for result in (first, second):
        assert result.ok, [s for s in result.steps if not s.ok]
        assert "NOT restored" in _step(result, "extract")
        assert "cap-old" in _step(result, "capsule-erasure-replay")
    assert not (home / "capsules" / "cap-old").exists()
    assert not (home / "scores" / "cap-old").exists()
    assert (home / "capsules" / "cap-kept" / "capsule.json").is_file()
    conn = sqlite3.connect(home / "metadata.db")
    assert conn.execute("SELECT run_id FROM runs").fetchall() == [("cap-kept",)]
    conn.close()


def test_a_manifest_only_restore_drops_the_rows_of_a_purged_capsule(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _capsule(home / "capsules", "cap-kept")
    conn = sqlite3.connect(home / "registry.db")
    ensure_runs_cache(conn)
    conn.executemany(
        "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)",
        [(i, str(home / "capsules" / i)) for i in ("cap-old", "cap-kept")],
    )
    conn.commit()
    conn.close()
    adapter = InMemoryWormAdapter()
    archive = create_backup(
        tmp_path / "set.tar.gz", home=home, profile="manifest", adapter=adapter
    ).archive_path
    _purge()

    result = restore_backup(archive, home=home, force=True, adapter=adapter)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "cap-old" in _step(result, "capsule-erasure-replay")
    conn = sqlite3.connect(home / "registry.db")
    assert conn.execute("SELECT run_id FROM runs_cache").fetchall() == [("cap-kept",)]
    conn.close()


@pytest.mark.parametrize("bad", ["no/such", ".", "..", "nul\0byte"])
def test_a_record_that_names_no_folder_does_not_stop_the_other_rows(
    tmp_path: Path, bad: str
) -> None:
    (tmp_path / "capsules").mkdir()
    metadata = tmp_path / "metadata.db"
    conn = sqlite3.connect(metadata)
    conn.execute("CREATE TABLE runs (run_id TEXT)")
    conn.execute("INSERT INTO runs VALUES ('cap-old')")
    conn.commit()
    conn.close()

    drop_index_rows(
        ["cap-old", bad], registry=None, metadata=metadata, stores=[tmp_path / "capsules"]
    )

    conn = sqlite3.connect(metadata)
    assert conn.execute("SELECT run_id FROM runs").fetchall() == []
    conn.close()


def test_an_ordinary_delete_is_undone_by_a_restore(home: Path, tmp_path: Path) -> None:
    capsule = _capsule(home / "capsules", "cap-old", old=True)
    (capsule / "capsule.yaml").write_text("run_id: cap-old\n")  # what delete looks for
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _nova("capsule", "delete", "cap-old", "--registry", "prod", "--force")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert (home / "capsules" / "cap-old" / "capsule.json").is_file()
    assert "capsule-erasure-replay" not in [s.name for s in result.steps]


def test_a_capsule_written_again_after_its_purge_is_restored(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _purge()
    _capsule(home / "capsules", "cap-old")  # imported again, then backed up
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert (home / "capsules" / "cap-old" / "capsule.json").is_file()


def test_a_skipped_external_capsule_leaves_the_live_one_in_place(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "data" / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    _policy(home)
    _capsule(store, "cap-old", old=True)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    again = _capsule(store, "cap-old") / "capsule.json"
    written = again.read_text()

    result = restore_backup(archive, home=home, force=True)

    assert "NOT restored" in _step(result, "extract")
    assert again.read_text() == written


def test_which_purge_records_keep_a_capsule_out(tmp_path: Path) -> None:
    since = "2026-06-01T00:00:00+00:00"
    base = {"action": "purge", "swept_at": "2026-06-02T00:00:00Z"}
    records = {
        "applied": {"outcome": "applied"},
        "residue": {"outcome": "error", "reason": f"{PURGE_RESIDUE_REASON} at /x"},
        "no-time": {"outcome": "applied", "swept_at": None},
        "older": {"outcome": "applied", "swept_at": "2026-05-31T23:59:59Z"},
        "failed": {"outcome": "error", "reason": "backend_error: disk"},
        "held": {"outcome": "skipped"},
        "shredded": {"outcome": "applied", "action": "crypto-shred"},
    }
    log = tmp_path / "audit.jsonl"
    log.write_text(
        "".join(
            json.dumps(
                {"event_type": "retention.action", "details": base | extra | {"item_id": i}}
            )
            + "\n"
            for i, extra in records.items()
        )
    )

    assert _purged_ids(log, since) == {"applied", "residue", "no-time"}
    assert _not_before("2026-05-01T00:00:00", since)  # no offset: cannot compare


# -- what else the set holds of an erased run --------------------------------


def _shared_run(home: Path, neighbour: str) -> None:
    """``cap-old``, due for a purge, beside a capsule with the manifest *neighbour*."""
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    other = home / "capsules" / "copy-dir"
    other.mkdir()
    (other / "capsule.yaml").write_text(neighbour)
    conn = sqlite3.connect(home / "metadata.db")
    conn.execute("CREATE TABLE runs (run_id TEXT)")
    conn.execute("INSERT INTO runs VALUES ('cap-old')")
    conn.commit()
    conn.close()
    with LineageStore(home / "registry.db") as store:
        edge = LineageEdge(
            edge_id="e",
            source={"kind": "run", "ref": "cap-old"},
            target={"kind": "model", "ref": "local:m"},
            edge_type="consumed",
            confidence="observed",
            capsule_run_id="cap-old",
        )
        nodes = [node_from_edge_dict(d) for d in (edge.source, edge.target)]
        store.replace_capsule_lineage(nodes, [edge], "cap-old")
    conn = sqlite3.connect(home / "registry.db")
    ensure_runs_cache(conn)
    conn.execute(
        "INSERT INTO runs_cache (run_id, capsule_path) VALUES ('cap-old', ?)",
        (str((home / "capsules" / "cap-old").resolve()),),
    )
    conn.commit()
    conn.close()


def _indexed(home: Path) -> tuple[int, int, int]:
    """How many metadata, lineage and runs-cache rows ``cap-old`` has."""
    counts = []
    for name, table, column in (
        ("metadata.db", "runs", "run_id"),
        ("registry.db", "lineage_edges", "capsule_run_id"),
        ("registry.db", "runs_cache", "run_id"),
    ):
        conn = sqlite3.connect(home / name)
        sql = f"SELECT COUNT(*) FROM {table} WHERE {column} = 'cap-old'"  # noqa: S608
        counts.append(conn.execute(sql).fetchone()[0])
        conn.close()
    return counts[0], counts[1], counts[2]


def test_a_restore_keeps_the_rows_a_remaining_capsule_needs(
    home: Path, tmp_path: Path
) -> None:
    _shared_run(home, "run_id: cap-old\n")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    live = _indexed(home)
    elsewhere = tmp_path / "another-home"

    results = [
        restore_backup(archive, home=target, force=True) for target in (home, elsewhere)
    ]

    # The listing row showed the purged capsule; the next index scan lists the copy.
    assert live == (1, 1, 0)
    for target, result in zip((home, elsewhere), results, strict=True):
        assert result.ok, [s for s in result.steps if not s.ok]
        assert _indexed(target) == live
        assert not (target / "capsules" / "cap-old").exists()


def test_a_restore_that_cannot_tell_whose_rows_they_are_fails(
    home: Path, tmp_path: Path
) -> None:
    _shared_run(home, "run_id: other\n")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    shutil.rmtree(home / "capsules" / "copy-dir")
    _capsule(home / "capsules", "newer")
    (home / "capsules" / "newer" / "capsule.yaml").write_text('run_id: "bad\\q"\n')

    # The store on other storage is not in the set, so it stays with its capsules.
    outside = tmp_path / "outside"
    (home / "capsules").rename(outside)
    result = restore_backup(archive, home=home, force=True, capsule_dir=outside)

    assert not result.ok
    detail = _step(result, "capsule-erasure-replay")
    assert "local-lineage, local-metadata-store" in detail
    assert "newer" in detail
    assert _indexed(home) == (1, 1, 0)


def test_a_restore_does_not_bring_an_erased_run_back_into_the_graph(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _capsule(home / "capsules", "cap-kept")
    folder = home / "capsules" / ".nova" / "kg"
    folder.mkdir(parents=True)
    names = ("nova_kg.kuzu", "nova_kg.kuzu.wal", "ingest_tracker.db")
    for name in names:
        (folder / name).write_text("as it was before the purge")
    before = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    # Nothing erased since: the graph is restored as it was.
    plain = restore_backup(before, home=home, force=True)
    assert plain.ok
    assert "knowledge graph" not in _step(plain, "extract")
    assert sorted(p.name for p in folder.iterdir()) == sorted(names)

    for name in names:
        (folder / name).unlink()  # the purge would refuse to write this stand-in
    _purge()
    result = restore_backup(before, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    detail = _step(result, "extract")
    assert "knowledge graph NOT restored" in detail
    assert "nova kg ingest --all" in detail
    assert not folder.exists()
    assert (home / "capsules" / "cap-kept" / "capsule.json").is_file()


def test_a_graph_configured_elsewhere_in_the_store_is_left_out_too(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    folder = home / "capsules" / "graph"
    folder.mkdir()
    for name in ("my.kuzu", "my.kuzu.wal", "ingest_tracker.db", "notes.txt"):
        (folder / name).write_text("x")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    for name in ("my.kuzu", "my.kuzu.wal", "ingest_tracker.db"):
        (folder / name).unlink()
    monkeypatch.setenv("NOVA_KG_PATH", str(folder / "my.kuzu"))
    _purge(exit_code=4)  # the configured graph is not there, so the erasure is incomplete

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "knowledge graph NOT restored" in _step(result, "extract")
    assert [p.name for p in folder.iterdir()] == ["notes.txt"]


def test_a_live_graph_outside_the_home_stays_when_the_one_in_the_set_is_left_out(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    _policy(home)
    _capsule(store, "cap-old", old=True)
    graph = store / ".nova" / "kg" / "nova_kg.kuzu"
    graph.parent.mkdir(parents=True)
    graph.write_text("before the purge")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    graph.unlink()
    _purge()
    graph.write_text("after the purge")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "knowledge graph NOT restored" in _step(result, "extract")
    assert graph.read_text() == "after the purge"


def test_a_purge_on_record_only_in_the_present_homes_aside_log_is_kept(
    home: Path, tmp_path: Path
) -> None:
    """An older set restored over the present home moved the record of the purge aside."""
    _policy(home)
    _capsule(home / "capsules", "cap-kept")
    _capsule(home / "capsules", "cap-first", old=True)
    _purge()  # so that the older set has a log
    older = create_backup(tmp_path / "older.tar.gz", home=home).archive_path
    _capsule(home / "capsules", "cap-old", old=True)
    later = create_backup(tmp_path / "later.tar.gz", home=home).archive_path
    _purge()
    assert restore_backup(older, home=home, force=True).ok
    assert "cap-old" not in (tmp_path / "audit.jsonl").read_text()  # only the aside log has it
    other = tmp_path / "other-home"

    result = restore_backup(later, home=other, force=True)

    assert not (other / "capsules" / "cap-old").exists(), [s.detail for s in result.steps]


@pytest.mark.parametrize("how", ["unlistable", "not-mounted"])
def test_a_present_home_whose_logs_cannot_be_read_is_refused_before_anything(
    home: Path, tmp_path: Path, how: str
) -> None:
    """A purge on record only there must not be written back while the restore says ok."""
    if how == "unlistable" and os.geteuid() == 0:
        pytest.skip("needs file permissions")
    (home / "dek.db").unlink()  # no key to fail the restore on
    _policy(home)
    _capsule(home / "capsules", "cap-first", old=True)
    _purge()
    older = create_backup(tmp_path / "older.tar.gz", home=home).archive_path
    _capsule(home / "capsules", "cap-old", old=True)
    later = create_backup(tmp_path / "later.tar.gz", home=home).archive_path
    _purge()
    assert restore_backup(older, home=home, force=True).ok
    if how == "unlistable":
        home.chmod(0o300)
    else:
        home.rename(tmp_path / "away")
        home.symlink_to(tmp_path / "unmounted" / "home")
    other = tmp_path / "other-home"

    try:
        with pytest.raises(RestoreError, match="Nothing was changed") as refused:
            restore_backup(later, home=other, force=True)
    finally:
        if how == "unlistable":
            home.chmod(0o700)

    assert str(home) in str(refused.value)
    assert not (other / "capsules").exists()


def test_a_carried_hold_survives_a_restore_that_stops_after_the_ledger(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import restore as module

    _capsule(home / "capsules", "run1")
    ledger = _ledger(home / "registries", "hold-in-set")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    ledger.unlink()
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")
    real = module._write_member_bytes

    def write(fh: IO[bytes], dst: Path, *, mode: int = 0o644) -> None:
        real(fh, dst, mode=mode)
        if dst.name == "holds.jsonl":
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(module, "_write_member_bytes", write)

    result = restore_backup(archive, home=home, force=True)

    assert not result.ok
    assert "hold-beside" in active_hold_ids("reg")
