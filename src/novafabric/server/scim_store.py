"""SQLite store for SCIM 2.0 provisioning (server mode only).

ADR-0139 / spec ``the private design/spec/scim-provisioning-v0.md``: stored SCIM User
subset (PII-minimal, closed) plus the append-only provisioning audit log.

Additive tables in the existing registry SQLite database — no existing table
is altered. Local mode never touches this module: it is only reachable via
the ``/scim/v2`` routes, which are inert unless SCIM is explicitly enabled.

Schema:
    CREATE TABLE IF NOT EXISTS scim_users (
        id            TEXT PRIMARY KEY,
        user_name     TEXT NOT NULL UNIQUE,
        external_id   TEXT,
        display_name  TEXT,
        active        INTEGER NOT NULL,
        emails        TEXT,           -- JSON array of {value, primary}
        created       TEXT NOT NULL,  -- RFC 3339 UTC
        last_modified TEXT NOT NULL
    )
    CREATE TABLE IF NOT EXISTS scim_audit_events (
        event_id        TEXT PRIMARY KEY,  -- ULID, append-only
        occurred_at     TEXT NOT NULL,     -- RFC 3339 UTC
        actor           TEXT NOT NULL,     -- provisioning-token identity
        operation       TEXT NOT NULL,     -- user.create / user.deactivate / ...
        resource_type   TEXT NOT NULL,     -- User | Group
        subject         TEXT NOT NULL,     -- affected userName
        roles_before    TEXT NOT NULL,     -- JSON array of role strings
        roles_after     TEXT NOT NULL,
        scim_request_id TEXT
    )
    CREATE TABLE IF NOT EXISTS scim_user_tombstones (
        user_name   TEXT PRIMARY KEY,  -- RBAC subject of a hard-deleted User
        user_id     TEXT NOT NULL,     -- the deleted SCIM id (provenance)
        deleted_at  TEXT NOT NULL,     -- RFC 3339 UTC
        external_id TEXT               -- the deleted User's externalId, if it had one
    )

A tombstone keeps a hard-deleted subject blocked: without it a DELETE left no
row for :func:`is_deprovisioned` to match, so the subject's offline tokens and
API keys kept working. Re-creating a User with the same ``userName`` clears it.
An inactive create that is refused for its name writes one too (:func:`block_user_name`).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from novafabric._stored_record import StoredRecordError, reading_stored_record, stored_json
from novafabric.capture._ulid import new_ulid
from novafabric.serve import audit as serve_audit

logger = logging.getLogger(__name__)

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")

_DDL = """
CREATE TABLE IF NOT EXISTS scim_users (
    id            TEXT PRIMARY KEY,
    user_name     TEXT NOT NULL UNIQUE,
    external_id   TEXT,
    display_name  TEXT,
    active        INTEGER NOT NULL,
    emails        TEXT,
    created       TEXT NOT NULL,
    last_modified TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scim_audit_events (
    event_id        TEXT PRIMARY KEY,
    occurred_at     TEXT NOT NULL,
    actor           TEXT NOT NULL,
    operation       TEXT NOT NULL,
    resource_type   TEXT NOT NULL,
    subject         TEXT NOT NULL,
    roles_before    TEXT NOT NULL,
    roles_after     TEXT NOT NULL,
    scim_request_id TEXT
);
CREATE TABLE IF NOT EXISTS scim_groups (
    id            TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    external_id   TEXT,
    created       TEXT NOT NULL,
    last_modified TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scim_group_members (
    group_id TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    PRIMARY KEY (group_id, user_id)
);
CREATE TABLE IF NOT EXISTS scim_group_role_grants (
    subject TEXT NOT NULL,   -- RBAC subject (userName) SCIM granted a role to
    role    TEXT NOT NULL,
    PRIMARY KEY (subject, role)
);
CREATE TABLE IF NOT EXISTS scim_user_tombstones (
    user_name   TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    deleted_at  TEXT NOT NULL,
    external_id TEXT
);
"""

#: The only attributes persisted for a filter query (least-surface subset).
FILTERABLE_ATTRIBUTES = ("userName", "externalId", "active")
#: The same for a group.
GROUP_FILTERABLE_ATTRIBUTES = ("displayName", "externalId")


class DuplicateUserNameError(Exception):
    """Raised when a create would violate the unique ``userName`` constraint."""


@dataclass
class ScimUser:
    """The stored, PII-minimal SCIM User subset (spec: closed schema)."""

    id: str
    user_name: str
    active: bool
    external_id: str | None = None
    display_name: str | None = None
    emails: list[dict[str, Any]] = field(default_factory=list)
    created: str = ""
    last_modified: str = ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_conn(
    db_path: Path | None, *, read: bool = False, for_display: bool = False
) -> sqlite3.Connection:
    """*for_display* reads a name that is not UTF-8 with escapes instead of raising."""
    from novafabric.registry.store import (
        get_connection,
        get_db_path,
        get_read_connection,
        shown_text,
    )

    resolved = db_path or get_db_path()
    conn = get_read_connection(resolved) if read else get_connection(resolved)
    conn.row_factory = sqlite3.Row
    if for_display:
        conn.text_factory = shown_text
    conn.executescript(_DDL)
    _add_tombstone_external_id(conn)
    conn.commit()
    return conn


def _tombstone_columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(scim_user_tombstones)")}


def _add_tombstone_external_id(conn: sqlite3.Connection) -> None:
    """An older registry has the tombstone table without ``external_id``."""
    if "external_id" in _tombstone_columns(conn):
        return
    try:
        conn.execute("ALTER TABLE scim_user_tombstones ADD COLUMN external_id TEXT")
    except sqlite3.OperationalError as exc:  # another connection added it first
        if "duplicate column" not in str(exc):
            raise


def _stored_emails(user_id: str, stored: str | None) -> list[dict[str, Any]]:
    """The emails of a row, with U+FFFD for each lone surrogate.

    Earlier versions stored such a character. It cannot be encoded, so one row failed
    every list that reached it. The row itself is left as it is.
    """
    if not stored:
        return []
    with reading_stored_record("a stored user", user_id):
        text, damaged = _LONE_SURROGATE.subn(
            "\ufffd", json.dumps(stored_json(stored, list), ensure_ascii=False)
        )
    if damaged:
        logger.warning(
            "SCIM user %s: an email holds a character that cannot be encoded; "
            "it is answered as U+FFFD until the user is provisioned again",
            user_id,
        )
    emails: list[dict[str, Any]] = json.loads(text)
    return emails


def _row_to_user(row: sqlite3.Row, *, need_emails: bool = True) -> ScimUser:
    """The user of *row*. Without *need_emails*, emails that cannot be read are left out."""
    try:
        emails = _stored_emails(row["id"], row["emails"])
    except StoredRecordError as exc:
        if need_emails:
            raise
        emails = []
        logger.warning("SCIM user %s: going on without the emails: %s", row["id"], exc)
    return ScimUser(
        id=row["id"],
        user_name=row["user_name"],
        active=bool(row["active"]),
        external_id=row["external_id"],
        display_name=row["display_name"],
        emails=emails,
        created=row["created"],
        last_modified=row["last_modified"],
    )


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


def create_user(
    user_name: str,
    *,
    active: bool = True,
    external_id: str | None = None,
    display_name: str | None = None,
    emails: list[dict[str, Any]] | None = None,
    db_path: Path | None = None,
) -> ScimUser:
    """Insert a new SCIM user. Raises DuplicateUserNameError on userName clash."""
    now = _now()
    user = ScimUser(
        id=new_ulid(),
        user_name=user_name,
        active=active,
        external_id=external_id,
        display_name=display_name,
        emails=emails or [],
        created=now,
        last_modified=now,
    )
    conn = _get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO scim_users
                (id, user_name, external_id, display_name, active, emails,
                 created, last_modified)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user.id,
                user.user_name,
                user.external_id,
                user.display_name,
                int(user.active),
                json.dumps(user.emails),
                user.created,
                user.last_modified,
            ),
        )
        # A deliberate re-create of a hard-deleted userName re-provisions the
        # subject; its new row (and its ``active`` flag) governs from now on.
        conn.execute(
            "DELETE FROM scim_user_tombstones WHERE user_name = ?", (user.user_name,)
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise DuplicateUserNameError(
            f"a SCIM user with userName {user_name!r} already exists"
        ) from exc
    finally:
        conn.close()
    return user


def get_user(
    user_id: str, *, need_emails: bool = True, db_path: Path | None = None
) -> ScimUser | None:
    """Return the user with *user_id*, or None.

    ``need_emails=False`` is for the actions on a user: damaged emails must not keep a
    subject active. They are then left out, with a warning in the log, instead of raising.
    """
    conn = _get_conn(db_path, read=True)
    try:
        row = conn.execute(
            "SELECT * FROM scim_users WHERE id = ?", (user_id,)
        ).fetchone()
        return _row_to_user(row, need_emails=need_emails) if row else None
    finally:
        conn.close()


def list_users(
    *,
    filter_attr: str | None = None,
    filter_value: str | bool | None = None,
    start_index: int = 1,
    count: int | None = None,
    db_path: Path | None = None,
) -> tuple[int, list[ScimUser]]:
    """Return ``(total_results, page)`` with optional ``eq`` filter + pagination.

    *filter_attr* must be one of FILTERABLE_ATTRIBUTES (caller-validated).
    *start_index* is 1-based per RFC 7644 §3.4.2.4.
    """
    where = ""
    params: list[Any] = []
    if filter_attr is not None:
        column = {
            "userName": "user_name",
            "externalId": "external_id",
            "active": "active",
        }[filter_attr]
        where = f" WHERE {column} = ?"
        params.append(int(filter_value) if isinstance(filter_value, bool) else filter_value)

    conn = _get_conn(db_path, read=True, for_display=True)
    try:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM scim_users{where}", params
        ).fetchone()["c"]
        sql = f"SELECT * FROM scim_users{where} ORDER BY created, id"
        page_params = list(params)
        limit = -1 if count is None else max(count, 0)
        sql += " LIMIT ? OFFSET ?"
        page_params.extend([limit, max(start_index - 1, 0)])
        rows = conn.execute(sql, page_params).fetchall()
        return total, [_row_to_user(r) for r in rows]
    finally:
        conn.close()


def update_user(
    user_id: str,
    *,
    changes: dict[str, Any],
    db_path: Path | None = None,
) -> ScimUser | None:
    """Apply *changes* (keys: active, display_name, external_id, emails) to a user.

    Returns the updated user, or None if *user_id* does not exist. The change is stored by
    then, so emails that cannot be read are left out of the answer and do not fail it.
    """
    allowed = {"active", "display_name", "external_id", "emails"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"unsupported scim_users columns: {sorted(unknown)}")
    if not changes:
        return get_user(user_id, need_emails=False, db_path=db_path)
    sets = ", ".join(f"{key} = ?" for key in changes)
    params: list[Any] = [
        json.dumps(v) if key == "emails" else int(v) if isinstance(v, bool) else v
        for key, v in changes.items()
    ]
    conn = _get_conn(db_path)
    try:
        cursor = conn.execute(
            f"UPDATE scim_users SET {sets}, last_modified = ? WHERE id = ?",
            [*params, _now(), user_id],
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_user(user_id, need_emails=False, db_path=db_path)


def is_deprovisioned(user_name: str, *, db_path: Path | None = None) -> bool:
    """True when SCIM de-provisioned *user_name*: ``active: false`` or hard-deleted.

    The auth path asks this for every offline token and every API key (SCIM
    spec, "Deactivation semantics": a credential issued to a de-provisioned
    subject MUST fail validation). A hard DELETE leaves a tombstone row, so a
    deleted subject stays blocked until a User with that ``userName`` is
    created again.

    A subject that is no stored ``userName`` is also matched against ``externalId``:
    an identity provider may put that value in ``sub``, and roles and API keys are
    then given to it. See :func:`_external_id_deprovisioned`.

    Read-only: it never creates the SCIM tables, so a registry
    that never saw SCIM answers False with no schema change, and a registry
    from before the tombstone table answers from ``scim_users`` alone. Store
    errors propagate — the caller fails closed.
    """
    from novafabric.registry.store import get_connection, get_db_path

    path = db_path or get_db_path()
    if not path.exists():
        # No registry file: nothing was ever recorded. Do not create one (and its
        # directory) from the auth path; a read-only home would refuse every token.
        return False
    conn = get_connection(path)
    try:
        return is_deprovisioned_in(conn, user_name)
    finally:
        conn.close()


def is_deprovisioned_in(conn: sqlite3.Connection, user_name: str) -> bool:
    """:func:`is_deprovisioned` on an open connection, inside the caller's transaction."""
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name IN ('scim_users', 'scim_user_tombstones')"
        ).fetchall()
    }
    if "scim_user_tombstones" in tables and (
        conn.execute(
            "SELECT 1 FROM scim_user_tombstones WHERE user_name = ?", (user_name,)
        ).fetchone()
        is not None
    ):
        return True
    if "scim_users" in tables:
        row = conn.execute(
            "SELECT active FROM scim_users WHERE user_name = ?", (user_name,)
        ).fetchone()
        if row is not None:  # a stored userName decides for itself
            return not bool(row[0])
    return _external_id_deprovisioned(conn, user_name, tables)


