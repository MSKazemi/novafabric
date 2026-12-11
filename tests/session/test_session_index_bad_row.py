"""A session-index row of the wrong type reads as ``corrupt``, never a crash.

``list_sessions_fast`` promises that a corrupt index never fails a listing.
SQLite keeps a non-numeric value in an INTEGER column as written, and a TEXT
column can hold an integer, so an index edited or written by another tool can
open, pass the version check and still hold rows the reader cannot convert.
Before the fix ``int('abc')`` (a stat column) raised ``ValueError`` and
``json.loads(5)`` (a non-text ``manifest_json``) raised ``TypeError``, both
straight out of ``nova session list``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.session import (
    SESSION_INDEX_FILENAME,
    list_sessions_fast,
    new_session,
    rebuild_index,
    save_session,
)


def _one_indexed_session(root: Path) -> str:
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    assert rebuild_index(root=root).indexed == 1
    return manifest.session_id


def _tamper(root: Path, sql: str) -> None:
    with sqlite3.connect(root / SESSION_INDEX_FILENAME) as conn:
        conn.execute(sql)


def test_untouched_index_is_still_served_fresh(tmp_path: Path) -> None:
    sid = _one_indexed_session(tmp_path)
    listing = list_sessions_fast(root=tmp_path)
    assert (listing.source, listing.index_status) == ("index", "fresh")
    assert [m.session_id for m in listing.manifests] == [sid]


def test_text_in_a_stat_column_falls_back_as_corrupt(tmp_path: Path) -> None:
    sid = _one_indexed_session(tmp_path)
    _tamper(tmp_path, "UPDATE sessions SET manifest_mtime = 'not-a-number'")

    listing = list_sessions_fast(root=tmp_path)

    assert listing.source == "scan"
    assert listing.index_status == "corrupt"
    assert "undecodable index row" in (listing.detail or "")
    assert [m.session_id for m in listing.manifests] == [sid]


def test_non_text_manifest_json_falls_back_as_corrupt(tmp_path: Path) -> None:
    # Stat columns untouched, so the row passes the freshness check and the
    # reader reaches json.loads on an integer.
    sid = _one_indexed_session(tmp_path)
    _tamper(tmp_path, "UPDATE sessions SET manifest_json = 5")

    listing = list_sessions_fast(root=tmp_path)

    assert listing.source == "scan"
    assert listing.index_status == "corrupt"
    assert [m.session_id for m in listing.manifests] == [sid]


def test_cli_list_survives_a_bad_row(tmp_path: Path) -> None:
    sid = _one_indexed_session(tmp_path)
    _tamper(tmp_path, "UPDATE sessions SET manifest_size = 'x'")

    result = CliRunner().invoke(app, ["session", "list", "--session-dir", str(tmp_path), "--json"])

    assert result.exit_code == 0, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert sid in result.stdout
