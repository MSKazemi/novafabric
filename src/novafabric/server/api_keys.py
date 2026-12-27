"""First-class API keys for the NovaFabric server (ADR-0193 Track 1, experimental).

Key string: ``nvfk_<key_id>_<secret>`` — a fixed recognizable prefix, an
8-character public ``key_id`` for identification in logs and listings, and a
high-entropy secret (``secrets.token_urlsafe(32)``).

Hash-only storage: the store keeps ``sha256(secret)`` (hex) and compares in
constant time via ``hmac.compare_digest``. The full key material is returned
exactly once by :func:`create_key` and is unrecoverable thereafter.

Schema (same registry SQLite DB the ``role_assignments`` /
``token_audit``-style server stores use):

    CREATE TABLE IF NOT EXISTS api_keys (
        key_id        TEXT PRIMARY KEY,
        secret_sha256 TEXT NOT NULL,
        owner         TEXT NOT NULL,
        roles         TEXT NOT NULL,   -- JSON array (reader/writer/admin/auditor)
        workspace     TEXT,            -- optional ADR-0178 workspace scope
        expires_at    TEXT,            -- optional ISO-8601 expiry
        created_at    TEXT NOT NULL,
        revoked_at    TEXT             -- set on revoke; NULL while active
    )

Every create/revoke/rotate appends to the hash-chained audit log
(:class:`novafabric.audit.AuditLog`) with the ``key_id`` and actor — never
secret material or hashes (ADR-0193 D5).

Slice 2 (ADR-0193) adds: ``rotate_key`` (successor with identical bindings +
bounded overlap window, then predecessor auto-revokes at verify time), coarse
``last_used_at`` tracking (at most one write per configurable interval), and
the columns ``last_used_at`` / ``rotated_to`` / ``rotate_expires_at`` (added
in-place to pre-slice-2 databases). The ``/v0/api-keys`` REST resource lives in
``server/routes/api_keys.py``. See ``the private design/spec/api-keys-v0.md``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from novafabric._sqlite_util import add_column_if_missing
from novafabric._stored_record import StoredRecordError, reading_stored_record, stored_json
from novafabric.serve import audit as serve_audit

if TYPE_CHECKING:
    # Annotation only. novafabric.server.auth imports PyJWT, which ships with the
    # `server` extra; verify_key imports it at call time, so listing and counting
    # keys (the dashboard's Admin view) also work on a `novafabric[serve]` install.
    from novafabric.server.auth import AuthContext

logger = logging.getLogger(__name__)

KEY_PREFIX = "nvfk_"
_KEY_ID_LEN = 8  # token_urlsafe(6) → exactly 8 urlsafe chars
_SECRET_BYTES = 32  # token_urlsafe(32) → 43 urlsafe chars

VALID_ROLES = frozenset({"reader", "writer", "admin", "auditor"})

# ADR-0193 D3/D4 — bounded, configurable via env; overridable per call for
# tests. The rotate overlap window is the period during which BOTH the
# predecessor and its successor verify; last-used tracking is deliberately
# coarse (at most one write per interval per key), so verification stays
# read-mostly on the hot path.
ROTATE_OVERLAP_ENV = "NOVA_API_KEY_ROTATE_OVERLAP_S"
LASTUSED_INTERVAL_ENV = "NOVA_API_KEY_LASTUSED_INTERVAL_S"
_DEFAULT_ROTATE_OVERLAP_S = 86_400  # 24h — a full day for agents to swap
#: 100 years. The end of the window must be a date, and those stop at the year 9999.
MAX_ROTATE_OVERLAP_S = 100 * 365 * 86_400
_DEFAULT_LASTUSED_INTERVAL_S = 86_400  # daily

# Fresh DBs get the full slice-2 column set; deployed pre-slice-2 DBs are
# migrated in place by _ensure_schema (additive ALTER TABLE ADD COLUMN).
_DDL = """
CREATE TABLE IF NOT EXISTS api_keys (
    key_id            TEXT PRIMARY KEY,
    secret_sha256     TEXT NOT NULL,
    owner             TEXT NOT NULL,
    roles             TEXT NOT NULL,
    workspace         TEXT,
    expires_at        TEXT,
    created_at        TEXT NOT NULL,
    revoked_at        TEXT,
    last_used_at      TEXT,
    rotated_to        TEXT,
    rotate_expires_at TEXT
)
"""

# Additive columns introduced by slice 2 (name → column type).
_SLICE2_COLUMNS = {
    "last_used_at": "TEXT",
    "rotated_to": "TEXT",
    "rotate_expires_at": "TEXT",
}

_LIST_COLUMNS = (
    "key_id, owner, roles, workspace, expires_at, created_at, revoked_at, "
    "last_used_at, rotated_to, rotate_expires_at"
)


class InvalidRoleError(ValueError):
    """Raised when a requested role set is empty or outside the RBAC vocabulary."""


class BlankWorkspaceError(ValueError):
    """Raised when a key would be created with a workspace name that is empty."""


class UnknownKeyError(KeyError):
    """Raised when a ``key_id`` is not present in the store."""


class RotateOverlapError(ValueError):
    """The overlap window is not a whole number of seconds up to ``MAX_ROTATE_OVERLAP_S``."""


class RevokedKeyError(ValueError):
    """Raised when a lifecycle op (e.g. rotate) targets an already-revoked key."""


class ExpiredKeyError(RevokedKeyError):
    """A key past its ``expires_at``: a successor would inherit it and never verify.

    A ``RevokedKeyError`` because it is refused the same way: the key is no longer live.
    """


# ---------------------------------------------------------------------------
# Storage helpers (rbac_store conventions: registry DB, per-call connection)
# ---------------------------------------------------------------------------


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the table if absent and add any missing slice-2 columns.

    Additive, idempotent migration: deployed pre-slice-2 databases carry the
    original eight columns; each new column is appended with ``ALTER TABLE ADD
    COLUMN`` only when not already present.
    """
    conn.execute(_DDL)
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(api_keys)")}
    for name, col_type in _SLICE2_COLUMNS.items():
        if name not in existing:
            add_column_if_missing(conn, "api_keys", name, col_type)
    conn.commit()