def _external_id_deprovisioned(
    conn: sqlite3.Connection, external_id: str, tables: set[Any]
) -> bool:
    """True when every user known under *external_id* is inactive or deleted.

    An active user with this ``externalId`` wins, so an identity provider that
    deletes a user and creates it again under another ``userName`` does not
    stay blocked. An empty value matches nothing.
    """
    if not external_id:
        return False
    if "scim_users" in tables:
        active = [
            bool(row[0])
            for row in conn.execute(
                "SELECT active FROM scim_users WHERE external_id = ?", (external_id,)
            )
        ]
        if active:
            return not any(active)
    if "scim_user_tombstones" not in tables or "external_id" not in _tombstone_columns(conn):
        return False
    return (
        conn.execute(
            "SELECT 1 FROM scim_user_tombstones WHERE external_id = ?", (external_id,)
        ).fetchone()
        is not None
    )


def delete_user(user_id: str, *, db_path: Path | None = None) -> bool:
    """Hard-delete a user row, leaving a tombstone. Returns True if a row was deleted.

    The tombstone and the deletion commit together, so there is no moment in
    which the row is gone and the subject is not yet blocked.
    """
    conn = _get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT user_name, external_id FROM scim_users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            "INSERT OR REPLACE INTO scim_user_tombstones"
            " (user_name, user_id, deleted_at, external_id) VALUES (?, ?, ?, ?)",
            (row["user_name"], user_id, _now(), row["external_id"]),
        )
        cursor = conn.execute("DELETE FROM scim_users WHERE id = ?", (user_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def block_user_name(
    user_name: str, *, external_id: str | None = None, db_path: Path | None = None
) -> None:
    """Tombstone *user_name*, so that its credentials are refused, without storing a User.

    For an inactive create under a name that no new user may have: offline tokens and API keys
    can carry that subject all the same.
    """
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO scim_user_tombstones"
            " (user_name, user_id, deleted_at, external_id) VALUES (?, ?, ?, ?)",
            (user_name, f"refused:{new_ulid()}", _now(), external_id),
        )
        conn.commit()
    finally:
        conn.close()


def backfill_tombstones(*, db_path: Path | None = None) -> int:
    """Tombstone every user an older server deleted, from its ``user.delete`` audit events.

    Before 0.111.0 a SCIM ``DELETE`` removed the ``scim_users`` row and appended a ``user.delete``
    event, and wrote no tombstone, so :func:`is_deprovisioned` found nothing for the subject and its
    offline tokens and API keys kept working. A subject gets a tombstone here when the latest
    ``user.create`` or ``user.delete`` event for it (by time, then event id) is a delete, no
    ``scim_users`` row holds that ``userName``, and it has no tombstone yet. Re-created users,
    users that still exist, group events and other operations are left alone. The server runs
    this at start; it is idempotent. The tombstone's ``user_id`` is ``backfilled:<event id>``
    (the old event does not record the SCIM id) and its ``deleted_at`` is the event's time.

    A registry with no SCIM audit table is not changed and no file is created. A delete whose audit
    event is not in the audit table cannot be recovered here. Returns the number of
    tombstones written. Store errors propagate: the server does not start with the gap open.
    """
    from novafabric.registry.store import get_connection, get_db_path

    path = db_path or get_db_path()
    if not path.exists():
        return 0
    conn = get_connection(path)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name IN ('scim_users', 'scim_audit_events', 'scim_user_tombstones')"
            ).fetchall()
        }
        if "scim_audit_events" not in tables:
            return 0
        latest: dict[str, tuple[str, str, str]] = {}
        for row in conn.execute(
            "SELECT subject, operation, occurred_at, event_id FROM scim_audit_events"
            " WHERE resource_type = 'User' AND operation IN ('user.create', 'user.delete')"
            " ORDER BY occurred_at, event_id"
        ):
            latest[row["subject"]] = (row["operation"], row["occurred_at"], row["event_id"])
        deleted = {name: v for name, v in latest.items() if v[0] == "user.delete"}
        if not deleted:
            return 0
        existing: set[str] = set()
        if "scim_users" in tables:
            existing |= {r[0] for r in conn.execute("SELECT user_name FROM scim_users")}
        if "scim_user_tombstones" in tables:
            existing |= {r[0] for r in conn.execute("SELECT user_name FROM scim_user_tombstones")}
        todo = {name: v for name, v in deleted.items() if name not in existing}
        if not todo:
            return 0
        conn.execute(
            "CREATE TABLE IF NOT EXISTS scim_user_tombstones ("
            " user_name TEXT PRIMARY KEY, user_id TEXT NOT NULL, deleted_at TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT OR IGNORE INTO scim_user_tombstones (user_name, user_id, deleted_at)"
            " VALUES (?, ?, ?)",
            [(name, f"backfilled:{event_id}", at) for name, (_op, at, event_id) in todo.items()],
        )
        conn.commit()
        return len(todo)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Append-only provisioning audit log (ADR-0139 D5)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SCIM Groups (ADR-0139 D3) — storage + membership
