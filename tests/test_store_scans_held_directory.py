"""A scan of the capsule store keeps or writes nothing from a run swapped under it.

A scan lists the run directories and then reads them one by one. Between the two, and
between two reads of one run, a name can be made to mean another directory. What a scan
stores, publishes or writes must come from the directory it listed, or not happen.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleEntryError
from novafabric.capture import record_roles
from novafabric.cli.main import app
from novafabric.compliance.audit import bundle as audit_bundle
from novafabric.compliance.euaiact import EuAiActExporter
from novafabric.compliance.export.aibom import AIBOMExporter
from novafabric.cost import clickhouse_store
from novafabric.query import content_index
from novafabric.serve import capsule_loader
from novafabric.serve.capsule_watcher import CapsuleWatcher

RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
#: Listed after RUN: a scan goes on to it.
OTHER = "01HZZZZZZZZZZZZZZZZZZZZZZB"
#: Only in the directory outside the capsule store.
SECRET = "outside-9f27c1"

BOTH_WAYS = pytest.mark.parametrize("undo", [False, True], ids=["swapped", "swapped-and-back"])


def _capsule(directory: Path, run_id: str, note: str) -> Path:
    directory.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "status": note,
        "command": [note],
        "exit_code": 0,
        "created_at": "2026-01-02T10:00:00Z",
    }
    call = {
        "model_call_id": f"call-{note}",
        "gen_ai.system": "local",
        "gen_ai.request.model": note,
        "started_at": "2026-01-02T10:00:00Z",
    }
    (directory / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    (directory / "redaction-proof.json").write_text("{}")
    return directory


def _store(tmp_path: Path) -> tuple[Path, Path, Path]:
    """``(store, the run that gets swapped, the directory put in its place)``."""
    store = tmp_path / "capsules"
    run = _capsule(store / RUN, RUN, "kept")
    _capsule(store / OTHER, OTHER, "neighbour")
    return store, run, _capsule(tmp_path / "outside", RUN, SECRET)


def _swap_during(
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    run: Path,
    outside: Path,
    undo: bool,
) -> list[bool]:
    """At the first ``owner.name`` call about *run*, make its name a link to *outside*.

    With *undo* the name means the old directory again as soon as that call returns.
    """
    real: Callable[..., Any] = getattr(owner, name)
    aside = run.parent.parent / "aside"
    done: list[bool] = []

    def swapping(*args: Any, **kwargs: Any) -> Any:
        about_run = any(
            isinstance(value, Path) and (value == run or run in value.parents)
            for value in args
        )
        if done or not about_run:
            return real(*args, **kwargs)
        done.append(True)
        run.rename(aside)
        run.symlink_to(outside, target_is_directory=True)
        try:
            return real(*args, **kwargs)
        finally:
            if undo:
                run.unlink()
                aside.rename(run)

    monkeypatch.setattr(owner, name, swapping)
    return done


def _everything_in(database: Path) -> str:
    conn = sqlite3.connect(database)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return "\n".join(
            f"{table}: {row}" for table in tables for row in conn.execute(f"SELECT * FROM {table}")
        )
    finally:
        conn.close()


@BOTH_WAYS
@pytest.mark.parametrize(
    ("module", "name"),
    [(capsule_loader, "load_manifest_for_index"), (content_index, "extract_docs")],
    ids=["manifest", "search-text"],
)
def test_indexing_every_run_stores_nothing_of_a_swapped_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, name: str, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    database = tmp_path / "registry.db"
    swapped = _swap_during(monkeypatch, module, name, run, outside, undo)
    watcher = CapsuleWatcher(store, db_path=database, backend="polling")
    try:
        watcher.ingest_all()
    finally:
        watcher.close()
    assert swapped
    stored = _everything_in(database)
    assert SECRET not in stored
    assert str(outside) not in stored
    assert "neighbour" in stored


@BOTH_WAYS
@pytest.mark.parametrize(
    ("module", "name"),
    [(capsule_loader, "load_manifest_for_index"), (content_index, "extract_docs")],
    ids=["manifest", "search-text"],
)
def test_reindexing_search_stores_nothing_of_a_swapped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, name: str, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    database = tmp_path / "search.db"
    swapped = _swap_during(monkeypatch, module, name, run, outside, undo)
    conn = sqlite3.connect(database)
    try:
        content_index.reindex(conn, store)
        conn.commit()
    finally:
        conn.close()
    assert swapped
    stored = _everything_in(database)
    assert SECRET not in stored
    assert "neighbour" in stored


class _CostStore:
    """A ClickHouse client that keeps what it is given."""

    def __init__(self) -> None:
        self.inserted: list[str] = []

    def query(self, *args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(result_rows=[])

    def command(self, *args: Any, **kwargs: Any) -> int:
        return 0

    def insert(self, *args: Any, **kwargs: Any) -> None:
        self.inserted.append(repr((args, kwargs)))


@BOTH_WAYS
def test_cost_ingest_sends_nothing_of_a_swapped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    client = _CostStore()
    monkeypatch.setattr(clickhouse_store, "_get_client", lambda: client)
    swapped = _swap_during(
        monkeypatch, record_roles, "read_logical_model_calls", run, outside, undo
    )
    results = clickhouse_store.ingest_all_capsules(store)
    assert swapped
    assert results == {RUN: -1, OTHER: 1}
    assert SECRET not in "".join(client.inserted)


def test_cost_ingest_does_not_follow_a_linked_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, outside = _store(tmp_path)
    (store / "latest").symlink_to(outside, target_is_directory=True)
    client = _CostStore()
    monkeypatch.setattr(clickhouse_store, "_get_client", lambda: client)
    assert clickhouse_store.ingest_all_capsules(store) == {RUN: 1, OTHER: 1}
    assert SECRET not in "".join(client.inserted)


@BOTH_WAYS
@pytest.mark.parametrize("name", ["list_capsule", "read_capsule_file"])
def test_an_audit_bundle_carries_nothing_of_a_swapped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    coverage = SimpleNamespace(capsule_ids=[RUN], integrity_not_established_capsule_ids=[])
    swapped = _swap_during(monkeypatch, audit_bundle, name, run, outside, undo)
    with pytest.raises(CapsuleEntryError):
        audit_bundle.collect_evidence(store, SimpleNamespace(coverages=[coverage]))  # type: ignore[arg-type]
    assert swapped


@BOTH_WAYS
def test_an_ai_act_export_holds_nothing_of_a_swapped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    swapped = _swap_during(monkeypatch, EuAiActExporter, "_manifest_text", run, outside, undo)
    with pytest.raises(CapsuleEntryError):
        EuAiActExporter(store).export()
    assert swapped


def test_the_scans_still_read_a_store_that_is_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = _store(tmp_path)
    linked = tmp_path / "linked-store"
    linked.symlink_to(store, target_is_directory=True)
    coverage = SimpleNamespace(capsule_ids=[RUN], integrity_not_established_capsule_ids=[])
    carried = audit_bundle.collect_evidence(linked, SimpleNamespace(coverages=[coverage]))  # type: ignore[arg-type]
    assert f"capsules/{RUN}/capsule.yaml" in [name for name, _ in carried]
    assert [r["run_id"] for r in EuAiActExporter(linked).export()] == [RUN, OTHER]
    client = _CostStore()
    monkeypatch.setattr(clickhouse_store, "_get_client", lambda: client)
    assert clickhouse_store.ingest_all_capsules(linked) == {RUN: 1, OTHER: 1}
    database = tmp_path / "registry.db"
    watcher = CapsuleWatcher(linked, db_path=database, backend="polling")
    try:
        assert watcher.ingest_all() == 2
    finally:
        watcher.close()
    assert str(store / RUN) in _everything_in(database)


def test_generating_every_aibom_does_not_write_through_a_linked_entry(tmp_path: Path) -> None:
    store, _, outside = _store(tmp_path)
    (store / "latest").symlink_to(outside, target_is_directory=True)
    result = CliRunner().invoke(app, ["aibom", "generate", "--all", "--capsules-dir", str(store)])
    assert result.exit_code == 0, result.output
    assert "1 linked capsule(s) not followed" in result.output
    assert not (outside / "aibom.json").exists()


@BOTH_WAYS
def test_generating_every_aibom_writes_nothing_for_a_swapped_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: bool
) -> None:
    store, run, outside = _store(tmp_path)
    swapped = _swap_during(monkeypatch, AIBOMExporter, "build_aibom", run, outside, undo)
    result = CliRunner().invoke(app, ["aibom", "generate", "--all", "--capsules-dir", str(store)])
    assert swapped, result.output
    assert result.exit_code == 1, result.output
    assert not (outside / "aibom.json").exists()
    assert not (run / "aibom.json").exists()
    assert (store / OTHER / "aibom.json").exists(), result.output


def test_generating_every_aibom_names_a_run_whose_manifest_is_a_link(tmp_path: Path) -> None:
    store, run, outside = _store(tmp_path)
    (run / "capsule.yaml").unlink()
    (run / "capsule.yaml").symlink_to(outside / "capsule.yaml")
    result = CliRunner().invoke(app, ["aibom", "generate", "--all", "--capsules-dir", str(store)])
    assert result.exit_code == 1, result.output
    assert RUN in result.output
    assert "1 failed" in result.output
    assert not (run / "aibom.json").exists()
    assert (store / OTHER / "aibom.json").exists(), result.output


@pytest.fixture
def closed_directory(tmp_path: Path) -> Iterator[Path]:
    """A mode-000 directory with no manifest in the store, as ``lost+found`` is."""
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 directory")
    closed = tmp_path / "capsules" / "lost+found"
    closed.mkdir(parents=True)
    closed.chmod(0)
    yield closed
    closed.chmod(0o700)


def test_an_ai_act_export_lists_a_closed_directory_as_skipped(
    tmp_path: Path, closed_directory: Path
) -> None:
    _store(tmp_path)
    skipped: list[str] = []
    records = EuAiActExporter(tmp_path / "capsules").export(skipped=skipped)
    assert [r["run_id"] for r in records] == [RUN, OTHER]
    assert skipped == [closed_directory.name]


def test_generating_every_aibom_passes_over_a_closed_directory(
    tmp_path: Path, closed_directory: Path
) -> None:
    store, _, _ = _store(tmp_path)
    result = CliRunner().invoke(app, ["aibom", "generate", "--all", "--capsules-dir", str(store)])
    assert result.exit_code == 0, result.output
    assert "2 written" in result.output