def _text_or_bytes(raw: bytes) -> str | bytes:
    """The text of a column; the bytes themselves when they are not UTF-8.

    By default sqlite3 refuses the whole row then, which looks like a store that is down.
    Text is never written as bytes, so a column that reads as bytes is a damaged one.
    """
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return raw


def _require_text(key_id: object, row: sqlite3.Row) -> None:
    """Raise :class:`StoredRecordError` when a column of *row* is not UTF-8 text."""
    with reading_stored_record("a stored API key", key_id):
        for column in row.keys():  # noqa: SIM118 -- a Row iterates over its values
            if isinstance(row[column], bytes):
                raise ValueError(f"the stored {column} is not UTF-8 text")


def _get_conn(db_path: Path | None, *, read: bool = False) -> sqlite3.Connection:
    from novafabric.registry.store import get_connection, get_db_path, get_read_connection

    resolved = db_path or get_db_path()
    conn = get_read_connection(resolved) if read else get_connection(resolved)
    conn.row_factory = sqlite3.Row
    conn.text_factory = _text_or_bytes
    _ensure_schema(conn)
    return conn


def rotate_overlap_from_env() -> int:
    """How long a rotated key stays valid, from :data:`ROTATE_OVERLAP_ENV`.

    A bad value is refused, not replaced by the 24 h default: an operator who meant
    ``5m`` would otherwise leave the old key valid for a day.

    Raises:
        RotateOverlapError: the value is not a whole number from 0 to
            :data:`MAX_ROTATE_OVERLAP_S`.
    """
    raw = os.environ.get(ROTATE_OVERLAP_ENV, "").strip()
    if not raw:
        return _DEFAULT_ROTATE_OVERLAP_S
    # The length first: ``int`` itself refuses a few thousand digits.
    usable = raw.isascii() and raw.isdigit() and len(raw) <= 20
    if not usable or int(raw) > MAX_ROTATE_OVERLAP_S:
        shown = raw if len(raw) <= 40 else f"{raw[:40]}..."
        raise RotateOverlapError(
            f"{ROTATE_OVERLAP_ENV} must be a whole number of seconds from 0 to "
            f"{MAX_ROTATE_OVERLAP_S} (100 years), got {shown!r}"
        )
    return int(raw)