# ---------------------------------------------------------------------------


@dataclass
class ScimGroup:
    id: str
    display_name: str
    external_id: str | None
    members: list[str]  # SCIM User ids
    created: str
    last_modified: str


def _group_member_ids(conn: sqlite3.Connection, group_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT user_id FROM scim_group_members WHERE group_id = ? ORDER BY user_id",
        (group_id,),
    ).fetchall()
    return [r["user_id"] for r in rows]


def create_group(
    display_name: str,
    *,
    external_id: str | None = None,
    member_ids: list[str] | None = None,
    db_path: Path | None = None,
) -> ScimGroup:
    """Create a SCIM Group with an optional initial membership."""
    group_id = new_ulid()
    now = _now()
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "INSERT INTO scim_groups (id, display_name, external_id, created, last_modified)"
            " VALUES (?, ?, ?, ?, ?)",
            (group_id, display_name, external_id, now, now),
        )
        for uid in member_ids or []:
            conn.execute(
                "INSERT OR IGNORE INTO scim_group_members (group_id, user_id) VALUES (?, ?)",
                (group_id, uid),
            )
        conn.commit()
        members = _group_member_ids(conn, group_id)
    finally:
        conn.close()
    return ScimGroup(group_id, display_name, external_id, members, now, now)


def get_group(group_id: str, *, db_path: Path | None = None) -> ScimGroup | None:
    conn = _get_conn(db_path, read=True)
    try:
        row = conn.execute(
            "SELECT * FROM scim_groups WHERE id = ?", (group_id,)
        ).fetchone()
        if row is None:
            return None
        members = _group_member_ids(conn, group_id)
    finally:
        conn.close()
    return ScimGroup(
        row["id"], row["display_name"], row["external_id"], members,
        row["created"], row["last_modified"],
    )


