"""`nova ingest-capsule` when the capsule directory does not exist.

Before the fix the command warned and exited 0 before it looked at RUN_ID, so a
single-run ingest of an absolute capsule path indexed nothing, and a bare id or a
missing RUN_ID reported success. Only ``--all`` (nothing to index) and ``--watch``
(wait for the directory) may treat a missing directory as non-fatal.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import yaml
from typer.testing import CliRunner

from novafabric.cli.ingest_capsule import app as ingest_app


def _make_capsule(base: Path, run_id: str) -> Path:
    d = base / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "capsule.yaml").write_text(
        yaml.dump(
            {
                "run_id": run_id,
                "status": "success",
                "created_at": "2026-01-01T10:00:00Z",
                "finished_at": "2026-01-01T10:00:01Z",
                "duration_ms": 1000,
                "exit_code": 0,
                "model_call_count": 0,
                "tool_call_count": 0,
                "mutating_tool_count": 0,
                "command": ["python", "agent.py"],
                "novafabric_version": "0.110.0",
            }
        )
    )
    return d


def _cached_run_ids(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {row[0] for row in conn.execute("SELECT run_id FROM runs_cache")}
    finally:
        conn.close()


def test_absolute_path_is_ingested_when_capsule_dir_is_missing(tmp_path: Path) -> None:
    capsule = _make_capsule(tmp_path / "elsewhere", "run_abs_001")
    missing = tmp_path / "no-such-capsule-dir"
    db = tmp_path / "registry.db"

    result = CliRunner().invoke(
        ingest_app,
        [str(capsule), "--capsule-dir", str(missing), "--db-path", str(db)],
    )

    assert result.exit_code == 0, result.output
    assert "warning" in result.output.lower()
    assert "indexed" in result.output
    assert _cached_run_ids(db) == {"run_abs_001"}


def test_bare_run_id_exits_1_when_capsule_dir_is_missing(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-capsule-dir"
    db = tmp_path / "registry.db"

    result = CliRunner().invoke(
        ingest_app,
        ["ghost-run", "--capsule-dir", str(missing), "--db-path", str(db)],
    )

    assert result.exit_code == 1, result.output
    assert "not found" in result.output
    assert isinstance(result.exception, SystemExit)


def test_no_run_id_exits_1_when_capsule_dir_is_missing(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-capsule-dir"

    result = CliRunner().invoke(
        ingest_app,
        ["--capsule-dir", str(missing), "--db-path", str(tmp_path / "r.db")],
    )

    assert result.exit_code == 1, result.output
    assert "provide a RUN_ID" in result.output
    assert isinstance(result.exception, SystemExit)


def test_all_on_missing_capsule_dir_still_exits_0_without_a_db(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-capsule-dir"
    db = tmp_path / "registry.db"

    result = CliRunner().invoke(
        ingest_app,
        ["--all", "--capsule-dir", str(missing), "--db-path", str(db)],
    )

    assert result.exit_code == 0, result.output
    assert "warning" in result.output.lower()
    assert not db.exists()