def _rotate_overlap_seconds(override: int | None) -> int:
    if override is None:
        return rotate_overlap_from_env()
    if override > MAX_ROTATE_OVERLAP_S:
        raise RotateOverlapError(
            f"the overlap must be at most {MAX_ROTATE_OVERLAP_S} seconds (100 years)"
        )
    return max(0, override)


def _lastused_interval_seconds(override: int | None) -> int:
    if override is not None:
        return max(0, override)
    raw = os.environ.get(LASTUSED_INTERVAL_ENV)
    if raw is None:
        return _DEFAULT_LASTUSED_INTERVAL_S
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_LASTUSED_INTERVAL_S


def _stored_time(text: Any) -> datetime:
    """The time a row holds. ValueError or TypeError unless it is one with a time zone.

    Without a zone it cannot be compared with the present, so it is as unreadable as a word.
    """
    time = datetime.fromisoformat(text)
    if time.tzinfo is None:
        raise ValueError("the stored time has no time zone")
    return time


def key_status(row: dict[str, Any], *, now: datetime | None = None) -> str:
    """Derive a coarse lifecycle status from a metadata row (never a secret).

    Returns one of ``active`` / ``revoked`` / ``expired``. A rotated
    predecessor whose overlap window has elapsed is reported as ``revoked``
    (ADR-0193 D3: the window expiry is an auto-revoke).
    """
    now = now or datetime.now(timezone.utc)
    if row.get("revoked_at"):
        return "revoked"
    with reading_stored_record("a stored API key", row.get("key_id")):
        rotate_expires_at = row.get("rotate_expires_at")
        if rotate_expires_at is not None and now >= _stored_time(rotate_expires_at):
            return "revoked"
        expires_at = row.get("expires_at")
        if expires_at is not None and now >= _stored_time(expires_at):
            return "expired"
    return "active"


def _audit(
    event_type_value: str,
    actor: str,
    key_id: str,
    details: dict[str, Any],
    audit_log_path: Path | None,
) -> None:
    """Append one lifecycle entry to the hash-chained audit log (ADR-0193 D5).

    ``details`` must never contain secret material or hashes — callers pass
    only key metadata (owner, roles, scope, expiry).
    """
    from novafabric.audit import AuditEventType, AuditLog, _paths

    path = audit_log_path or _paths.resolve_audit_log_path()
    try:
        AuditLog(path).append(
            event_type=AuditEventType(event_type_value),
            actor=actor,
            resource_id=key_id,
            details=details,
        )
    except Exception as exc:
        # A server route answers for the change it already made; anyone else gets the error.
        if not serve_audit.note_lost(event_type_value, exc):
            raise


# ---------------------------------------------------------------------------
# Key format
# ---------------------------------------------------------------------------


def _generate_key_id() -> str:
    """A ``key_id`` that is safe to type as a CLI argument.

    ``secrets.token_urlsafe`` draws from ``A-Za-z0-9-_``, so **1 in 65 ids
    (1.54%, measured) began with a hyphen** — and every CLI command takes the
    key_id as a positional argument, so Click parsed those as an option::

        $ nova server api-key rotate -Jabc123
        Error: No such option: -J

    That made ~1.5% of issued keys unmanageable from the CLI: they could not be
    rotated or revoked without knowing the obscure ``--`` escape. It also
    surfaced as a rare, misattributed test flake that survived several
    investigations, because it only appeared when the random id happened to
    start with a hyphen.

    Re-drawing until the first character is alphanumeric keeps the full
    alphabet everywhere except position 0. That is marginally stricter than
    required — it also rejects a leading ``_``, which Click parses fine — but
    "first character is alphanumeric" is a rule that stays obviously correct if
    the CLI framework ever changes, and the cost is one extra draw ~3% of the
    time. Entropy is effectively unchanged: 48 bits minus log2(64/62), i.e.
    **~47.95 bits**. ``parse_key`` is unaffected: it splits positionally, at a
    fixed offset, not by alphabet.

    Pre-existing keys with a leading hyphen keep working — for those, pass the
    id after a ``--`` separator placed last, e.g.
    ``nova server api-key rotate --db-path k.db -- -Jabc123``.
    """
    while True:
        key_id = secrets.token_urlsafe(6)
        if key_id[:1].isalnum():
            return key_id


