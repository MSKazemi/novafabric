"""Keep access that was removed since a backup set was taken removed after ``nova restore``.

A server keeps its API keys, offline-token revocations, SCIM users, service accounts and
webhooks in ``registry.db``, which a restore replaces with the set's older copy. Without
this step a revoked key works again.

What a registry records as removed is carried into the restored one from every registry the
restore can see. This only ever takes access away. A role, a membership or a webhook that
was removed leaves no record: those that the replaced registry no longer had are named, and
left for the operator, because an absence can also come from a damaged or foreign registry.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Optional

from novafabric._oneline import printable
from novafabric._sqlite_util import read_database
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
)

#: Removed by deleting the row: table -> (what to call it, the columns that name one).
_BY_ABSENCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "role_assignments": ("role assignment", ("subject", "role")),
    "memberships": ("membership", ("principal", "scope_type", "scope_id", "role")),
    "webhooks": ("webhook", ("hook_id",)),
}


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
        return read_database(path, look)
    except (sqlite3.Error, OSError):
        return {}, False


def _text(row: _Row, *columns: str) -> Optional[tuple[str, ...]]:
    """The values of *columns* when each is a non-empty string, else None."""
    values = tuple(row.get(column) for column in columns)
    if all(isinstance(value, str) and value for value in values):
        return tuple(str(value) for value in values)
    return None


def _earlier(first: object, second: object) -> bool:
    """Whether time *first* is before *second*; True when that cannot be told."""
    try:
        return datetime.fromisoformat(str(first).replace("Z", "+00:00")) < datetime.fromisoformat(
            str(second).replace("Z", "+00:00")
        )
    except (ValueError, TypeError):
        return True


def _revoke_keys(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    from novafabric.server.api_keys import _ensure_schema  # noqa: PLC0415

    _ensure_schema(conn)  # an older set lacks the rotation columns
    for row in rows:
        if revoked := _text(row, "revoked_at", "key_id"):
            done["API key(s) revoked"] += conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                revoked,
            ).rowcount
        if rotated := _text(row, "rotated_to", "rotate_expires_at", "key_id"):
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


def _changed_since(
    conn: sqlite3.Connection, table: str, key: str, value: str, column: str, stamp: object
) -> bool:
    """Whether the restored row of *table* is older than a change made at *stamp*."""
    row = conn.execute(
        f"SELECT {column} FROM {table} WHERE {key} = ?",  # noqa: S608
        (value,),
    ).fetchone()
    return row is not None and _earlier(row[0], stamp)


def _deactivate_users(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    # A user can be reactivated, so only a change newer than the set's row counts.
    for row in rows:
        key = _text(row, "id")
        stamp = row.get("last_modified")
        if key is None or row.get("active") != 0:
            continue
        if _changed_since(conn, "scim_users", "id", key[0], "last_modified", stamp):
            done["SCIM user(s) deactivated"] += conn.execute(
                "UPDATE scim_users SET active = 0, last_modified = ? WHERE id = ? AND active != 0",
                (str(stamp), key[0]),
            ).rowcount


def _delete_users(
    conn: sqlite3.Connection, rows: list[_Row], done: Counter[str], *, set_taken_at: str
) -> None:
    from novafabric.server.scim_store import _DDL, _add_tombstone_external_id  # noqa: PLC0415

    conn.executescript(_DDL)
    _add_tombstone_external_id(conn)  # a set of an earlier release lacks the column
    has_users = "scim_users" in _tables_of(conn)
    for row in rows:
        key = _text(row, "user_name", "user_id", "deleted_at")
        if key is None or _earlier(key[2], set_taken_at):
            continue  # the set already reflects it
        user_name, user_id, deleted_at = key
        if has_users:
            again = conn.execute(
                "SELECT created FROM scim_users WHERE user_name = ? AND id != ?",
                (user_name, user_id),
            ).fetchone()
            if again is not None and not _earlier(again[0], deleted_at):
                continue  # created again since: the name is in use
            conn.execute("DELETE FROM scim_users WHERE id = ?", (user_id,))
        done["deleted SCIM user(s) blocked"] += conn.execute(
            "INSERT OR IGNORE INTO scim_user_tombstones"
            " (user_name, user_id, deleted_at, external_id) VALUES (?, ?, ?, ?)",
            (user_name, user_id, deleted_at, row.get("external_id")),
        ).rowcount


def _disable_webhooks(conn: sqlite3.Connection, rows: list[_Row], done: Counter[str]) -> None:
    for row in rows:
        key = _text(row, "hook_id")
        stamp = row.get("updated_at")
        if key is None or not row.get("disabled"):
            continue
        if _changed_since(conn, "webhooks", "hook_id", key[0], "updated_at", stamp):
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
) -> None:
    """Carry the removals of one registry. A table that fails stops no other one."""
    present = _tables_of(conn)
    # (table the source records it in, table of the restored registry it needs, how)
    steps: tuple[tuple[str, Optional[str], Callable[..., None]], ...] = (
        ("api_keys", "api_keys", _revoke_keys),
        ("offline_token_revocations", None, _revoke_tokens),
        ("token_audit", "token_audit", _mark_tokens),
        ("service_accounts", "service_accounts", _disable_accounts),
        ("scim_users", "scim_users", _deactivate_users),
        ("scim_user_tombstones", None, partial(_delete_users, set_taken_at=set_taken_at)),
        ("webhooks", "webhooks", _disable_webhooks),
    )
    for table, needs, step in steps:
        if not source.get(table) or (needs is not None and needs not in present):
            continue
        try:
            step(conn, source[table], done)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - reported, and the other tables still go on
            conn.rollback()
            failed[table] = type(exc).__name__


def _returned(conn: sqlite3.Connection, current: _Tables) -> Iterator[str]:
    """What the restored registry holds again that the replaced one no longer had."""
    present = _tables_of(conn)
    for table, (what, columns) in _BY_ABSENCE.items():
        if table not in current or table not in present:
            continue
        kept = {_text(row, *columns) for row in current[table]}
        back = [
            " ".join(str(value) for value in values)
            for values in conn.execute(f"SELECT {', '.join(columns)} FROM {table}")  # noqa: S608
            if _text(dict(zip(columns, values)), *columns) not in kept
        ]
        if back:
            yield f"{len(back)} {what}(s) ({printable(bounded_names(sorted(back)))})"


def replay_removed_access(
    target: Path, sources: Sequence[Path], *, current: Optional[Path], set_taken_at: str
) -> Optional[RestoreStepResult]:
    """Carry the removals that *sources* record into the restored registry at *target*.

    *current* is the source that the restored registry replaces: what it no longer had is
    named. Returns None when there is nothing to say.
    """
    if not sources or not target.is_file():
        return None
    done: Counter[str] = Counter()
    failed: dict[str, str] = {}
    unread: list[str] = []
    returned: list[str] = []
    try:
        with contextlib.closing(sqlite3.connect(target)) as conn:
            conn.row_factory = sqlite3.Row  # the stores' schema upgrades read by name
            conn.text_factory = text_or_bytes
            for path in sources:
                found, whole = _read(path)
                if not whole:
                    unread.append(str(path))
                _apply(conn, found, done, failed, set_taken_at=set_taken_at)
                if path == current:
                    returned = list(_returned(conn, found))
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
            f"WARNING: back again, though the replaced registry no longer had them: "
            f"{'; '.join(returned)}. Nothing records why they went: remove again what should "
            "stay removed, before you start the server"
        )
    if unread:
        parts.append(
            f"WARNING: not all of {bounded_names(unread)} could be read, so a key, token or "
            "user removed only there may work again: revoke it again"
        )
    if not parts:
        return None
    return RestoreStepResult(name=STEP, ok=not failed, detail="; ".join(parts))
