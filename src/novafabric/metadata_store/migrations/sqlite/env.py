"""Alembic env.py for the SQLite (dev-only) migration track.

Reads NOVAFABRIC_METADATA_DB_PATH from the environment; defaults to
$NOVAFABRIC_HOME/metadata.db (default ~/.novafabric) when unset. NOVAFABRIC_DB_PATH
names the registry DB and is not read here (L20).
"""
from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, event

from novafabric import _paths as _nf_paths
from novafabric.metadata_store.version_table import (
    METADATA_VERSION_TABLE,
    log_if_moved,
    move_legacy_metadata_stamp,
    script_revisions,
)

config = context.config  # noqa: F841 — Alembic expects this name to be accessible


def get_url() -> str:
    db_path = str(_nf_paths.metadata_db_path())
    # A fresh custom NOVAFABRIC_HOME does not exist yet and sqlite will not
    # create the parent directory, so create it before connecting.
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    return f"sqlite:///{db_path}"


def run_migrations_online() -> None:
    engine = create_engine(get_url())
    # A migration can rewrite a table: zero what it frees.
    event.listen(
        engine, "connect", lambda raw, _record: raw.execute("PRAGMA secure_delete=ON")
    )
    with engine.connect() as connection:
        # The registry track keeps `alembic_version`; this track keeps its own
        # table. A stamp an earlier build left in `alembic_version` is moved
        # once; an ambiguous state is refused.
        # One write transaction (BEGIN IMMEDIATE, taken by the move) holds the move
        # and every revision: a second run started at the same time waits here, then
        # reads the new stamp. With a transaction each, both read the old one and the
        # slower run failed on it.
        with connection.begin():
            moved = move_legacy_metadata_stamp(connection, script_revisions(context.script))
            context.configure(
                connection=connection,
                target_metadata=None,
                version_table=METADATA_VERSION_TABLE,
            )
            context.run_migrations()
        log_if_moved(moved)


run_migrations_online()
