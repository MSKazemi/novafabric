"""Keep access that was removed since a backup set was taken removed after ``nova restore``.

A server keeps its API keys, offline-token revocations, SCIM users, service accounts and
webhooks in ``registry.db``, which a restore replaces with the set's older copy. Without
this step a revoked key works again.

What a registry records as removed is carried into the restored one from every registry the
restore can see, unless a registry newer than the set shows that it was undone later: a user
created or reactivated again, a webhook enabled again, a rotation taken back. Otherwise a
removal of long ago would lock people out. Apart from those, this only takes access away.

A role, a membership or a webhook that was removed leaves no record: those that a registry
newer than the set no longer had are named, and left for the operator, because an absence can
also come from a damaged registry.

A registry that shares no record with the restored one is of another deployment. Its SCIM
users are matched by name, so they are not compared.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Optional

from novafabric._command_line import gap, nova_command
from novafabric._oneline import printable
from novafabric._sqlite_snapshot import read_without_writing
from novafabric._stored_record import text_or_bytes
from novafabric.backup.models import RestoreStepResult
from novafabric.retention.actions import bounded_names

STEP = "access-revocation-replay"

_Row = dict[str, Any]
_Tables = dict[str, list[_Row]]

_READ = (
    "api_keys",
    "offline_token_revocations",
    "token_audit",
    "service_accounts",
    "scim_users",
    "scim_user_tombstones",
    "webhooks",
    "role_assignments",
    "memberships",
    "scim_group_members",
)

#: Removed by deleting the row: table -> (what to call it, the columns that name one).
_BY_ABSENCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "role_assignments": ("role assignment", ("subject", "role")),
    "memberships": ("membership", ("principal", "scope_type", "scope_id", "role")),
    "webhooks": ("webhook", ("hook_id",)),
    "scim_group_members": ("SCIM group membership", ("group_id", "user_id")),
}

#: Ids that only one deployment has: (kind, table, column).
_OWN_IDS = (
    ("key", "api_keys", "key_id"),
    ("user", "scim_users", "id"),
    ("user", "scim_user_tombstones", "user_id"),
    ("account", "service_accounts", "id"),
    ("hook", "webhooks", "hook_id"),
    ("token", "token_audit", "token_id"),
)


def _tables_of(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _read(path: Path) -> tuple[_Tables, bool]:
    """The access tables of the registry at *path*, and whether all of them could be read."""

    def look(conn: sqlite3.Connection) -> tuple[_Tables, bool]:
        conn.text_factory = text_or_bytes  # one damaged text must not cost its whole table
        conn.row_factory = sqlite3.Row
        found: _Tables = {}
        whole = True
        present = _tables_of(conn)
        for table in _READ:
            if table not in present:
                continue
            try:
                found[table] = [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]  # noqa: S608
            except sqlite3.Error:
                whole = False
        return found, whole

    try:
        # Never read-write: closing would fold a kept copy's -wal into it and remove it.
        return read_without_writing(path, look)
    except (sqlite3.Error, OSError):
        return {}, False


def _text(row: _Row, *columns: str) -> Optional[tuple[str, ...]]:
    """The values of *columns* when each is a non-empty string, else None."""
    values = tuple(row.get(column) for column in columns)
    if all(isinstance(value, str) and value for value in values):
        return tuple(str(value) for value in values)
    return None


def _time(value: object) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _earlier(first: object, second: object) -> bool:
    """Whether time *first* is before *second*; True when that cannot be told."""
    one, other = _time(first), _time(second)
    try:
        return one is None or other is None or one < other
    except TypeError:  # one of them has no offset
        return True


@dataclass
class _InForce:
    """What the registries newer than the set show as in force again."""

    users: dict[str, list[object]] = field(default_factory=dict)  # name -> times written
    hooks: dict[str, list[object]] = field(default_factory=dict)  # hook id -> times written
    unrotated: list[tuple[set[str], set[str]]] = field(default_factory=list)

    def add(self, tables: _Tables) -> None:
        blocked = {row.get("user_name") for row in tables.get("scim_user_tombstones", [])}
        for row in tables.get("scim_users", []):
            if row.get("active") == 1 and (name := _text(row, "user_name")):
                if name[0] not in blocked:
                    self.users.setdefault(name[0], []).extend(
                        (row.get("created"), row.get("last_modified"))
                    )
        for row in tables.get("webhooks", []):
            if row.get("disabled") == 0 and (hook := _text(row, "hook_id")):
                self.hooks.setdefault(hook[0], []).append(row.get("updated_at"))
        keys = tables.get("api_keys", [])
        self.unrotated.append(
            (
                {str(row.get("key_id")) for row in keys if row.get("rotated_to") is None},
                {str(row.get("key_id")) for row in keys if row.get("revoked_at")},
            )
        )

    @staticmethod
    def _since(written: list[object], removed_at: object) -> bool:
        """Whether one of *written* is certainly at or after *removed_at*."""
        return any(not _earlier(when, removed_at) for when in written)

    def user(self, name: str, removed_at: object) -> bool:
        return self._since(self.users.get(name, []), removed_at)

    def hook(self, hook_id: str, removed_at: object) -> bool:
        return self._since(self.hooks.get(hook_id, []), removed_at)

    def rotation_undone(self, key_id: str, successor: str) -> bool:
        return any(key_id in plain and successor in gone for plain, gone in self.unrotated)


def _own_ids(tables: _Tables) -> set[tuple[str, str]]:
    return {
        (kind, str(row[column]))
        for kind, table, column in _OWN_IDS
        for row in tables.get(table, [])
        if row.get(column)
    }


def _revoke_keys(
    conn: sqlite3.Connection, rows: list[_Row], done: Counter[str], *, again: _InForce
) -> None:
    from novafabric.server.api_keys import _ensure_schema  # noqa: PLC0415

    _ensure_schema(conn)  # an older set lacks the rotation columns
    for row in rows:
        if revoked := _text(row, "revoked_at", "key_id"):
            done["API key(s) revoked"] += conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                revoked,
            ).rowcount
        rotated = _text(row, "rotated_to", "rotate_expires_at", "key_id")
        if rotated and not again.rotation_undone(rotated[2], rotated[0]):
            done["API key rotation(s) applied"] += conn.execute(
                "UPDATE api_keys SET rotated_to = ?, rotate_expires_at = ? "
                "WHERE key_id = ? AND rotated_to IS NULL",
                rotated,
            ).rowcount


def _revoke_tokens(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    from novafabric.server.offline_revocations import _DDL  # noqa: PLC0415

    conn.execute(_DDL)
    for row in rows:
        if key := _text(row, "token_id", "revoked_at", "revoked_by"):
            done["offline token(s) revoked"] += conn.execute(
                "INSERT OR IGNORE INTO offline_token_revocations"
                " (token_id, revoked_at, revoked_by, reason) VALUES (?, ?, ?, ?)",
                (*key, row.get("reason")),
            ).rowcount


def _mark_tokens(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    for row in rows:
        if row.get("revoked") and (key := _text(row, "token_id")):
            done["issued token record(s) marked revoked"] += conn.execute(
                "UPDATE token_audit SET revoked = 1 WHERE token_id = ? AND revoked = 0", key
            ).rowcount


def _disable_accounts(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    for row in rows:
        if row.get("disabled") and (key := _text(row, "id")):
            done["service account(s) disabled"] += conn.execute(
                "UPDATE service_accounts SET disabled = 1 WHERE id = ? AND disabled = 0", key
            ).rowcount


def _deactivate_users(
    conn: sqlite3.Connection,
    rows: list[_Row],
    done: Counter[str],
    *,
    set_taken_at: str,
    again: _InForce,
) -> None:
    """Deactivate by name: a user can be provisioned, or created anew, after the set."""
    from novafabric.server.scim_store import _DDL, _add_tombstone_external_id  # noqa: PLC0415

    conn.executescript(_DDL)
    _add_tombstone_external_id(conn)
    for row in rows:
        key = _text(row, "user_name", "id", "created", "last_modified")
        if key is None or row.get("active") != 0:
            continue
        user_name, user_id, created, stamp = key
        if again.user(user_name, stamp):
            continue  # reactivated since
        there = conn.execute(
            "SELECT last_modified FROM scim_users WHERE user_name = ?", (user_name,)
        ).fetchone()
        if there is not None:
            # A user can be reactivated, so only a change newer than the set's row counts.
            if _earlier(there[0], stamp):
                done["SCIM user(s) deactivated"] += conn.execute(
                    "UPDATE scim_users SET active = 0, last_modified = ? "
                    "WHERE user_name = ? AND active != 0",
                    (stamp, user_name),
                ).rowcount
            continue
        blocked = conn.execute(
            "SELECT 1 FROM scim_user_tombstones WHERE user_name = ?", (user_name,)
        ).fetchone()
        if blocked is None and not _earlier(stamp, set_taken_at):
            # The set has no such user, and its keys and tokens may be in use all the same.
            done["SCIM user(s) deactivated"] += conn.execute(
                "INSERT OR IGNORE INTO scim_users (id, user_name, external_id, display_name,"
                " active, emails, created, last_modified) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    user_id,
                    user_name,
                    row.get("external_id"),
                    row.get("display_name"),
                    row.get("emails"),
                    created,
                    stamp,
                ),
            ).rowcount


def _delete_users(
    conn: sqlite3.Connection,
    rows: list[_Row],
    done: Counter[str],
    *,
    set_taken_at: str,
    again: _InForce,
) -> None:
    from novafabric.server.scim_store import _DDL, _add_tombstone_external_id  # noqa: PLC0415

    conn.executescript(_DDL)
    _add_tombstone_external_id(conn)  # a set of an earlier release lacks the column
    for row in rows:
        key = _text(row, "user_name", "user_id", "deleted_at")
        if key is None or _earlier(key[2], set_taken_at):
            continue  # the set already reflects it
        user_name, user_id, deleted_at = key
        if again.user(user_name, deleted_at):
            continue  # created again since
        other = conn.execute(
            "SELECT created FROM scim_users WHERE user_name = ? AND id != ?",
            (user_name, user_id),
        ).fetchone()
        if other is not None and not _earlier(other[0], deleted_at):
            continue  # the set's user of that name is a later one
        conn.execute("DELETE FROM scim_users WHERE id = ?", (user_id,))
        done["deleted SCIM user(s) blocked"] += conn.execute(
            "INSERT OR IGNORE INTO scim_user_tombstones"
            " (user_name, user_id, deleted_at, external_id) VALUES (?, ?, ?, ?)",
            (user_name, user_id, deleted_at, row.get("external_id")),
        ).rowcount


def _disable_webhooks(
    conn: sqlite3.Connection, rows: list[_Row], done: Counter[str], *, again: _InForce
) -> None:
    for row in rows:
        key = _text(row, "hook_id")
        stamp = row.get("updated_at")
        if key is None or not row.get("disabled") or again.hook(key[0], stamp):
            continue
        there = conn.execute(
            "SELECT updated_at FROM webhooks WHERE hook_id = ?", key
        ).fetchone()
        if there is not None and _earlier(there[0], stamp):
            done["webhook(s) disabled"] += conn.execute(
                "UPDATE webhooks SET disabled = 1, updated_at = ? "
                "WHERE hook_id = ? AND disabled = 0",
                (str(stamp), key[0]),
            ).rowcount


def _apply(
    conn: sqlite3.Connection,
    source: _Tables,
    done: Counter[str],
    failed: dict[str, str],
    *,
    set_taken_at: str,
    again: _InForce,
    foreign: bool,
) -> None:
    """Carry the removals of one registry. A table that fails stops no other one."""
    present = _tables_of(conn)
    by_name = partial(_deactivate_users, set_taken_at=set_taken_at, again=again)
    deleted = partial(_delete_users, set_taken_at=set_taken_at, again=again)
    # (table the source records it in, table of the restored registry it needs, how)
    steps: list[tuple[str, Optional[str], Callable[..., None]]] = [
        ("api_keys", "api_keys", partial(_revoke_keys, again=again)),
        ("offline_token_revocations", None, _revoke_tokens),
        ("token_audit", "token_audit", _mark_tokens),
        ("service_accounts", "service_accounts", _disable_accounts),
        ("webhooks", "webhooks", partial(_disable_webhooks, again=again)),
    ]
    if not foreign:
        steps += [("scim_users", None, by_name), ("scim_user_tombstones", None, deleted)]
    for table, needs, step in steps:
        if not source.get(table) or (needs is not None and needs not in present):
            continue
        try:
            step(conn, source[table], done)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - reported, and the other tables still go on
            conn.rollback()
            failed[table] = type(exc).__name__


#: How to name a row that came back, where its columns are ids that say nothing.
_NAMED = {
    "scim_group_members": (
        "SELECT m.group_id, m.user_id, COALESCE(u.user_name, m.user_id),"
        " COALESCE(g.display_name, m.group_id) FROM scim_group_members m"
        " LEFT JOIN scim_users u ON u.id = m.user_id"
        " LEFT JOIN scim_groups g ON g.id = m.group_id"
    ),
}


def _returned(conn: sqlite3.Connection, newer: Sequence[_Tables]) -> Iterator[str]:
    """What the restored registry holds again that a registry newer than the set lacked.

    Not only the replaced one: after a stopped restore that one is a copy of the set.
    """
    present = _tables_of(conn)
    for table, (what, columns) in _BY_ABSENCE.items():
        kept = [
            {_text(row, *columns) for row in tables[table]} for tables in newer if table in tables
        ]
        if not kept or table not in present:
            continue
        query = _NAMED.get(table, f"SELECT {', '.join(columns)} FROM {table}")  # noqa: S608
        back = []
        for values in conn.execute(query):
            key = _text(dict(zip(columns, values)), *columns)
            if any(key not in had for had in kept):
                shown = tuple(values)[len(columns) :] or tuple(values)
                back.append(" ".join(str(value) for value in shown))
        if back:
            yield f"{len(back)} {what}(s) ({printable(bounded_names(sorted(back)))})"


def _no_admin_left(conn: sqlite3.Connection) -> bool:
    """Whether the restored registry names admins and every one of them is de-provisioned."""
    from novafabric.server.scim_store import is_deprovisioned_in  # noqa: PLC0415

    if "role_assignments" not in _tables_of(conn):
        return False
    admins = conn.execute("SELECT subject FROM role_assignments WHERE role = 'admin'").fetchall()
    return bool(admins) and all(
        isinstance(row[0], str) and is_deprovisioned_in(conn, row[0]) for row in admins
    )


def replay_removed_access(
    target: Path, sources: Sequence[Path], *, newer: Sequence[Path], set_taken_at: str
) -> Optional[RestoreStepResult]:
    """Carry the removals that *sources* record into the restored registry at *target*.

    *newer* are those of *sources* that hold what happened after the set was taken: the
    replaced registry, the deployment's present one, and those moved aside since. Returns None
    when there is nothing to say.
    """
    if not sources or not target.is_file():
        return None
    done: Counter[str] = Counter()
    failed: dict[str, str] = {}
    unread: list[str] = []
    foreign: list[str] = []
    returned: list[str] = []
    no_admin = False
    try:
        own = _own_ids(_read(target)[0])
        read: list[tuple[Path, _Tables, bool]] = []
        again = _InForce()
        trusted: list[_Tables] = []
        for path in sources:
            found, whole = _read(path)
            if not whole:
                unread.append(str(path))
            theirs = _own_ids(found)
            other = bool(own and theirs and not own & theirs)
            if other:
                foreign.append(str(path))
            elif path in newer:
                again.add(found)
                trusted.append(found)
            read.append((path, found, other))
        with contextlib.closing(sqlite3.connect(target)) as conn:
            conn.row_factory = sqlite3.Row  # the stores' schema upgrades read by name
            conn.text_factory = text_or_bytes
            for _, found, other in read:
                _apply(
                    conn,
                    found,
                    done,
                    failed,
                    set_taken_at=set_taken_at,
                    again=again,
                    foreign=other,
                )
            returned = list(_returned(conn, trusted))
            no_admin = _no_admin_left(conn)
    except Exception as exc:  # noqa: BLE001 - the crypto-shred replay after this must run
        failed["the restored registry"] = type(exc).__name__
    said = [f"{count} {what}" for what, count in done.items() if count]
    parts: list[str] = []
    if failed:
        why = ", ".join(f"{table} ({error})" for table, error in sorted(failed.items()))
        parts.append(
            f"NOT removed again: {why} — restore failed. Do not start a server on this home: "
            "revoked keys and tokens may work. Fix the cause and restore again"
        )
    if said:
        parts.append(f"removed again since the set was taken: {', '.join(said)}")
    if returned:
        parts.append(
            f"WARNING: back again, though a registry newer than the set no longer had them: "
            f"{'; '.join(returned)}. Nothing records why they went: remove again what should "
            "stay removed, before you start the server"
        )
    if no_admin:
        db = ("--db-path", target)
        assign = nova_command("nova server assign-role", gap("name"), "admin", options=[db])
        owner = ("--owner", gap("name"))
        role = ("--roles", "admin")
        create = nova_command("nova server api-key create", options=[owner, role, db])
        parts.append(
            "WARNING: every subject with the admin role is de-provisioned. Without OIDC, make "
            f"another person admin: `{assign}`, then `{create}`"
        )
    if foreign:
        parts.append(
            f"{bounded_names(foreign)} shares no record with the restored registry, so it is "
            "taken for another deployment's: its SCIM users were not compared"
        )
    if unread:
        parts.append(
            f"WARNING: not all of {bounded_names(unread)} could be read, so a key, token or "
            "user removed only there may work again: revoke it again"
        )
    if not parts:
        return None
    return RestoreStepResult(name=STEP, ok=not failed, detail="; ".join(parts))
