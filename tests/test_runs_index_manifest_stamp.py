"""The start of ``nova serve`` reads only the manifests that changed since the last one.

What is counted is reads of ``capsule.yaml`` by the runs index. A missing or doubtful
stamp must always end in a read, and nothing but the start may trust one.
"""
from __future__ import annotations

import multiprocessing
import os
import shutil
import sqlite3
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.registry import _index_stamp, runs_cache, store
from novafabric.registry.runs_cache import index_runs, query_runs
from novafabric.serve import capsule_loader
from novafabric.serve.app import create_app
from novafabric.serve.capsule_watcher import CapsuleWatcher

RUNS = 8


def _write(capsules: Path, name: str, **fields: Any) -> Path:
    capsule = capsules / name
    capsule.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_id": name,
        "status": "success",
        "created_at": "2026-07-01T08:00:00Z",
        "exit_code": 0,
        "command": ["python", "agent.py"],
        **fields,
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


@pytest.fixture()
def capsules(tmp_path: Path) -> Path:
    for i in range(RUNS):
        _write(tmp_path / "capsules", f"run-{i}")
    return tmp_path / "capsules"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def settled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every manifest counts as long unchanged, so the tests need not wait."""
    monkeypatch.setattr(_index_stamp, "SETTLE_NS", -3_600_000_000_000)


@pytest.fixture()
def reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The capsules whose manifest the runs index read."""
    seen: list[str] = []
    load = capsule_loader.load_manifest_for_index

    def _load(capsule: Path) -> Any:
        seen.append(capsule.name)
        return load(capsule)

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", _load)
    yield seen


def _start(capsules: Path, db: Path) -> int:
    """What ``nova serve`` does with the index before it answers."""
    watcher = CapsuleWatcher(capsules, db_path=db, backend="polling")
    try:
        return watcher.ingest_all(trust_stamps=True)
    finally:
        watcher.close()


def _rows(db: Path, columns: str = "*") -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(f"SELECT {columns} FROM runs_cache ORDER BY run_id").fetchall()
    finally:
        conn.close()