def list_groups(
    *,
    where: tuple[str, str | bool] | None = None,
    start_index: int = 1,
    count: int | None = None,
    max_members: int | None = None,
    db_path: Path | None = None,
) -> tuple[int, list[ScimGroup]]:
    """``(total_results, page)`` of the groups, by displayName; :func:`list_users` for groups.

    *where* is an ``eq`` filter on one of GROUP_FILTERABLE_ATTRIBUTES (caller-validated).
    The page ends before the group that takes it over *max_members*, never before its first.
    """
    clause = ""
    params: list[Any] = []
    if where is not None:
        column = {"displayName": "display_name", "externalId": "external_id"}[where[0]]
        clause = f" WHERE {column} = ?"
        params.append(where[1])
    conn = _get_conn(db_path, read=True, for_display=True)
    try:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM scim_groups{clause}", params  # noqa: S608
        ).fetchone()["c"]
        rows = conn.execute(
            f"SELECT *, (SELECT COUNT(*) FROM scim_group_members m"  # noqa: S608
            f" WHERE m.group_id = scim_groups.id) AS size FROM scim_groups{clause}"
            " ORDER BY display_name, id LIMIT ? OFFSET ?",
            [*params, -1 if count is None else max(count, 0), max(start_index - 1, 0)],
        ).fetchall()
        page: list[ScimGroup] = []
        members = 0
        for r in rows:
            members += r["size"]
            if page and max_members is not None and members > max_members:
                break
            page.append(ScimGroup(
                r["id"], r["display_name"], r["external_id"],
                _group_member_ids(conn, r["id"]), r["created"], r["last_modified"],
            ))
        return total, page
    finally:
        conn.close()


