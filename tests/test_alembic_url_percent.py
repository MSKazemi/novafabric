"""A percent-encoded database URL reaches the registry-track migrations intact.

Alembic keeps its options in a ConfigParser, where a lone ``%`` is interpolation
syntax, so ``alembic/env.py`` has to escape the URL it stores there. SQLAlchemy
percent-decodes the URL afterwards, which a SQLite file name shows without a
database server.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from novafabric.migrations import registry_track


def test_upgrade_accepts_a_percent_encoded_url(tmp_path: Path) -> None:
    head = registry_track.script_head("sqlite")
    assert head is not None, "checkout must resolve the sqlite head"

    registry_track.upgrade_registry_to_head(
        "sqlite", f"sqlite:///{tmp_path}/a%20b%40c.db"
    )

    conn = sqlite3.connect(tmp_path / "a b@c.db")
    try:
        stamp = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        conn.close()
    assert stamp == head
