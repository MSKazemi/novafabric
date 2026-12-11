"""`nova search --reindex` refuses a capsule directory it cannot list.

The sweep garbage-collects every indexed run whose capsule it does not find. The
capsule-directory scan answers ``[]`` for a directory that does not exist or
cannot be read, so a typo in ``--capsule-dir`` (or a stale
``NOVAFABRIC_CAPSULE_DIR``) read as "every capsule was deleted": the whole
content index was emptied, and the command reported "removed N stale run(s)"
with exit 0.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.query.content_index import fts5_available

runner = CliRunner()

requires_fts5 = pytest.mark.skipif(not fts5_available(), reason="sqlite build lacks FTS5")


def _make_capsule(base: Path, run_id: str) -> None:
    cap = base / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        yaml.dump({"run_id": run_id, "status": "success", "created_at": "2026-07-24T10:00:00Z"})
    )
    (cap / "model-calls.jsonl").write_text(
        json.dumps({"gen_ai.request.messages": [{"role": "user", "content": "invoice INV-2291"}]})
        + "\n"
    )


def _search(*args: str):
    return runner.invoke(app, ["search", *args])


@pytest.fixture()
def indexed(tmp_path: Path) -> dict[str, str]:
    base = tmp_path / "capsules"
    base.mkdir()
    _make_capsule(base, "run-aaa")
    db = str(tmp_path / "registry.db")
    result = _search("--reindex", "--capsule-dir", str(base), "--db-path", db)
    assert result.exit_code == 0, result.output
    assert "Reindexed 1 capsule(s)" in result.output
    return {"capsules": str(base), "db": db, "tmp": str(tmp_path)}


def _still_found(db: str) -> None:
    result = _search("invoice", "--db-path", db)
    assert result.exit_code == 0, result.output
    assert "run-aaa" in result.output, "the index must be left as it was"


@requires_fts5
def test_a_missing_capsule_dir_is_refused_and_the_index_kept(indexed: dict[str, str]) -> None:
    missing = str(Path(indexed["tmp"]) / "capsuels")  # a typo
    result = _search("--reindex", "--capsule-dir", missing, "--db-path", indexed["db"])
    assert result.exit_code == 2, result.output
    assert "does not exist" in result.output
    assert "nothing was reindexed or removed" in result.output
    assert "stale run" not in result.output
    _still_found(indexed["db"])


@requires_fts5
def test_a_file_as_capsule_dir_is_refused(indexed: dict[str, str]) -> None:
    not_a_dir = Path(indexed["tmp"]) / "notes.txt"
    not_a_dir.write_text("x")
    result = _search("--reindex", "--capsule-dir", str(not_a_dir), "--db-path", indexed["db"])
    assert result.exit_code == 2, result.output
    assert "is not a directory" in result.output
    _still_found(indexed["db"])


@requires_fts5
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_an_unlistable_capsule_dir_is_refused(indexed: dict[str, str]) -> None:
    base = Path(indexed["capsules"])
    base.chmod(0o000)
    try:
        result = _search("--reindex", "--capsule-dir", str(base), "--db-path", indexed["db"])
    finally:
        base.chmod(0o755)
    assert result.exit_code == 2, result.output
    # The command's own guard, not Typer's "is not readable" usage error.
    assert "Usage:" not in result.output
    assert "cannot be listed" in result.output
    assert "nothing was reindexed or removed" in result.output
    _still_found(indexed["db"])


@requires_fts5
def test_a_deleted_capsule_is_still_collected(indexed: dict[str, str]) -> None:
    """The guard is about the directory, not its contents: real GC still happens."""
    capsule = Path(indexed["capsules"]) / "run-aaa"
    for child in capsule.iterdir():
        child.unlink()
    capsule.rmdir()
    result = _search("--reindex", "--capsule-dir", indexed["capsules"], "--db-path", indexed["db"])
    assert result.exit_code == 0, result.output
    assert "removed 1 stale run(s)" in result.output