def replace_group(
    group_id: str,
    *,
    display_name: str,
    external_id: str | None = None,
    member_ids: list[str] | None = None,
    db_path: Path | None = None,
) -> ScimGroup | None:
    """RFC 7644 §3.5.1 full replace: displayName, externalId and membership.

    All mutations happen in one transaction (single connection, one commit), so
    a PUT never leaves a group half-replaced. Returns the updated group, or
    None if *group_id* does not exist (nothing is mutated in that case).
    """
    now = _now()
    conn = _get_conn(db_path)
    try:
        cursor = conn.execute(
            "UPDATE scim_groups SET display_name = ?, external_id = ?,"
            " last_modified = ? WHERE id = ?",
            (display_name, external_id, now, group_id),
        )
        if cursor.rowcount == 0:
            conn.rollback()
            return None
        conn.execute(
            "DELETE FROM scim_group_members WHERE group_id = ?", (group_id,)
        )
        for uid in member_ids or []:
            conn.execute(
                "INSERT OR IGNORE INTO scim_group_members (group_id, user_id) VALUES (?, ?)",
                (group_id, uid),
            )
        conn.commit()
        members = _group_member_ids(conn, group_id)
        row = conn.execute(
            "SELECT created FROM scim_groups WHERE id = ?", (group_id,)
        ).fetchone()
    finally:
        conn.close()
    return ScimGroup(group_id, display_name, external_id, members, row["created"], now)