def parse_key(key: str) -> tuple[str, str] | None:
    """Split a full key string into ``(key_id, secret)``; None if malformed.

    Parsing is positional (``nvfk_`` + 8 chars + ``_`` + secret) because the
    urlsafe alphabet means the ``key_id`` itself may contain ``_``.
    """
    prefix_end = len(KEY_PREFIX)
    sep_index = prefix_end + _KEY_ID_LEN
    if not key.startswith(KEY_PREFIX) or len(key) <= sep_index + 1:
        return None
    if key[sep_index] != "_":
        return None
    key_id = key[prefix_end:sep_index]
    secret = key[sep_index + 1 :]
    if not key_id or not secret:
        return None
    return key_id, secret


def _validate_roles(roles: list[str]) -> list[str]:
    if not roles:
        raise InvalidRoleError("at least one role is required")
    unknown = sorted(set(roles) - VALID_ROLES)
    if unknown:
        valid = ", ".join(sorted(VALID_ROLES))
        raise InvalidRoleError(f"unknown role(s) {unknown}; choose from: {valid}")
    # De-duplicate, preserve deterministic order.
    return sorted(set(roles))


# ---------------------------------------------------------------------------
# Lifecycle: create / verify / list / revoke / rotate
# ---------------------------------------------------------------------------


def _new_secret() -> tuple[str, str]:
    """Return ``(secret, sha256_hex)`` for a fresh high-entropy key secret."""
    secret = secrets.token_urlsafe(_SECRET_BYTES)
    return secret, hashlib.sha256(secret.encode()).hexdigest()


