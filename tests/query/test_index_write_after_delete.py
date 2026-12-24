"""An indexer that runs during a delete or purge must not write the run back."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from novafabric.query import cache as query_cache
from novafabric.query import content_index
from novafabric.registry import runs_cache
from novafabric.serve import capsule_loader
from novafabric.server import capsule_index


def _capsule(root: Path, run_id: str) -> Path:
    cdir = root / run_id
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(
        f"run_id: {run_id}\ncreated_at: '2026-08-06T10:00:00+00:00'\n"
        "status: success\ncommand: [agent, secretword]\n"
    )
    return cdir


def _delete(registry: Path, cdir: Path) -> None:
    """What a delete does: the directory goes first, then the derived rows."""
    shutil.rmtree(cdir)
    conn = capsule_index.open_index(registry)
    capsule_index.remove_run(conn, cdir.name)
    conn.commit()
    conn.close()


@pytest.mark.skipif(not content_index.fts5_available(), reason="needs SQLite FTS5")
def test_content_index_does_not_write_back_a_run_deleted_during_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cdir = _capsule(tmp_path / "capsules", "r1")
    registry = tmp_path / "registry.db"
    extract = content_index.extract_docs

    def extract_then_delete(directory: Path, run_id: str) -> Any:
        out = extract(directory, run_id)
        _delete(registry, cdir)
        return out

    conn = capsule_index.open_index(registry)
    content_index.index_capsule(conn, _capsule(tmp_path / "capsules", "kept"), "kept")
    monkeypatch.setattr(content_index, "extract_docs", extract_then_delete)
    result = content_index.index_capsule(conn, cdir, "r1")

    assert result.doc_count == 0
    assert [h.run_id for h in content_index.search_content(conn, "secretword")] == ["kept"]
    states = conn.execute("SELECT run_id FROM capsule_index_state").fetchall()
    assert [r[0] for r in states] == ["kept"]
    conn.close()


def test_runs_index_does_not_write_back_a_run_deleted_during_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "capsules"
    cdir = _capsule(root, "r1")
    _capsule(root, "kept")
    registry = tmp_path / "registry.db"
    load = capsule_loader.load_manifest_for_index

    def load_then_delete(directory: Path) -> Any:
        manifest = load(directory)
        if directory.name == "r1":
            _delete(registry, cdir)
        return manifest

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", load_then_delete)
    conn = capsule_index.open_index(registry)

    assert runs_cache.index_runs(root, conn).inserted == 1
    assert [r[0] for r in conn.execute("SELECT run_id FROM runs_cache")] == ["kept"]
    conn.close()


def test_query_cache_does_not_keep_a_capsule_purged_during_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "capsules"
    cdir = _capsule(root, "r1")
    _capsule(root, "kept")
    cache = tmp_path / "query-index.db"
    scan = query_cache.scan_capsule

    def scan_then_purge(directory: Path) -> Any:
        out = scan(directory)
        if directory.name == "r1":
            shutil.rmtree(cdir)
            conn = sqlite3.connect(cache)
            query_cache.forget_capsule(conn, cdir)
            conn.commit()
            conn.close()
        return out

    monkeypatch.setattr(query_cache, "scan_capsule", scan_then_purge)
    query_cache.scan_capsule_dir_cached(root, cache_path=cache)

    conn = sqlite3.connect(cache)
    keys = [r[0] for r in conn.execute("SELECT capsule_key FROM capsules")]
    conn.close()
    assert keys == [f"{root.resolve()}/kept"]