def add_group_member(group_id: str, user_id: str, *, db_path: Path | None = None) -> None:
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO scim_group_members (group_id, user_id) VALUES (?, ?)",
            (group_id, user_id),
        )
        conn.execute(
            "UPDATE scim_groups SET last_modified = ? WHERE id = ?", (_now(), group_id)
        )
        conn.commit()
    finally:
        conn.close()


def remove_group_member(group_id: str, user_id: str, *, db_path: Path | None = None) -> None:
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "DELETE FROM scim_group_members WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        )
        conn.execute(
            "UPDATE scim_groups SET last_modified = ? WHERE id = ?", (_now(), group_id)
        )
        conn.commit()
    finally:
        conn.close()


def delete_group(group_id: str, *, db_path: Path | None = None) -> bool:
    conn = _get_conn(db_path)
    try:
        cur = conn.execute("DELETE FROM scim_groups WHERE id = ?", (group_id,))
        conn.execute("DELETE FROM scim_group_members WHERE group_id = ?", (group_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def groups_for_user(user_id: str, *, db_path: Path | None = None) -> list[tuple[str, str]]:
    """``(group id, displayName)`` of every group the given SCIM User id belongs to."""
    conn = _get_conn(db_path, read=True)
    try:
        rows = conn.execute(
            "SELECT g.id, g.display_name FROM scim_groups g "
            "JOIN scim_group_members m ON m.group_id = g.id WHERE m.user_id = ?",
            (user_id,),
        ).fetchall()
        return [(r["id"], r["display_name"]) for r in rows]
    finally:
        conn.close()


def group_display_names_for_user(user_id: str, *, db_path: Path | None = None) -> list[str]:
    """Return the displayNames of every group the given SCIM User id belongs to."""
    conn = _get_conn(db_path, read=True)
    try:
        rows = conn.execute(
            "SELECT g.display_name FROM scim_groups g "
            "JOIN scim_group_members m ON m.group_id = g.id WHERE m.user_id = ?",
            (user_id,),
        ).fetchall()
        return [r["display_name"] for r in rows]
    finally:
        conn.close()


#: ``assigned_by`` provenance marker for RBAC rows SCIM created (ADR-0190).
SCIM_ROLE_SOURCE = "scim:group"


@dataclass(frozen=True)
class ReconcileResult:
    """Effect of reconciling a subject's SCIM-owned roles to a desired set."""

    before: set[str]
    after: set[str]
    granted: set[str]
    revoked: set[str]


def _scim_owned_roles(subject: str, *, db_path: Path | None) -> set[str]:
    conn = _get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT role FROM scim_group_role_grants WHERE subject = ?", (subject,)
        ).fetchall()
        return {row["role"] for row in rows}
    finally:
        conn.close()


def _record_scim_grant(subject: str, role: str, *, db_path: Path | None) -> None:
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO scim_group_role_grants (subject, role) VALUES (?, ?)",
            (subject, role),
        )
        conn.commit()
    finally:
        conn.close()