def _insert_key(
    conn: sqlite3.Connection,
    *,
    digest: str,
    owner: str,
    roles_json: str,
    workspace: str | None,
    expires_at: str | None,
    created_at: str,
) -> str:
    """Insert a new key row (collision-retried) and return its ``key_id``.

    The caller commits: a successor row must not outlive a rotation that failed.
    """
    # token_urlsafe(6) yields exactly 8 chars; retry on the (negligible)
    # chance of a key_id collision — bounded, never unbounded.
    for _ in range(5):
        key_id = _generate_key_id()
        try:
            conn.execute(
                """
                INSERT INTO api_keys
                    (key_id, secret_sha256, owner, roles, workspace,
                     expires_at, created_at, revoked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (key_id, digest, owner, roles_json, workspace, expires_at, created_at),
            )
            return key_id
        except sqlite3.IntegrityError:  # pragma: no cover — 48-bit collision
            continue
    raise RuntimeError("could not allocate a unique api-key id")  # pragma: no cover


def create_key(
    owner: str,
    roles: list[str],
    *,
    actor: str,
    workspace: str | None = None,
    expires_in_days: int | None = None,
    db_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    """Create an API key. Returns ``(full_key, record)``.

    The full key string is returned ONCE here and never stored — only the
    sha256 of the secret is persisted. ``record`` is the secret-free metadata
    row (as :func:`list_keys` would return it).

    Raises :class:`BlankWorkspaceError` for a *workspace* with an empty name, as an unset
    variable gives. One that does not exist is taken: it may be created later.
    """
    role_list = _validate_roles(roles)
    if workspace is not None and not workspace.strip():
        raise BlankWorkspaceError(
            "the workspace name is empty: name a workspace, or leave it out for a key "
            "without one"
        )
    now = datetime.now(timezone.utc)
    expires_at: str | None = None
    if expires_in_days is not None:
        expires_at = (now + timedelta(days=expires_in_days)).isoformat()

    secret, digest = _new_secret()

    conn = _get_conn(db_path)
    try:
        key_id = _insert_key(
            conn,
            digest=digest,
            owner=owner,
            roles_json=json.dumps(role_list),
            workspace=workspace,
            expires_at=expires_at,
            created_at=now.isoformat(),
        )
        conn.commit()
    finally:
        conn.close()

    _audit(
        "api_key.create",
        actor,
        key_id,
        {
            "owner": owner,
            "roles": role_list,
            "workspace": workspace,
            "expires_at": expires_at,
        },
        audit_log_path,
    )
    logger.info("Created API key %s for %s (roles=%s)", key_id, owner, role_list)

    record: dict[str, Any] = {
        "key_id": key_id,
        "owner": owner,
        "roles": role_list,
        "workspace": workspace,
        "expires_at": expires_at,
        "created_at": now.isoformat(),
        "revoked_at": None,
    }
    return f"{KEY_PREFIX}{key_id}_{secret}", record


def _maybe_touch_last_used(
    conn: sqlite3.Connection,
    key_id: str,
    stored_last_used: str | None,
    now: datetime,
    interval_seconds: int,
) -> None:
    """Coarsely update ``last_used_at`` at most once per interval (ADR-0193 D4).

    A no-op inside the interval keeps verification read-mostly on the hot path. The
    time is informational, so a registry that takes no write (a full or read-only
    volume, a long lock) must not refuse a valid key: reads would stop with it. Nor does
    it wait for a lock: keys are checked on the event loop, where a wait holds up every
    request and ``/livez``. The next request tries again.
    """
    if stored_last_used is not None:
        try:
            last = _stored_time(stored_last_used)
        except (ValueError, TypeError):
            last = None  # it only informs: replaced below, and the key stays valid
        if last is not None and (now - last).total_seconds() < interval_seconds:
            return
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        conn.execute(
            "UPDATE api_keys SET last_used_at = ? WHERE key_id = ?",
            (now.isoformat(), key_id),
        )
        conn.commit()
    except sqlite3.OperationalError as exc:
        conn.rollback()
        # Not a warning: it would repeat at every request, and /readyz reports the volume.
        logger.debug("last_used_at not updated: %s", exc)


def _stored_roles(key_id: str, text: Any) -> list[str]:
    """The roles a row holds. Raises :class:`StoredRecordError` unless a JSON list of strings.

    ``list()`` of another type would invent roles: the names of an object's members.
    """
    with reading_stored_record("a stored API key", key_id):
        roles: list[str] = stored_json(text, list)
        if not all(isinstance(role, str) for role in roles):
            raise TypeError("expected a list of role names")
    return roles


def verify_key(
    key: str,
    *,
    db_path: Path | None = None,
    lastused_interval_seconds: int | None = None,
) -> AuthContext | None:
    """Resolve a full key string to its principal + roles, or None.

    None (never an exception) for: malformed keys, unknown key_ids, secret
    mismatch, revoked keys, expired keys, rotated predecessors whose
    overlap window has elapsed (ADR-0193 D3), and keys whose stored roles are
    not a list of strings, whose stored end is not a time with a zone or whose owner or
    workspace is not UTF-8 text. The secret comparison is
    constant-time (``hmac.compare_digest`` over sha256 hex digests).

    On success, ``last_used_at`` is refreshed at most once per
    ``lastused_interval_seconds`` (default: ``NOVA_API_KEY_LASTUSED_INTERVAL_S``
    → daily), so a busy key does not incur a write per request (ADR-0193 D4).
    """
    parsed = parse_key(key)
    if parsed is None:
        return None
    key_id, secret = parsed

    conn = _get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT key_id, secret_sha256, owner, roles, workspace, expires_at, "
            "revoked_at, last_used_at, rotate_expires_at "
            "FROM api_keys WHERE key_id = ?",
            (key_id,),
        ).fetchone()

        presented = hashlib.sha256(secret.encode()).hexdigest()
        if row is None:
            # Equalize work for unknown key_ids; the result is always a reject.
            hmac.compare_digest(presented, presented)
            return None
        # As bytes: compare_digest raises on text that is not ASCII, which a damaged row can hold.
        if not hmac.compare_digest(presented.encode(), str(row["secret_sha256"]).encode()):
            return None
        if row["revoked_at"] is not None:
            return None
        # Logged from the row: the public id as stored, not a piece of the presented text.
        stored_id = row["key_id"]
        now = datetime.now(timezone.utc)
        # The second is a rotated predecessor's: valid only until the overlap window elapses.
        for column in ("expires_at", "rotate_expires_at"):
            try:
                if row[column] is not None and now >= _stored_time(row[column]):
                    return None
            except (ValueError, TypeError):
                logger.warning(
                    "API key %s refused: its stored %s cannot be read", stored_id, column
                )
                return None

        for column in ("owner", "workspace", "roles"):
            if isinstance(row[column], bytes):
                logger.warning("API key %s refused: its stored %s is not text", stored_id, column)
                return None
        try:
            roles = _stored_roles(key_id, row["roles"])
        except StoredRecordError:
            logger.warning("API key %s refused: its stored roles cannot be read", stored_id)
            return None

        _maybe_touch_last_used(
            conn,
            key_id,
            row["last_used_at"],
            now,
            _lastused_interval_seconds(lastused_interval_seconds),
        )
        from novafabric.server.auth import AuthContext  # noqa: PLC0415 — see the TYPE_CHECKING import

        # ADR-0208: surface the key's workspace binding as attribution
        # context (metering consumes it; it is still not enforced).
        return AuthContext(
            subject=row["owner"],
            roles=roles,
            workspace=row["workspace"],
            inherits_subject_roles=False,  # the key's roles are its whole grant
        )
    finally:
        conn.close()


def list_keys(
    *, db_path: Path | None = None, limit: int | None = None, workspace: str | None = None
) -> list[dict[str, Any]]:
    """Return key metadata rows — never secrets, never hashes.

    ``limit`` (optional, additive) bounds the read at the SQL layer
    (ADR-0199); ``None`` keeps the historical return-everything behavior.
    ``workspace`` keeps the keys of that workspace only, before the limit.
    """
    conn = _get_conn(db_path, read=True)
    try:
        rows = conn.execute(
            f"SELECT {_LIST_COLUMNS} FROM api_keys WHERE ? IS NULL OR workspace = ?"
            " ORDER BY created_at LIMIT ?",
            (workspace, workspace, -1 if limit is None else int(limit)),
        ).fetchall()
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        _require_text(row["key_id"], row)
        d = dict(row)
        d["roles"] = _stored_roles(d["key_id"], d["roles"])
        out.append(d)
    return out


def key_workspace(key_id: str, *, db_path: Path | None = None) -> str | None:
    """The workspace *key_id* is bound to. Raises :class:`UnknownKeyError` if absent.

    Reads nothing else, so a damaged row blocks no action on a key: revoking one must work
    whatever its row, or another one, holds.
    """
    conn = _get_conn(db_path, read=True)
    try:
        row = conn.execute(
            "SELECT workspace FROM api_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise UnknownKeyError(f"API key '{key_id}' not found")
    workspace: str | bytes | None = row["workspace"]
    if isinstance(workspace, bytes):  # shown escaped, so it is no workspace a caller is bound to
        return workspace.decode(errors="backslashreplace")
    return workspace


def count_keys(*, db_path: Path | None = None) -> int:
    """Return the total number of API keys in the store (any status)."""
    conn = _get_conn(db_path, read=True)
    try:
        row = conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()
        return int(row[0])
    finally:
        conn.close()


def revoke_key(
    key_id: str,
    *,
    actor: str,
    db_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> None:
    """Revoke *key_id* immediately. Raises :class:`UnknownKeyError` if absent.

    Verification is a DB lookup, so revocation takes effect on the next
    request — no token-style propagation gap (ADR-0193 D3).
    """
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn(db_path)
    try:
        cur = conn.execute(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, ?) "
            "WHERE key_id = ?",
            (now, key_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise UnknownKeyError(f"API key '{key_id}' not found")
    finally:
        conn.close()

    _audit("api_key.revoke", actor, key_id, {}, audit_log_path)
    logger.info("Revoked API key %s", key_id)


def undo_rotation(
    key_id: str,
    successor_id: str,
    *,
    actor: str,
    db_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> None:
    """Revoke *successor_id* and give *key_id* back its state from before the rotation.

    For a rotation whose successor was never handed out. In one transaction: the old key
    must not be left expiring for a successor that nobody holds.
    """
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn(db_path)
    try:
        conn.execute(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, ?) WHERE key_id = ?",
            (now, successor_id),
        )
        conn.execute(
            "UPDATE api_keys SET rotated_to = NULL, rotate_expires_at = NULL "
            "WHERE key_id = ? AND rotated_to = ?",
            (key_id, successor_id),
        )
        conn.commit()
    finally:
        conn.close()

    _audit("api_key.revoke", actor, successor_id, {"rotation_undone": key_id}, audit_log_path)
    logger.info("Undid the rotation of API key %s", key_id)


def _already_rotated(key_id: str, successor_id: str | None) -> str:
    target = f" to '{successor_id}'" if successor_id else ""
    return (
        f"API key '{key_id}' was already rotated{target}; rotate the successor "
        "instead (review server-06)"
    )


def rotate_key(
    key_id: str,
    *,
    actor: str,
    overlap_seconds: int | None = None,
    db_path: Path | None = None,
    audit_log_path: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    """Rotate *key_id*: mint a successor with identical bindings (ADR-0193 D3).

    Returns ``(successor_full_key, successor_record)`` — the successor key is
    returned ONCE. Both predecessor and successor verify during the bounded
    ``overlap_seconds`` window (default: ``NOVA_API_KEY_ROTATE_OVERLAP_S`` →
    24h); after it elapses the predecessor is auto-revoked at verify time (no
    background job). Raises :class:`UnknownKeyError` if the predecessor is
    absent, :class:`~novafabric._stored_record.StoredRecordError` if its row cannot be
    read, :class:`ExpiredKeyError` if it has expired, and :class:`RevokedKeyError` if it
    is already revoked or already rotated: a key rotates once, so a retried rotation can
    neither extend the predecessor's window nor orphan a still-valid successor. Raises
    :class:`RotateOverlapError`, before anything is written, when the window is
    over :data:`MAX_ROTATE_OVERLAP_S` or the one in the environment is not usable.
    """
    overlap = _rotate_overlap_seconds(overlap_seconds)
    now = datetime.now(timezone.utc)
    rotate_expires_at = (now + timedelta(seconds=overlap)).isoformat()
    secret, digest = _new_secret()

    conn = _get_conn(db_path)
    try:
        pred = conn.execute(
            "SELECT owner, roles, workspace, expires_at, revoked_at, rotated_to "
            "FROM api_keys WHERE key_id = ?",
            (key_id,),
        ).fetchone()
        if pred is None:
            raise UnknownKeyError(f"API key '{key_id}' not found")
        _require_text(key_id, pred)
        if pred["revoked_at"] is not None:
            raise RevokedKeyError(f"API key '{key_id}' is revoked; cannot rotate")
        if pred["rotated_to"] is not None:
            raise RevokedKeyError(_already_rotated(key_id, pred["rotated_to"]))
        # Read before anything is written: the successor would copy the damage, and
        # its secret would be lost with the error.
        role_list = _stored_roles(key_id, pred["roles"])
        with reading_stored_record("a stored API key", key_id):
            ends = None if pred["expires_at"] is None else _stored_time(pred["expires_at"])
        # Outside the block above, which reports a ValueError as a damaged record.
        if ends is not None and now >= ends:
            raise ExpiredKeyError(
                f"API key '{key_id}' expired at {pred['expires_at']}; a successor would "
                "inherit that date. Create a new key instead."
            )

        successor_id = _insert_key(
            conn,
            digest=digest,
            owner=pred["owner"],
            roles_json=pred["roles"],
            workspace=pred["workspace"],
            expires_at=pred["expires_at"],
            created_at=now.isoformat(),
        )
        claimed = conn.execute(
            "UPDATE api_keys SET rotated_to = ?, rotate_expires_at = ? "
            "WHERE key_id = ? AND rotated_to IS NULL AND revoked_at IS NULL",
            (successor_id, rotate_expires_at, key_id),
        )
        if claimed.rowcount != 1:  # a concurrent rotate or revoke won
            conn.rollback()
            raise RevokedKeyError(_already_rotated(key_id, None))
        conn.commit()
        record: dict[str, Any] = {
            "key_id": successor_id,
            "owner": pred["owner"],
            "roles": role_list,
            "workspace": pred["workspace"],
            "expires_at": pred["expires_at"],
            "created_at": now.isoformat(),
            "revoked_at": None,
        }
    finally:
        conn.close()

    # Successor is a first-class created key; predecessor records the rotation.
    _audit(
        "api_key.create",
        actor,
        successor_id,
        {
            "owner": record["owner"],
            "roles": role_list,
            "workspace": record["workspace"],
            "expires_at": record["expires_at"],
            "rotated_from": key_id,
        },
        audit_log_path,
    )
    _audit(
        "api_key.rotate",
        actor,
        key_id,
        {"rotated_to": successor_id, "rotate_expires_at": rotate_expires_at},
        audit_log_path,
    )
    logger.info(
        "Rotated API key %s → %s (overlap %ds)", key_id, successor_id, overlap
    )

    record["rotate_overlap_seconds"] = overlap
    record["rotate_expires_at"] = rotate_expires_at
    return f"{KEY_PREFIX}{successor_id}_{secret}", record
