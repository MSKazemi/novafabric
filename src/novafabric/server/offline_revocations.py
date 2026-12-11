"""Offline-token revocations held in the server registry (owner decision A13).

``nova server revoke-token`` marks a token in ``<key-stem>-tokens.db`` beside the
signing key on the host where it runs. A server that holds only the ``.pub``
never reads that file, so the revocation never reached it. This store lives in
the server's own registry (``server.db_path``), is written by the admin route
``POST /v0/admin/offline-tokens/{token_id}/revoke`` and is consulted on every
offline-token request. The file-based check stays in force beside it.

Schema (additive; created on the first revocation, never at import time)::

    CREATE TABLE IF NOT EXISTS offline_token_revocations (
        token_id   TEXT PRIMARY KEY,
        revoked_at TEXT NOT NULL,
        revoked_by TEXT NOT NULL,
        reason     TEXT
    )
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

TABLE = "offline_token_revocations"

_DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    token_id   TEXT PRIMARY KEY,
    revoked_at TEXT NOT NULL,
    revoked_by TEXT NOT NULL,
    reason     TEXT
)
"""


@dataclass(frozen=True)
class Revocation:
    """One row of the revocation store."""

    token_id: str
    revoked_at: str
    revoked_by: str
    reason: str | None
    #: False when this call recorded it; True when it was already revoked.
    already_revoked: bool


def revoke(
    token_id: str,
    *,
    revoked_by: str,
    reason: str | None = None,
    db_path: Path | None = None,
) -> Revocation:
    """Record *token_id* as revoked. Idempotent: a second call keeps the first row.

    No record of the token's issue is needed — the server never saw it.
    """
    from novafabric.registry.store import get_connection, get_db_path

    conn = get_connection(db_path or get_db_path())
    try:
        conn.execute(_DDL)
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            f"INSERT OR IGNORE INTO {TABLE} (token_id, revoked_at, revoked_by, reason)"
            " VALUES (?, ?, ?, ?)",
            (token_id, now, revoked_by, reason),
        )
        conn.commit()
        inserted = cur.rowcount == 1
        row = conn.execute(
            f"SELECT token_id, revoked_at, revoked_by, reason FROM {TABLE}"
            " WHERE token_id = ?",
            (token_id,),
        ).fetchone()
    finally:
        conn.close()
    if inserted:
        logger.info("Revoked offline token %s in the server registry", token_id)
    return Revocation(
        token_id=row["token_id"],
        revoked_at=row["revoked_at"],
        revoked_by=row["revoked_by"],
        reason=row["reason"],
        already_revoked=not inserted,
    )


def is_revoked(token_id: str, *, db_path: Path | None = None) -> bool:
    """True when the registry holds a revocation for *token_id*.

    Read-only: a registry that never saw a revocation has no table and answers
    False with no schema change. Store errors propagate — the caller fails closed.
    """
    from novafabric.registry.store import get_connection, get_db_path

    path = db_path or get_db_path()
    if not path.exists():
        # No registry file: nothing was ever recorded. Do not create one (and its
        # directory) from the auth path; a read-only home would refuse every token.
        return False
    conn = get_connection(path)
    try:
        if (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
            ).fetchone()
            is None
        ):
            return False
        return (
            conn.execute(f"SELECT 1 FROM {TABLE} WHERE token_id = ?", (token_id,)).fetchone()
            is not None
        )
    finally:
        conn.close()