def _drop_scim_grant(subject: str, role: str, *, db_path: Path | None) -> None:
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "DELETE FROM scim_group_role_grants WHERE subject = ? AND role = ?",
            (subject, role),
        )
        conn.commit()
    finally:
        conn.close()


def last_admin_stranded(
    group_names_after: dict[str, list[str]],
    mapping: Any,
    *,
    oidc_configured: bool,
    db_path: Path | None = None,
) -> str | None:
    """The subject a group change would strip of the last admin role, else None.

    *group_names_after* maps each affected SCIM User id to the group displayNames
    it would have once the change is applied. The roles each would then hold are
    resolved exactly as :func:`reconcile_subject_roles` would apply them (none
    for an inactive user), and the change strands the last admin when the
    SCIM-owned admin grants it revokes are every admin assignment there is. As in
    ``revoke_role``, the assignment of a de-provisioned subject does not count.
    Routes call this *before* mutating a group, so a refused change leaves the
    group as it was (review server-20); the guard in ``revoke_role`` still
    backs it under a concurrent change.
    """
    if oidc_configured:
        return None  # ADR-0060: an IdP is an admin path; revoke_role never refuses
    from novafabric.server import rbac_store
    from novafabric.server.scim_group_mapping import resolve_roles

    losing: list[str] = []
    for user_id, names in group_names_after.items():
        user = get_user(user_id, need_emails=False, db_path=db_path)
        if user is None or not user.active:
            continue  # no admin path: de-provisioned credentials are refused
        desired = resolve_roles(names, mapping)
        if "admin" in desired or "admin" not in _scim_owned_roles(user.user_name, db_path=db_path):
            continue
        if rbac_store.get_assigned_by(user.user_name, "admin", db_path=db_path) == SCIM_ROLE_SOURCE:
            losing.append(user.user_name)
    if not losing:
        return None
    remaining = any(
        a["role"] == "admin"
        and a["subject"] not in losing
        and not is_deprovisioned(a["subject"], db_path=db_path)
        for a in rbac_store.list_assignments(db_path=db_path)
    )
    return None if remaining else losing[0]


def admin_locked_out_by(
    *,
    user_id: str | None,
    user_name: str,
    external_id: str | None,
    after: Literal["active", "inactive", "deleted"],
    db_path: Path | None = None,
) -> str | None:
    """The admin subject a user change would leave without any admin, else None.

    *after* is the state the user (*user_id*, None for one not stored) would be in.
    Revoking the roles of *user_name* is not all that state does: it also decides for
    an admin role given to the ``externalId``. So the change is written, the admin
    subjects are asked of :func:`is_deprovisioned_in`, and it is rolled back.
    """
    from novafabric.server import rbac_store

    admins = [
        a["subject"]
        for a in rbac_store.list_assignments(db_path=db_path)
        if a["role"] == "admin"
    ]
    if not admins:
        return None
    conn = _get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        in_force = [s for s in admins if not is_deprovisioned_in(conn, s)]
        if not in_force:
            return None
        if user_id is not None:
            conn.execute("DELETE FROM scim_users WHERE id = ?", (user_id,))
        if after == "deleted":
            conn.execute(
                "INSERT OR REPLACE INTO scim_user_tombstones"
                " (user_name, user_id, deleted_at, external_id) VALUES (?, ?, ?, ?)",
                (user_name, "trial", _now(), external_id),
            )
        else:
            conn.execute("DELETE FROM scim_user_tombstones WHERE user_name = ?", (user_name,))
            conn.execute(
                "INSERT OR REPLACE INTO scim_users"
                " (id, user_name, external_id, active, emails, created, last_modified)"
                " VALUES (?, ?, ?, ?, '[]', ?, ?)",
                (
                    user_id or "trial",
                    user_name,
                    external_id,
                    int(after == "active"),
                    _now(),
                    _now(),
                ),
            )
        if any(not is_deprovisioned_in(conn, s) for s in in_force):
            return None
        return in_force[0]
    finally:
        conn.rollback()
        conn.close()


