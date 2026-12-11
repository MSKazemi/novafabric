"""KG alias table + entity resolution queue DDL.

Adds two tables shaped for the Tier-2/Tier-3 entity resolution pipeline
(ADR-0067 Capsule Knowledge Graph v1).

No code reads or writes these tables today. The Tier-2 resolver
(``kg/alias_resolver.py``) and the Tier-3 queue writer (``kg/review_queue.py``)
each keep their own SQLite database (``alias_table`` and the review queue), not
these Postgres tables. They are reserved for a Postgres-backed resolver.

Tables are NOT tenant-scoped (they hold organisation-wide canonical name
mappings and review items, not per-tenant data), so no RLS policies are
applied here. No migration grants ``novafabric_app`` any privilege on them
(v001, v002, v004 and v005 grant only on the tenant tables), so the application
role cannot use them until a later migration adds a grant.

Revision ID: v003
Revises: v002
Create Date: 2026-05-19

References
----------
- ADR-0067: Capsule Knowledge Graph v1
- src/novafabric/kg/alias_resolver.py — Tier-2 resolver (SQLite ``alias_table``)
- src/novafabric/kg/review_queue.py   — Tier-3 queue writer (SQLite review queue)
"""
from __future__ import annotations

revision = "v003"
down_revision = "v002"
branch_labels = None
depends_on = None

# ---------------------------------------------------------------------------
# DDL strings — applied by upgrade() below (``nova db upgrade`` on the MetadataStore track)
# ---------------------------------------------------------------------------

UPGRADE_SQL = """
-- Tier-2: alias table maps raw entity names to canonical forms
CREATE TABLE IF NOT EXISTS kg_alias_table (
    raw_entity        TEXT        NOT NULL,
    canonical_entity  TEXT        NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT kg_alias_table_pkey PRIMARY KEY (raw_entity)
);

-- Tier-3: entity resolution queue holds entities needing human review
CREATE TABLE IF NOT EXISTS kg_entity_resolution_queue (
    id             BIGSERIAL   PRIMARY KEY,
    raw_entity     TEXT        NOT NULL,
    context_run_id TEXT,
    confidence     FLOAT       NOT NULL,
    status         TEXT        NOT NULL DEFAULT 'pending',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS kg_erq_status_idx
    ON kg_entity_resolution_queue(status);
CREATE INDEX IF NOT EXISTS kg_erq_raw_entity_idx
    ON kg_entity_resolution_queue(raw_entity);
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS kg_entity_resolution_queue;
DROP TABLE IF EXISTS kg_alias_table;
"""


def upgrade() -> None:
    """Apply KG tables DDL.

    Alembic invokes ``upgrade()`` with no arguments, so this must not take a
    connection — it previously declared ``upgrade(conn)`` and every run of
    ``nova db upgrade --revision head`` against Postgres died with
    ``TypeError: upgrade() missing 1 required positional argument: 'conn'``.
    The failure was latent because the deploy entrypoint pinned ``--revision
    v001`` and never reached v003. Uses ``op.execute`` like v001/v002.
    """
    from alembic import op  # noqa: PLC0415 — deferred import, matches v002

    for statement in UPGRADE_SQL.strip().split(";"):
        stmt = statement.strip()
        if stmt:
            op.execute(stmt)


def downgrade() -> None:
    """Remove KG tables.  Destructive — use with care."""
    from alembic import op  # noqa: PLC0415

    for statement in DOWNGRADE_SQL.strip().split(";"):
        stmt = statement.strip()
        if stmt:
            op.execute(stmt)