def _run_sql(db: Path, sql: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(sql)
    conn.commit()
    conn.close()


# ── what is read at a start ──────────────────────────────────────────────────


def test_an_unchanged_store_is_not_read_again(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    assert _start(capsules, db) == RUNS
    assert len(reads) == RUNS
    rows = _rows(db)
    reads.clear()
    assert _start(capsules, db) == RUNS  # the number it reports is the same
    assert reads == []
    assert _rows(db) == rows


def test_only_the_changed_manifest_is_read(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    _start(capsules, db)
    reads.clear()
    _write(capsules, "run-3", status="failure", exit_code=1)
    _start(capsules, db)
    assert reads == ["run-3"]
    assert [r[0] for r in _rows(db, "run_id, status") if r[1] == "failure"] == ["run-3"]
    reads.clear()
    _start(capsules, db)
    assert reads == []


@pytest.mark.parametrize("how", ["replaced", "edited in place"])
def test_a_same_size_change_with_the_old_time_is_read(
    capsules: Path, db: Path, reads: list[str], settled: None, how: str
) -> None:
    _start(capsules, db)
    reads.clear()
    manifest = capsules / "run-3" / "capsule.yaml"
    before = manifest.stat()
    text = manifest.read_text().replace("exit_code: 0", "exit_code: 7")
    if how == "replaced":
        (capsules / "new.yaml").write_text(text)
        os.utime(capsules / "new.yaml", ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(capsules / "new.yaml", manifest)
    else:
        time.sleep(0.05)  # past one tick of the kernel's file clock
        manifest.write_text(text)
        os.utime(manifest, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = manifest.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    _start(capsules, db)
    assert reads == ["run-3"]
    assert dict(_rows(db, "run_id, exit_code"))["run-3"] == 7


def test_a_new_run_is_read_and_a_vanished_one_keeps_its_row(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    _start(capsules, db)
    reads.clear()
    shutil.rmtree(capsules / "run-5")
    _write(capsules, "run-9")
    assert _start(capsules, db) == RUNS
    assert reads == ["run-9"]
    # As before: the index adds, and only a prune drops rows of capsules that are gone.
    assert {r[0] for r in _rows(db)} == {f"run-{i}" for i in (*range(RUNS), 9)}


@pytest.mark.parametrize("field", ["size", "mtime", "ctime", "inode", "version"])
def test_each_part_of_the_stamp_counts(
    capsules: Path, db: Path, reads: list[str], settled: None, field: str
) -> None:
    _start(capsules, db)
    reads.clear()
    stamp = dict(_rows(db, "run_id, manifest_stamp"))["run-2"].split(" ")
    st = (capsules / "run-2" / "capsule.yaml").stat()
    assert stamp[1:] == [str(v) for v in (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)]
    stamp[["version", "size", "mtime", "ctime", "inode"].index(field)] += "0"
    _run_sql(
        db, f"UPDATE runs_cache SET manifest_stamp = '{' '.join(stamp)}' WHERE run_id = 'run-2'"
    )
    _start(capsules, db)
    assert reads == ["run-2"]


# ── doubt means a read ───────────────────────────────────────────────────────


def test_a_manifest_changed_just_now_gets_no_stamp(
    capsules: Path, db: Path, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_index_stamp, "SETTLE_NS", 3_600_000_000_000)
    _start(capsules, db)
    assert {r[0] for r in _rows(db, "manifest_stamp")} == {None}
    reads.clear()
    _start(capsules, db)
    assert len(reads) == RUNS


def test_the_margin_covers_the_coarsest_file_clock() -> None:
    assert _index_stamp.SETTLE_NS > 2 * 2_000_000_000


def test_a_manifest_with_a_time_in_the_future_gets_no_stamp(
    capsules: Path, db: Path, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_index_stamp, "SETTLE_NS", 0)
    later = time.time_ns() + 3_600_000_000_000
    os.utime(capsules / "run-1" / "capsule.yaml", ns=(later, later))
    _start(capsules, db)
    assert [r[0] for r in _rows(db, "run_id, manifest_stamp") if r[1] is None] == ["run-1"]


def test_a_manifest_that_changes_while_it_is_read_gets_no_stamp(
    capsules: Path, db: Path, settled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    load = capsule_loader.load_manifest_for_index

    def _load(capsule: Path) -> Any:
        manifest = load(capsule)
        if capsule.name == "run-6":
            _write(capsules, "run-6", status="failure")
        return manifest

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", _load)
    _start(capsules, db)
    assert [r[0] for r in _rows(db, "run_id, manifest_stamp") if r[1] is None] == ["run-6"]


def test_a_manifest_over_the_limit_is_read_at_every_start(
    capsules: Path, db: Path, reads: list[str], settled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(capsules, "run-4", command=["x" * 3000])
    monkeypatch.setenv("NOVA_INDEX_MAX_MANIFEST_KB", "1")
    _start(capsules, db)
    assert dict(_rows(db, "run_id, status"))["run-4"] == "unreadable"
    reads.clear()
    monkeypatch.delenv("NOVA_INDEX_MAX_MANIFEST_KB")
    _start(capsules, db)
    assert reads == ["run-4"]
    assert dict(_rows(db, "run_id, status"))["run-4"] == "success"
    reads.clear()
    monkeypatch.setenv("NOVA_INDEX_MAX_MANIFEST_KB", "1")  # lowered under a stamped file
    _start(capsules, db)
    assert reads == ["run-4"]
    assert dict(_rows(db, "run_id, status"))["run-4"] == "unreadable"


def test_a_link_or_a_folder_has_no_stamp(capsules: Path, tmp_path: Path) -> None:
    manifest = capsules / "run-0" / "capsule.yaml"
    assert _index_stamp.current_stamp(str(manifest)) is not None
    (tmp_path / "link").symlink_to(manifest)
    for path in (tmp_path / "link", capsules, tmp_path / "missing"):
        assert _index_stamp.current_stamp(str(path)) is None


def test_a_moved_store_is_read_again(
    capsules: Path, db: Path, reads: list[str], settled: None, tmp_path: Path
) -> None:
    _start(capsules, db)
    reads.clear()
    capsules.rename(tmp_path / "moved")
    _start(tmp_path / "moved", db)
    assert len(reads) == RUNS
    assert dict(_rows(db, "run_id, capsule_path"))["run-0"] == str(tmp_path / "moved" / "run-0")


# ── only the start trusts it ─────────────────────────────────────────────────


def test_a_rebuild_reads_every_manifest_and_repairs_the_rows(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    _start(capsules, db)
    rows = _rows(db)
    _run_sql(db, "UPDATE runs_cache SET status = 'wrong'")
    reads.clear()
    watcher = CapsuleWatcher(capsules, db_path=db, backend="polling")
    assert watcher.ingest_all() == RUNS  # nova ingest-capsule --all
    watcher.close()
    assert len(reads) == RUNS
    assert _rows(db, "run_id, status") == [(r[0], r[1]) for r in rows]


def test_a_row_written_without_a_stamp_is_read_at_the_next_start(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    """The single ingest, an import and an earlier release do not name the column."""
    _start(capsules, db)
    conn = store.get_connection(db)
    runs_cache.upsert_run(conn, {"run_id": "run-1", "status": "other"})
    conn.commit()
    conn.close()
    reads.clear()
    _start(capsules, db)
    assert reads == ["run-1"]
    assert dict(_rows(db, "run_id, status"))["run-1"] == "success"


def test_the_stamp_is_in_no_answer(capsules: Path, db: Path, settled: None) -> None:
    _start(capsules, db)
    conn = store.get_connection(db)
    page, _ = query_runs(conn)
    one = runs_cache.get_run_summary(conn, "run-0")
    conn.close()
    assert len(page) == RUNS
    assert one is not None
    assert not [r for r in (*page, one) if "manifest_stamp" in r]


def test_nova_serve_starts_without_reading_an_unchanged_store(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    for expected in (RUNS, 0):
        reads.clear()
        app = create_app(token="testtoken", capsule_dir=capsules, db_path=db, static_dir=None)
        with TestClient(app):
            assert len(reads) == expected


def test_only_the_start_of_nova_serve_trusts_a_stamp() -> None:
    """Seals, verification, holds, retention and deletes have no way to it."""
    root = Path(runs_cache.__file__).parents[1]
    sources = {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.py")}
    assert [p for p, text in sources.items() if "trust_stamps=True" in text] == ["serve/app.py"]
    assert {p for p, text in sources.items() if "import _index_stamp" in text} == set()
    assert {p for p, text in sources.items() if "_index_stamp import" in text} == {
        "registry/runs_cache.py"
    }


# ── two capsules, one run id ─────────────────────────────────────────────────


@pytest.mark.parametrize("rival", ["a-copy", "z-copy"])
def test_a_rival_capsule_is_reported_at_every_start(
    capsules: Path, db: Path, reads: list[str], settled: None, rival: str
) -> None:
    _start(capsules, db)
    _write(capsules, rival, run_id="run-3", status="failure")
    for _ in range(2):
        reads.clear()
        conn = store.get_connection(db)
        result = index_runs(capsules, conn, incremental=False, trust_stamps=True)
        conn.close()
        assert (result.inserted, result.conflicts) == (RUNS, 1)
        assert reads == [rival]
        assert dict(_rows(db, "run_id, status"))["run-3"] == "success"


@pytest.mark.parametrize("holder", ["a-copy", "z-copy"])
def test_the_runs_own_capsule_takes_the_row_from_a_stamped_holder(
    capsules: Path, db: Path, settled: None, holder: str, tmp_path: Path
) -> None:
    """Same rows, same counts as a pass over the same index that reads every manifest."""
    _write(capsules, holder, run_id="run-x", status="failure")
    _start(capsules, db)
    _write(capsules, "run-x")
    for _ in range(3):
        shutil.copy(db, tmp_path / "read-all.db")
        outcome = []
        for path, trust in ((db, True), (tmp_path / "read-all.db", False)):
            conn = store.get_connection(path)
            result = index_runs(capsules, conn, incremental=False, trust_stamps=trust)
            conn.close()
            outcome.append((result, _rows(path)))
        assert outcome[0] == outcome[1]
        assert dict(_rows(db, "run_id, status"))["run-x"] == "success"


# ── the column ───────────────────────────────────────────────────────────────


def test_the_column_is_added_in_place_and_the_rows_stay(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    conn = store.get_connection(db)
    store.init_schema(conn)
    runs_cache.ensure_runs_cache(conn)
    runs_cache.upsert_run(conn, {"run_id": "gone", "status": "success"})
    conn.commit()
    names = [r[1] for r in conn.execute("PRAGMA table_info(runs_cache)")]
    conn.close()
    assert "manifest_stamp" not in names
    _start(capsules, db)
    assert len(reads) == RUNS
    added = sqlite3.connect(db).execute("PRAGMA table_info(runs_cache)").fetchall()
    assert [r[1] for r in added] == [*names, "manifest_stamp"]
    assert added[-1][3:5] == (0, None)  # may be NULL, no default
    assert dict(_rows(db, "run_id, manifest_stamp"))["gone"] is None


def _start_at(barrier: Any, capsules: Path, db: Path, results: Any) -> None:
    try:
        barrier.wait(30)
        results.put(_start(capsules, db))
    except BaseException as exc:  # noqa: BLE001 -- reported to the parent
        results.put(repr(exc))


def test_two_processes_that_add_the_column_together_both_start(
    capsules: Path, db: Path
) -> None:
    conn = store.get_connection(db)
    store.init_schema(conn)
    runs_cache.ensure_runs_cache(conn)
    conn.close()
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    workers = [
        ctx.Process(target=_start_at, args=(barrier, capsules, db, results)) for _ in range(2)
    ]
    for w in workers:
        w.start()
    answers = [results.get(timeout=90) for _ in workers]
    for w in workers:
        w.join(30)
    assert answers == [RUNS, RUNS]
    assert [r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(runs_cache)")].count(
        "manifest_stamp"
    ) == 1


def test_losing_the_race_for_the_column_is_no_error(
    capsules: Path, db: Path, settled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other process adds it between this one's look and its own attempt."""
    conn = store.get_connection(db)
    store.init_schema(conn)
    runs_cache.ensure_runs_cache(conn)
    look = runs_cache._has_stamp_column
    answers = []

    def _look(c: sqlite3.Connection) -> bool:
        if c is not conn:  # an index refresh that an earlier test left running, on its own file
            return look(c)
        answers.append(look(c))
        if len(answers) == 1:
            _run_sql(db, "ALTER TABLE runs_cache ADD COLUMN manifest_stamp TEXT")
        return answers[-1]

    monkeypatch.setattr(runs_cache, "_has_stamp_column", _look)
    result = index_runs(capsules, conn, incremental=False, trust_stamps=True)
    conn.close()
    assert answers == [False, True]
    assert result.inserted == RUNS
    assert None not in {r[0] for r in _rows(db, "manifest_stamp")}


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file permissions")
def test_a_registry_that_cannot_be_written_still_starts(
    capsules: Path, db: Path, reads: list[str]
) -> None:
    conn = sqlite3.connect(db)
    runs_cache.ensure_runs_cache(conn)
    index_runs(capsules, conn, incremental=True)  # rows, but no column
    conn.close()
    db.chmod(stat.S_IRUSR)
    reads.clear()
    conn = sqlite3.connect(db)
    try:
        result = index_runs(capsules, conn, incremental=False, trust_stamps=True)
    finally:
        conn.close()
        db.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert result.inserted == RUNS
    assert len(reads) == RUNS


def test_a_busy_registry_costs_the_stamps_only(
    capsules: Path, db: Path, reads: list[str], settled: None
) -> None:
    _start(capsules, db)
    _run_sql(db, "UPDATE runs_cache SET manifest_stamp = NULL")
    other = sqlite3.connect(db)
    other.execute("BEGIN IMMEDIATE")
    conn = sqlite3.connect(db, timeout=0)
    try:
        result = index_runs(capsules, conn, incremental=False, trust_stamps=True)
    finally:
        conn.close()
        other.rollback()
        other.close()
    assert result.inserted == RUNS
    assert {r[0] for r in _rows(db, "manifest_stamp")} == {None}