def reconcile_subject_roles(
    subject: str,
    desired_roles: set[str],
    actor: str,
    *,
    scim_request_id: str | None = None,
    db_path: Path | None = None,
    oidc_configured: bool = False,
    grant: bool = True,
) -> ReconcileResult:
    """Make the subject's SCIM-owned RBAC roles equal ``desired_roles`` (ADR-0190).

    Only rows SCIM owns (``assigned_by == "scim:group"``) are ever granted or
    revoked; a role an operator/OIDC already owns is never seized or removed. The
    ADR-0060 last-admin guard fires on revoke (``LastAdminError`` propagates with
    no partial mutation of that role). One append-only audit event is written when
    the SCIM-owned role set changes. With ``grant=False`` roles are only revoked:
    a group route does that before it saves a removal.
    """
    from novafabric.server import rbac_store

    prev = _scim_owned_roles(subject, db_path=db_path)
    desired = set(desired_roles)
    granted: set[str] = set()
    revoked: set[str] = set()

    # Every desired role, not only ``desired - prev``: an intent row can outlive
    # its role assignment (de-provisioning revokes the assignments of a user who
    # stays in the group), and reactivation must then grant the role again.
    for role in sorted(desired) if grant else ():
        existing = rbac_store.get_assigned_by(subject, role, db_path=db_path)
        if existing is None:
            rbac_store.assign_role(subject, role, SCIM_ROLE_SOURCE, db_path=db_path)
            _record_scim_grant(subject, role, db_path=db_path)
            granted.add(role)
        elif existing == SCIM_ROLE_SOURCE and role not in prev:
            _record_scim_grant(subject, role, db_path=db_path)
            granted.add(role)
        # else: already SCIM-owned and assigned, or an operator/OIDC grant owns
        # this role — defer, do not seize it.

    for role in sorted(prev - desired):
        # revoke_role may raise LastAdminError; let it propagate before we drop
        # the intent row, so a refused revoke leaves state unchanged.
        if rbac_store.get_assigned_by(subject, role, db_path=db_path) == SCIM_ROLE_SOURCE:
            rbac_store.revoke_role(
                subject, role, db_path=db_path, oidc_configured=oidc_configured
            )
            revoked.add(role)
        _drop_scim_grant(subject, role, db_path=db_path)

    after = _scim_owned_roles(subject, db_path=db_path)
    if after != prev:
        append_audit_event(
            actor=actor,
            operation="group-role-remap",
            resource_type="Group",
            subject=subject,
            roles_before=sorted(prev),
            roles_after=sorted(after),
            scim_request_id=scim_request_id,
            db_path=db_path,
        )

    return ReconcileResult(before=prev, after=after, granted=granted, revoked=revoked)


def append_audit_event(
    *,
    actor: str,
    operation: str,
    resource_type: str,
    subject: str,
    roles_before: list[str],
    roles_after: list[str],
    scim_request_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Append one immutable provisioning audit event and return it."""
    event: dict[str, Any] = {
        "event_id": new_ulid(),
        "occurred_at": _now(),
        "actor": actor,
        "operation": operation,
        "resource_type": resource_type,
        "subject": subject,
        "roles_before": roles_before,
        "roles_after": roles_after,
        "scim_request_id": scim_request_id,
    }
    try:
        conn = _get_conn(db_path)
        try:
            conn.execute(
                """
                INSERT INTO scim_audit_events
                    (event_id, occurred_at, actor, operation, resource_type,
                     subject, roles_before, roles_after, scim_request_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["occurred_at"],
                    event["actor"],
                    event["operation"],
                    event["resource_type"],
                    event["subject"],
                    json.dumps(roles_before),
                    json.dumps(roles_after),
                    scim_request_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        # A SCIM route answers for the change it already made; anyone else gets the error.
        if not serve_audit.note_lost(operation, exc):
            raise
    return event


def list_audit_events(
    *,
    subject: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return provisioning audit events (oldest first), optionally by subject."""
    conn = _get_conn(db_path, read=True)
    try:
        if subject is not None:
            rows = conn.execute(
                "SELECT * FROM scim_audit_events WHERE subject = ?"
                " ORDER BY occurred_at, event_id",
                (subject,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM scim_audit_events ORDER BY occurred_at, event_id"
            ).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            record["roles_before"] = json.loads(record["roles_before"])
            record["roles_after"] = json.loads(record["roles_after"])
            events.append(record)
        return events
    finally:
        conn.close()
