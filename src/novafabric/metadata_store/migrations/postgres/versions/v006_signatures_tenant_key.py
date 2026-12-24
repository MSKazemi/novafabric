"""Put ``tenant_id`` in the primary key of ``signatures``.

Revision ID: v006
Revises: v005
Create Date: 2026-12-24

The key was ``(run_id, signature_hash)``, so the signature of a second tenant that
holds the same run was silently not stored (``ON CONFLICT DO NOTHING``). The key is
changed in place: no row is copied or dropped. Rows lost before are not brought back.

The downgrade fails when two tenants hold the same signature: Postgres names the
``(run_id, signature_hash)`` that does not fit, and nothing is changed.
"""
from __future__ import annotations

from alembic import op

from novafabric.metadata_store._signature_key import OLD_KEY, PG_KEY_BY_TENANT
from novafabric.metadata_store.migrations._copy_guard import lock_against_writes

revision = "v006"
down_revision = "v005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    lock_against_writes(op, "signatures")
    op.execute(PG_KEY_BY_TENANT)


def downgrade() -> None:
    lock_against_writes(op, "signatures")
    op.execute(
        "ALTER TABLE signatures DROP CONSTRAINT signatures_pkey, "
        f"ADD CONSTRAINT signatures_pkey PRIMARY KEY ({', '.join(OLD_KEY)})"
    )
