"""Persistent role assignment store for the NovaFabric server.

ADR-0018: role_assignments table in SQLite.
ADR-0060: revoke + lockout invariant added in v0.14 for the HTTP role-management surface.

Schema:
    CREATE TABLE IF NOT EXISTS role_assignments (
        subject     TEXT NOT NULL,
        role        TEXT NOT NULL,
        assigned_by TEXT NOT NULL,
        assigned_at TEXT NOT NULL,
        PRIMARY KEY (subject, role)
    )
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_DDL = """
CREATE TABLE IF NOT EXISTS role_assignments (
    subject     TEXT NOT NULL,
    role        TEXT NOT NULL,
    assigned_by TEXT NOT NULL,
    assigned_at TEXT NOT NULL,
    PRIMARY KEY (subject, role)
)
"""


class LastAdminError(Exception):
    """Raised when a revoke would leave the system with no admin path.

    See ADR-0060 for the invariant: at least one row with role='admin' in
    role_assignments must remain, OR the server must have OIDC configured (its
    YAML ``oidc:`` block) so JWT-claim-based admins can still authenticate.
    A row whose subject SCIM de-provisioned does not count: its credentials are refused.
    """


def _get_conn(db_path: Path | None, *, read: bool = False) -> sqlite3.Connection:
    from novafabric.registry.store import get_connection, get_db_path, get_read_connection

    resolved = db_path or get_db_path()
    conn = get_read_connection(resolved) if read else get_connection(resolved)
    conn.row_factory = sqlite3.Row
    conn.execute(_DDL)
    conn.commit()
    return conn


def assign_role(
    subject: str,
    role: str,
    assigned_by: str,
    *,
    db_path: Path | None = None,
) -> None:
    """Insert or replace a role assignment for *subject*. Idempotent."""
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO role_assignments
                (subject, role, assigned_by, assigned_at)
            VALUES (?, ?, ?, ?)
            """,
            (subject, role, assigned_by, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_roles(subject: str, *, db_path: Path | None = None) -> list[str]:
    """Return the list of roles assigned to *subject* in the DB."""
    conn = _get_conn(db_path, read=True)
    try:
        rows = conn.execute(
            "SELECT role FROM role_assignments WHERE subject = ?", (subject,)
        ).fetchall()
        return [row["role"] for row in rows]
    finally:
        conn.close()


def get_assigned_by(
    subject: str, role: str, *, db_path: Path | None = None
) -> str | None:
    """Return the ``assigned_by`` provenance of a (subject, role) row, or None.

    Used by SCIM reconcile (ADR-0190) to touch only the rows it owns
    (``assigned_by == "scim:group"``) and never a manual / OIDC grant.
    """
    conn = _get_conn(db_path, read=True)
    try:
        row = conn.execute(
            "SELECT assigned_by FROM role_assignments WHERE subject = ? AND role = ?",
            (subject, role),
        ).fetchone()
        return row["assigned_by"] if row is not None else None
    finally:
        conn.close()


def list_assignments(
    *, db_path: Path | None = None, limit: int | None = None, for_display: bool = False
) -> list[dict[str, str]]:
    """Return the role assignments: all of them, or at most *limit*.

    *for_display* shows a subject that is not UTF-8 with escapes (``shown_text``). Without
    it such a row raises: the last-admin guard must not take it for another admin.
    """
    from novafabric.registry.store import shown_text

    conn = _get_conn(db_path, read=True)
    if for_display:
        conn.text_factory = shown_text
    try:
        rows = conn.execute(
            "SELECT subject, role, assigned_by, assigned_at FROM role_assignments LIMIT ?",
            (-1 if limit is None else limit,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def list_subjects(*, db_path: Path | None = None) -> list[str]:
    """Return the distinct subjects that have at least one role assignment."""
    conn = _get_conn(db_path, read=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT subject FROM role_assignments ORDER BY subject"
        ).fetchall()
        return [row["subject"] for row in rows]
    finally:
        conn.close()


def revoke_role(
    subject: str,
    role: str,
    *,
    db_path: Path | None = None,
    oidc_configured: bool = False,
) -> bool:
    """Revoke *role* from *subject*.

    Returns True if a row was deleted, False if the assignment did not exist.

    Raises LastAdminError if the deletion would leave the system with no admin
    path: no remaining ``role_assignments`` admin row AND *oidc_configured* is
    False. The row of a subject that SCIM de-provisioned is no admin path: it does
    not count, and revoking it is never refused.

    Callers pass the server's own ``config.oidc.enabled`` (L15: this used
    to read the env var ``NOVA_OIDC_ISSUER``, which server-mode OIDC never
    reads, so a real OIDC server got a false refusal and a stray env var
    disabled the guard). The default keeps the guard on.

    The existence check, the last-admin count and the DELETE are one atomic step:
    ``BEGIN IMMEDIATE`` takes SQLite's write lock *before* the count. In the old
    deferred transaction, two concurrent revokes of the last two admins each
    counted "one other admin" and both deleted, leaving none (review r6). A second
    revoke now waits for the lock (sqlite3's busy timeout) and counts after the
    first commits. The role store is SQLite in every server mode, so there is no
    Postgres variant to lock.
    """
    conn = _get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        return _revoke_locked(conn, subject, role, oidc_configured=oidc_configured)
    finally:
        if conn.in_transaction:  # refused or not found: release the write lock
            conn.rollback()
        conn.close()


def _revoke_locked(
    conn: sqlite3.Connection, subject: str, role: str, *, oidc_configured: bool
) -> bool:
    """The body of :func:`revoke_role`; the caller holds the write lock and rolls back."""
    exists = conn.execute(
        "SELECT COUNT(*) AS c FROM role_assignments WHERE subject = ? AND role = ?",
        (subject, role),
    ).fetchone()["c"]
    if exists == 0:
        # Deleting a row that does not exist can never cause admin lockout —
        # report not-found instead of tripping the last-admin guard below
        # (which previously fired on an empty store and masked the 404).
        return False
    if role == "admin" and not oidc_configured:
        from novafabric.server.scim_store import is_deprovisioned_in

        others = conn.execute(
            "SELECT subject FROM role_assignments WHERE role = 'admin' AND subject != ?",
            (subject,),
        ).fetchall()
        if not is_deprovisioned_in(conn, subject) and all(
            is_deprovisioned_in(conn, other["subject"]) for other in others
        ):
            raise LastAdminError(
                f"refusing to revoke last admin role from {subject!r}: "
                "no other active admin assignment remains and no OIDC issuer is configured"
            )
    cursor = conn.execute(
        "DELETE FROM role_assignments WHERE subject = ? AND role = ?",
        (subject, role),
    )
    conn.commit()
    return cursor.rowcount > 0
