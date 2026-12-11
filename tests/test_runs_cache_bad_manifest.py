"""One unreadable capsule.yaml must not stop the runs index (build_runs_index).

The serve watcher polls with ``build_runs_index``; an exception from one capsule
aborted the whole pass, and since that capsule was never inserted the next poll
met it again, so every capsule after it stayed unlisted.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest
import yaml

from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    return conn


def _good(base: Path, run_id: str) -> None:
    d = base / run_id
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "ok", "created_at": "2026-12-11T10:00:00Z"})
    )


def _bad(base: Path, name: str, raw: bytes) -> None:
    d = base / name
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_bytes(raw)


def _ids(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT run_id FROM runs_cache").fetchall()}


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"run_id: \xff\xfe broken\n", id="not-utf8"),
        pytest.param(b"- just\n- a list\n", id="top-level-list"),
        pytest.param(b"plain scalar\n", id="top-level-scalar"),
        pytest.param(b"run_id: x\nstatus: {nested: mapping}\n", id="unbindable-status"),
        pytest.param(b"run_id: x\nexit_code: 99999999999999999999999\n", id="int-overflow"),
        pytest.param(b"run_id: [unclosed\n", id="yaml-error"),
    ],
)
def test_bad_capsule_is_skipped_and_the_rest_indexed(
    tmp_path: Path, raw: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    _good(tmp_path, "01AAA")
    _bad(tmp_path, "01BBB", raw)
    _good(tmp_path, "01CCC")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        inserted = build_runs_index(tmp_path, conn, incremental=False)

    assert inserted == 2
    assert _ids(conn) == {"01AAA", "01CCC"}
    assert "x" not in _ids(conn)


def test_unreadable_capsule_is_named_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _bad(tmp_path, "01BBB", b"run_id: \xff\n")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn) == 0

    messages = [r.getMessage() for r in caplog.records]
    assert any("01BBB" in m and "skipped" in m for m in messages), messages


def test_incremental_poll_reaches_capsules_after_a_bad_one(tmp_path: Path) -> None:
    """Two polls: the bad capsule stays out, a capsule added later still lands."""
    _bad(tmp_path, "01AAA", b"- not a mapping\n")
    conn = _conn()
    assert build_runs_index(tmp_path, conn, incremental=True) == 0

    _good(tmp_path, "01ZZZ")
    assert build_runs_index(tmp_path, conn, incremental=True) == 1
    assert _ids(conn) == {"01ZZZ"}


def test_missing_manifest_is_still_skipped_silently(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Edge: a dir without capsule.yaml is not a capsule; no warning for it."""
    (tmp_path / "not-a-capsule").mkdir()
    _good(tmp_path, "01AAA")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn) == 1

    assert not [r for r in caplog.records if "not-a-capsule" in r.getMessage()]
