"""One bad capsule is skipped, named, and marks the results incomplete.

A lone surrogate or an unreadable file used to abort the reindex or the query, or
drop the run while a search said nothing was missing. A copy that claimed another
run's id replaced that run's search text, and on a store only the CLI wrote the
date and status filters matched nothing.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.query import content_index as ci
from novafabric.query.indexer import scan_capsule
from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache
from novafabric.serve import capsule_loader
from novafabric.serve.capsule_watcher import CapsuleWatcher

pytestmark = pytest.mark.skipif(not ci.fts5_available(), reason="sqlite build lacks FTS5")

needs_permissions = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs a file the reader cannot open"
)

#: A JSON and YAML escape reads as this: a string with no UTF-8 form.
SURROGATE = "\ud800"


def _capsule(
    store: Path, name: str, text: str, *, run_id: str | None = None, model: str = "m"
) -> Path:
    cap = store / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id or name,
        "status": "success",
        "created_at": "2026-12-01T10:00:00Z",
        "command": ["agent"],
    }))
    (cap / "model-calls.jsonl").write_text(json.dumps({
        "gen_ai.request.model": model,
        "gen_ai.request.messages": [{"role": "user", "content": text}],
    }) + "\n")
    return cap


def _found(conn: sqlite3.Connection, word: str) -> list[str]:
    return [hit.run_id for hit in ci.search_content(conn, word)]


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    store = tmp_path / "capsules"
    store.mkdir()
    return store


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(tmp_path / "registry.db")
    yield conn
    conn.close()


def test_a_surrogate_is_replaced_and_later_runs_are_indexed(
    store: Path, conn: sqlite3.Connection
) -> None:
    _capsule(store, "a-bad", f"firstword {SURROGATE} tail", model=f"mod{SURROGATE}el")
    _capsule(store, "b-good", "secondword")

    stats = ci.reindex(conn, store)

    assert (stats.indexed, stats.errors) == (2, [])
    assert _found(conn, "firstword") == ["a-bad"]
    assert _found(conn, "secondword") == ["b-good"]
    assert ci.partly_indexed_runs(conn).total == 0


def test_a_surrogate_in_a_model_name_does_not_fail_a_query(store: Path) -> None:
    cap = _capsule(store, "a-bad", "word", model=f"mod{SURROGATE}el")

    scanned = scan_capsule(cap)
    result = CliRunner().invoke(
        app,
        ["query", "--select", "count()", "--group-by", "model", "--capsule-dir", str(store)],
    )

    assert scanned is not None
    assert [row.model for row in scanned[0]] == ["mod\ufffdel"]
    assert result.exit_code == 0, result.output


@needs_permissions
def test_an_unreadable_manifest_is_named_and_read_once_it_can_be(
    store: Path, conn: sqlite3.Connection
) -> None:
    bad = _capsule(store, "a-bad", "hiddenword")
    _capsule(store, "b-good", "secondword")
    (bad / "capsule.yaml").chmod(0)
    try:
        stats = ci.reindex(conn, store)

        assert stats.indexed == 1
        assert stats.errors == ["a-bad: not indexed (PermissionError)"]
        # Its status was never read, so no filter may leave it out of the notice.
        every: list[dict[str, Any]] = [{}, {"status": "failure"}, {"since": "2030-01-01"}]
        for filters in every:
            assert ci.partly_indexed_runs(conn, **filters).run_ids == ["a-bad"], filters
    finally:
        (bad / "capsule.yaml").chmod(0o600)

    assert ci.reindex(conn, store).errors == []
    assert _found(conn, "hiddenword") == ["a-bad"]
    assert ci.partly_indexed_runs(conn).total == 0


@needs_permissions
def test_an_unreadable_record_file_leaves_the_rest_searchable(
    store: Path, conn: sqlite3.Connection
) -> None:
    bad = _capsule(store, "a-bad", "hiddenword")
    (bad / "model-calls.jsonl").chmod(0)
    try:
        ci.reindex(conn, store)

        assert _found(conn, "agent") == ["a-bad"]
        assert ci.partly_indexed_runs(conn).run_ids == ["a-bad"]
    finally:
        (bad / "model-calls.jsonl").chmod(0o600)


def test_a_manifest_that_does_not_parse_is_named_without_quoting_it(
    store: Path, conn: sqlite3.Connection
) -> None:
    bad = store / "a-bad"
    bad.mkdir()
    (bad / "capsule.yaml").write_text("{quotedword: [")

    stats = ci.reindex(conn, store)

    assert [e.split(":")[0] for e in stats.errors] == ["a-bad"]
    assert "quotedword" not in stats.errors[0]
    assert ci.partly_indexed_runs(conn).run_ids == ["a-bad"]


@pytest.mark.parametrize("copy", ["0-copy", "z-copy"], ids=["read-before", "read-after"])
def test_a_copy_claiming_a_run_id_does_not_replace_its_text(
    store: Path, conn: sqlite3.Connection, copy: str
) -> None:
    _capsule(store, "run-a", "ownword")
    other = _capsule(store, copy, "impostorword", run_id="run-a")

    stats = ci.reindex(conn, store)

    assert stats.errors == [f"{copy}: not indexed: run_id run-a is held by capsule run-a"]
    assert _found(conn, "ownword") == ["run-a"]
    assert _found(conn, "impostorword") == []
    assert ci.partly_indexed_runs(conn).run_ids == [copy]

    for path in other.iterdir():
        path.unlink()
    other.rmdir()
    ci.reindex(conn, store)
    assert ci.partly_indexed_runs(conn).total == 0


def test_the_filters_work_on_a_store_only_the_cli_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "nf"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))
    _capsule(home / "capsules", "run-a", "ownword")
    runner = CliRunner()
    assert runner.invoke(app, ["search", "--reindex"]).exit_code == 0

    for args, hits in (
        (["--since", "2026-11-01"], 1),
        (["--until", "2026-11-01"], 0),
        (["--status", "success"], 1),
        (["--status", "failure"], 0),
    ):
        result = runner.invoke(app, ["search", "ownword", "--json", *args])
        assert result.exit_code == 0, result.output
        assert len(json.loads(result.stdout)["items"]) == hits, args


def test_a_run_that_ingest_cannot_index_marks_the_results_incomplete(
    store: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(store, "run-a", "ownword")

    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("indexer failed")

    monkeypatch.setattr(ci, "index_capsule", boom)
    ci.maybe_index_capsule(conn, cap, "run-a")
    assert ci.partly_indexed_runs(conn).run_ids == ["run-a"]

    monkeypatch.undo()
    ci.maybe_index_capsule(conn, cap, "run-a")  # tried again, not taken as current
    assert _found(conn, "ownword") == ["run-a"]
    assert ci.partly_indexed_runs(conn).total == 0


def test_the_runs_scan_marks_a_capsule_it_cannot_read(
    store: Path, conn: sqlite3.Connection
) -> None:
    bad = store / "a-bad"
    bad.mkdir()
    (bad / "capsule.yaml").write_text("- not a mapping\n")
    _capsule(store, "b-good", "secondword")
    ensure_runs_cache(conn)  # as every caller of the runs scan does

    build_runs_index(store, conn)
    build_runs_index(store, conn)  # a poll meets it again

    assert _found(conn, "secondword") == ["b-good"]
    assert ci.partly_indexed_runs(conn).run_ids == ["a-bad"]


def test_the_watcher_marks_a_capsule_it_cannot_read(store: Path, tmp_path: Path) -> None:
    bad = store / "a-bad"
    bad.mkdir()
    (bad / "capsule.yaml").write_text("{unbalanced: [")
    database = tmp_path / "registry.db"
    watcher = CapsuleWatcher(store, db_path=database, backend="polling")
    try:
        assert watcher.ingest_one("a-bad") == (False, False)
    finally:
        watcher.close()

    conn = sqlite3.connect(database)
    try:
        assert ci.partly_indexed_runs(conn).run_ids == ["a-bad"]
    finally:
        conn.close()


@needs_permissions
def test_a_run_list_without_an_index_lists_an_unreadable_capsule(store: Path) -> None:
    bad = _capsule(store, "a-bad", "word")
    _capsule(store, "b-good", "word")
    (bad / "capsule.yaml").chmod(0)
    try:
        rows = capsule_loader.list_run_summaries(store)
        by_id = capsule_loader.run_summaries_for(store, ["a-bad"])
    finally:
        (bad / "capsule.yaml").chmod(0o600)

    assert {r["run_id"]: r["status"] for r in rows} == {
        "a-bad": capsule_loader.UNREADABLE_STATUS,
        "b-good": "success",
    }
    assert [r["status"] for r in by_id] == [capsule_loader.UNREADABLE_STATUS]


@pytest.mark.skipif(os.name != "posix", reason="needs a file name that is not UTF-8")
def test_a_directory_name_that_is_not_utf8_does_not_fail_a_query(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    _capsule(store, "run-a", "nothing")
    bad = os.fsencode(store) + b"/bad-\xff"
    try:
        os.mkdir(bad)
    except OSError:
        pytest.skip("this file system takes UTF-8 names only")
    with open(bad + b"/capsule.yaml", "w", encoding="utf-8") as manifest:
        manifest.write("status: success\ncreated_at: '2026-12-01T10:00:00Z'\n")

    for _ in range(2):  # the second reads through the row cache
        result = CliRunner().invoke(
            app, ["query", "--select", "count()", "--json", "--capsule-dir", str(store)]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["rows"] == [{"count()": 2}]
