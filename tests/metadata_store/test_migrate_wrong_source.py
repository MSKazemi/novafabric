"""``nova db migrate-to-postgres`` must not report PASS for a source it cannot migrate."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.metadata_store.cli import metadata_db_app


@pytest.mark.parametrize("content", ["empty", "other_database", "not_sqlite"])
def test_a_source_without_metadata_tables_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    psycopg = pytest.importorskip("psycopg")

    # A target that accepts everything: only the source check can refuse.
    monkeypatch.setattr(psycopg, "connect", MagicMock())
    source = tmp_path / "source.db"
    if content == "not_sqlite":
        source.write_text("not a database, just text long enough to be read as a header\n" * 4)
    else:
        conn = sqlite3.connect(source)
        if content == "other_database":
            conn.execute("CREATE TABLE assets (id TEXT)")
        conn.commit()
        conn.close()

    result = CliRunner().invoke(
        metadata_db_app,
        ["migrate-to-postgres", "--source", str(source), "--target", "postgresql://h/db"],
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "PASS" not in result.output
