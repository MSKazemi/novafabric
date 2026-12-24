"""Put ``tenant_id`` in the primary key of ``signatures`` (Postgres track: ``v006``).

Revision ID: v002
Revises: v001
Create Date: 2026-12-24

``SQLiteMetadataStore.bootstrap`` does the same when it opens an older file. The
downgrade refuses, and names the row, when two tenants hold the same signature.
"""
from __future__ import annotations

import sqlite3
from typing import cast

from alembic import op

from novafabric.metadata_store._signature_key import (
    OLD_KEY,
    TENANT_KEY,
    rekey_sqlite_signatures,
)

revision = "v002"
down_revision = "v001"
branch_labels = None
depends_on = None


def _rekey(key: tuple[str, ...]) -> None:
    # The driver's connection: its transaction holds the rebuild and Alembic's stamp.
    raw = op.get_bind().connection.dbapi_connection
    rekey_sqlite_signatures(cast(sqlite3.Connection, raw), key)


def upgrade() -> None:
    _rekey(TENANT_KEY)


def downgrade() -> None:
    _rekey(OLD_KEY)
