# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""DEK store: per-subject AES-256-GCM key lifecycle for GDPR Art.17 erasure.

Status — experimental (ADR-0314). Capture encrypts PII under these DEKs only for
``nova capture --pii-subject <id>`` (:mod:`novafabric.pii.capture_stage`); the
erasure bullet below holds for that PII and for no other capsule content.

Design per ADR-0069:
- One AES-256-GCM DEK per data subject, generated at first PII detection.
- DEKs are stored in a dedicated SQLite database (dek.db) outside the capsule store.
- Erasure destroys the DEK (overwrite with os.urandom(32), then DELETE) so ciphertext
  in capsule records becomes permanently unrecoverable without touching WORM storage
  (experimental: for PII captured with --pii-subject, ADR-0314).
- Art.17(3)(b) retention window: erasure within the configured retention period produces
  an ErasureDeferredReceipt rather than an ErasureReceipt. The period runs from the newest
  capsule that uses the key, and in doubt it has not passed (:mod:`novafabric.pii.dek.window`).

Security:
- No plaintext DEK is ever logged or returned to the caller beyond the initial creation.
- SQLite write serialisation prevents concurrent corruption.
- The dek.db file must be protected with filesystem permissions (0600).
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import stat
import threading
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, ExitStack, closing, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from novafabric import _paths as _nf_paths
from novafabric._safe_path import file_is_there
from novafabric._sqlite_snapshot import CopyLimit, read_without_writing
from novafabric._sqlite_util import (
    ensure_wal,
    read_database,
    refuse_database_in_sealed_capsule,
)
from novafabric._stored_record import StoredRecordError, reading_stored_record, text_or_bytes
from novafabric.pii._private_sqlite import prepare_private_database
from novafabric.registry.read_only import open_in_use

if TYPE_CHECKING:
    from novafabric.pii.dek import window
    from novafabric.pii.dek.row_copies import RowCopies
    from novafabric.pii.dek.window import Deferral

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def _subject_hash_prefix(subject_id: str) -> str:
    """First 12 hex chars of SHA-256(subject_id) — the only form allowed in logs.

    Normative privacy rule (ADR-0210 D1, same posture as ``nova pii status``):
    structured logs never carry the raw subject id.
    """
    return hashlib.sha256(subject_id.encode("utf-8")).hexdigest()[:12]

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class DataSubjectDEK(BaseModel):
    """A per-subject AES-256-GCM Data Encryption Key record."""

    subject_id: str = Field(..., description="Data subject identifier (opaque string)")
    dek_hex: str = Field(
        ...,
        description="32-byte AES-256 key encoded as lowercase hex (64 hex chars)",
    )
    created_at: datetime = Field(..., description="UTC timestamp of key creation")
    tenant_id: str = Field(default="default", description="Tenant namespace")
    last_used_at: datetime | None = Field(
        default=None,
        description="When a capture was last given the key; only :meth:`DEKStore.read_keys` "
        "and :func:`read_keys_without_writing` fill it",
    )
    last_use_unreadable: bool = Field(
        default=False, description="That record is there and cannot be read"
    )

    model_config = {"frozen": True}


class DEKSubjectRecord(BaseModel):
    """Key-free view of a DEK row — subject identity and creation time only.

    Used by read-only status reporting (``nova pii status``).  Deliberately
    excludes ``dek_hex`` so key material never leaves the store for queries.
    """

    subject_id: str = Field(..., description="Data subject identifier (opaque string)")
    tenant_id: str = Field(default="default", description="Tenant namespace")
    created_at: datetime = Field(..., description="UTC timestamp of key creation")

    model_config = {"frozen": True}


class ErasureReceipt(BaseModel):
    """Confirmation that a DEK has been destroyed (GDPR Art.17 erasure complete)."""

    subject_id: str = Field(..., description="Data subject whose DEK was destroyed")
    erased_at: datetime = Field(..., description="UTC timestamp of DEK destruction")
    capsule_ids_affected: list[str] = Field(
        default_factory=list,
        description=(
            "Capsule IDs associated with the subject; only PII captured with "
            "--pii-subject is ciphertext under the destroyed DEK (ADR-0314)"
        ),
    )
    method: str = Field(
        default="aes-256-gcm-dek-destruction",
        description="Erasure method identifier per ADR-0069",
    )
    legal_basis: str = Field(
        default="GDPR Art.17",
        description="Legal basis for erasure",
    )
    dek_fingerprint: str | None = Field(
        default=None,
        description=(
            "dek_fingerprint() of the destroyed key: lets a restore find and destroy the "
            "key again if a backup brings it back (ADR-0181 D4). Identifies a key, never "
            "the subject; None on receipts written before it existed."
        ),
    )
    other_dek_fingerprints: list[str] | None = Field(
        default=None,
        description=(
            "dek_fingerprint() of each further key of the subject that the erasure destroys: "
            "those of the copies in dek-row-backups/ of an earlier row. A copy that could not "
            "be deleted is counted in key_copies_may_remain. Left out of the JSON when there "
            "is none."
        ),
    )
    unreadable_keys: int | None = Field(
        default=None,
        description=(
            "How many keys the store still holds whose subject cannot be read: each may be "
            "a further key of this subject. Left out of the JSON when there is none."
        ),
    )
    key_text_may_remain: bool | None = Field(
        default=None,
        description=(
            "True when another program was reading the store as the key was destroyed: the "
            "text of the key can stay in the files of the store until every program that uses "
            "it is stopped. Left out of the JSON otherwise."
        ),
    )
    key_copies_may_remain: int | None = Field(
        default=None,
        description=(
            "How many files in dek-row-backups/ may still hold a key of this subject: each could "
            "not be read, shows no subject, or could not be deleted. Left out of the JSON when "
            "there is none."
        ),
    )

    model_config = {"frozen": True}

    @model_serializer(mode="wrap")
    def _without_empty_warnings(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # The audit log holds the hash of this JSON: a receipt without the field stays as it was.
        data: dict[str, Any] = handler(self)
        for name in (
            "other_dek_fingerprints",
            "unreadable_keys",
            "key_text_may_remain",
            "key_copies_may_remain",
        ):
            if getattr(self, name) is None:
                data.pop(name, None)
        return data


class ErasureDeferredReceipt(BaseModel):
    """Erasure deferred: the Art.17(3)(b) retention window has not passed, or may not have."""

    subject_id: str = Field(..., description="Data subject whose erasure was deferred")
    requested_at: datetime = Field(..., description="UTC timestamp of the erasure request")
    earliest_erasure_at: datetime = Field(
        ...,
        description=(
            "Earliest datetime when erasure may proceed per Art.17(3)(b) "
            "and NOVA_AI_ACT_RETENTION_MONTHS"
        ),
    )
    reason: str = Field(
        ...,
        description="Human-readable reason why erasure was deferred",
    )
    retention_months: int = Field(
        ...,
        description="Configured retention window in months",
    )

    model_config = {"frozen": True}


class ErasureHold(BaseModel):
    """One active legal hold that blocked an erasure (from the unified hold store)."""

    hold_id: str = Field(
        ..., description="Hold id (``__corrupt__:<registry>`` = an unreadable ledger)"
    )
    registry: str = Field(..., description="Registry the hold was placed on")
    reason: str = Field(default="", description="Reason recorded when the hold was placed")

    model_config = {"frozen": True}


class HeldCapsule(BaseModel):
    """A capsule whose PII was not erased because a legal hold covers it."""

    capsule_id: str = Field(..., description="Capsule associated with the subject")
    hold_ids: list[str] = Field(default_factory=list, description="Holds covering it")

    model_config = {"frozen": True}


class ErasureHeldReceipt(BaseModel):
    """Erasure not performed: a legal hold covers the subject's data (Art.17(3)(e)).

    A subject's DEK protects every capsule of that subject at once, so it cannot be
    destroyed for some capsules and kept for others; and legal holds are
    registry-global today. While any hold is active, or a retention binding with
    ``legal_hold: true`` matches a capsule that carries the subject or may, the DEK is retained
    and **no** capsule of the subject is erased. The request can be repeated once
    the holds are released.
    """

    subject_id: str = Field(..., description="Data subject whose erasure was held")
    requested_at: datetime = Field(..., description="UTC timestamp of the erasure request")
    outcome: str = Field(default="held", description="Always 'held'")
    dek_retained: bool = Field(default=True, description="The DEK was not destroyed")
    held_capsules: list[HeldCapsule] = Field(
        default_factory=list,
        description="Capsules associated with the subject, each with the holds covering it",
    )
    holds: list[ErasureHold] = Field(
        default_factory=list, description="The active holds that blocked the erasure"
    )
    capsule_ids_erased: list[str] = Field(
        default_factory=list, description="Always empty: nothing was erased"
    )
    reason: str = Field(..., description="Human-readable reason")
    legal_basis: str = Field(
        default="GDPR Art.17(3)(e) — data needed for legal claims (legal hold)",
        description="Exemption the erasure was held under",
    )

    model_config = {"frozen": True}


def active_erasure_holds(
    extra_roots: Iterable[Path] = (),
    *,
    subject_id: str | None = None,
    known_subjects: Iterable[str] = (),
) -> list[ErasureHold]:
    """Active legal holds across every registry (fail closed on a damaged ledger).

    Reads the unified hold store (:mod:`novafabric.retention.holds`): the
    canonical ``$NOVAFABRIC_HOME/registries``, the legacy working-directory
    location and any caller-known root (a serve capsule base). Imported lazily:
    ``novafabric.retention`` imports this package.
    """
    from novafabric.retention.binding_holds import (  # noqa: PLC0415
        BINDING_HOLD_PREFIX,
        holds_on_subject,
    )
    from novafabric.retention.holds import (  # noqa: PLC0415
        CORRUPT_HOLD_PREFIX,
        active_holds,
    )

    found = [
        ErasureHold(hold_id=h.hold_id, registry=h.registry, reason=h.reason)
        for h in active_holds(extra_roots=extra_roots)
    ]
    if subject_id is None:
        return found
    bound = holds_on_subject(
        subject_id, extra_roots=extra_roots, known_subjects=known_subjects
    )
    for hold_id, reason in bound.items():
        named = hold_id.removeprefix(BINDING_HOLD_PREFIX).removeprefix(CORRUPT_HOLD_PREFIX)
        found.append(
            ErasureHold(hold_id=hold_id, registry=named.split("/", 1)[0], reason=reason)
        )
    return found


# ---------------------------------------------------------------------------
# DEKStore
# ---------------------------------------------------------------------------

_NOTES_DDL = """
CREATE TABLE IF NOT EXISTS unrecorded_erasures (
    record_id     TEXT PRIMARY KEY,
    receipt_json  TEXT NOT NULL,
    record_json   TEXT NOT NULL
)
"""

#: When each key was last given to a capture, by :func:`dek_fingerprint`: no subject is in it.
_USES_DDL = """
CREATE TABLE IF NOT EXISTS dek_last_used (
    dek_fingerprint TEXT PRIMARY KEY,
    last_used_at    TEXT NOT NULL
)
"""

_DDL = """
CREATE TABLE IF NOT EXISTS data_subject_deks (
    subject_id  TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    dek_hex     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
""" + _NOTES_DDL + ";" + _USES_DDL + ";"


#: Domain tag of :func:`dek_fingerprint`; a new derivation gets a new tag.
_DEK_FINGERPRINT_DOMAIN = b"novafabric/dek-fingerprint/v1\x00"


def dek_fingerprint(dek_hex: str) -> str:
    """``sha256:<hex>`` fingerprint of a stored DEK (the ``dek_hex`` column value).

    Recorded when an erasure destroys the key, so a restore can recognise the same
    key if a backup brings it back, without the log ever naming the subject. The
    input is 256 random bits, so the fingerprint cannot be reversed or guessed;
    the domain tag keeps it distinct from any other hash of the same bytes.
    """
    digest = hashlib.sha256(_DEK_FINGERPRINT_DOMAIN + dek_hex.encode("ascii"))
    return f"sha256:{digest.hexdigest()}"


#: "No key" would be a claim that nobody can make.
_MAYBE_THIS_SUBJECT = "a stored subject key cannot be read, and it may be the key of this subject"

#: What an operator does about such a key.
DAMAGED_KEY_DOC = "docs/ops/backup-restore.md#a-key-that-cannot-be-read"


def unreadable_keys_notice(count: int) -> str:
    """What an erasure did not do, when the store holds keys whose subject cannot be read."""
    return (
        f"{count} other key(s) in dek.db have a subject that cannot be read, and may be further "
        "keys of this subject. They were not destroyed, so text encrypted with them may still "
        f"be readable (see {DAMAGED_KEY_DOC})"
    )


#: What an erasure says when :attr:`ErasureReceipt.key_text_may_remain` is set.
KEY_TEXT_NOTICE = (
    "Another program was reading dek.db while the key was destroyed, so the text of the key may "
    "still be in dek.db or dek.db-wal. Stop every program that uses this home to clear it"
)


def _readable_dek(row: tuple[object, ...]) -> DataSubjectDEK:
    """The key of a whole row.

    Raises:
        StoredRecordError: a column cannot be read. Nothing of the row is in the error, nor in
            its cause: a server logs both.
    """
    subject_id, tenant_id, dek_hex, created_at = row
    if (
        isinstance(subject_id, str) and isinstance(tenant_id, str)
        and isinstance(dek_hex, str) and isinstance(created_at, str)
    ):
        with suppress(ValueError):
            created = datetime.fromisoformat(created_at)
            return DataSubjectDEK(
                subject_id=subject_id, tenant_id=tenant_id, dek_hex=dek_hex, created_at=created
            )
    raise StoredRecordError("a stored subject key cannot be read")


def _read_subjects(conn: sqlite3.Connection) -> tuple[list[DEKSubjectRecord], int]:
    conn.text_factory = text_or_bytes
    rows = conn.execute(
        "SELECT subject_id, tenant_id, created_at FROM data_subject_deks ORDER BY subject_id"
    )
    records: list[DEKSubjectRecord] = []
    damaged = 0
    for subject_id, tenant_id, created_at in rows.fetchall():
        try:
            row = _readable_dek((subject_id, tenant_id, "", created_at))
        except StoredRecordError:
            damaged += 1
            continue
        records.append(DEKSubjectRecord(**row.model_dump(exclude={"dek_hex"})))
    return records, damaged


def _last_use(
    conn: sqlite3.Connection, dek_hexes: Iterable[str]
) -> tuple[datetime | None, bool]:
    """The newest recorded use of any of the keys, and whether a record cannot be read.

    A store of an older release has no record, and it is not given one by being read.
    """
    table = "SELECT 1 FROM sqlite_master WHERE name = 'dek_last_used'"
    if not conn.execute(table).fetchone():
        return None, False
    newest: datetime | None = None
    damaged = False
    for dek_hex in dek_hexes:
        try:
            row = conn.execute(
                "SELECT CAST(last_used_at AS BLOB) FROM dek_last_used WHERE dek_fingerprint = ?",
                (dek_fingerprint(dek_hex),),
            ).fetchone()
            if row is None:
                continue
            used = datetime.fromisoformat(row[0].decode("ascii"))
        except (AttributeError, ValueError):  # no text, or no date
            damaged = True
            continue
        if used.tzinfo is None:
            used = used.replace(tzinfo=timezone.utc)
        newest = used if newest is None else max(newest, used)
    return newest, damaged


def _read_keys(conn: sqlite3.Connection) -> list[DataSubjectDEK]:
    """The keys of the rows that can be read."""
    conn.text_factory = text_or_bytes
    rows = conn.execute(
        "SELECT subject_id, tenant_id, dek_hex, created_at FROM data_subject_deks"
    )
    keys: list[DataSubjectDEK] = []
    for row in rows.fetchall():
        with suppress(StoredRecordError):
            key = _readable_dek(row)
            used, damaged = _last_use(conn, [key.dek_hex])
            keys.append(
                key.model_copy(update={"last_used_at": used, "last_use_unreadable": damaged})
            )
    return keys


class UncheckedKeyCopiesError(KeyError):
    """No key was found, and files in ``dek-row-backups/`` may still hold one."""

    def __init__(self, message: str, count: int) -> None:
        super().__init__(message)
        self.count = count


class KeyCopiesRemainError(sqlite3.OperationalError):
    """The key store may still hold an older copy of a key, so the key was not destroyed."""


def _placements_kept_out(hold_roots: Iterable[Path]) -> AbstractContextManager[None]:
    """:func:`~novafabric.retention.holds.deletion_guard` over where the holds are read.

    Raises:
        HoldLockError: on entry, when a lock cannot be taken. The key is kept.
    """
    from novafabric.retention.holds import deletion_guard  # noqa: PLC0415 - imports pii.dek

    return deletion_guard(hold_roots, store=_nf_paths.default_capsule_dir())


def key_was_kept(exc: BaseException) -> bool:
    """Whether *exc*, from :meth:`DEKStore.erase_subject`, says that the store was in use.

    The key is destroyed in one transaction, which a store in use does not take. After any
    other database error it is not certain here what the file holds.
    """
    busy = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return isinstance(exc, KeyCopiesRemainError) or (
        isinstance(exc, sqlite3.OperationalError)
        and getattr(exc, "sqlite_errorcode", 0) & 0xFF in busy  # without the extended part
    )


def drop_old_key_copies(conn: sqlite3.Connection) -> None:
    """Rewrite the key store of *conn* without its free space; no transaction may be open.

    A row that was changed without ``secure_delete`` (by hand, or by a release that did not
    set it) leaves its old text, with the key, in free space. Destroying the row does not reach
    that copy. Call this *before* the key is destroyed: what fails here can be tried again,
    while a key that is gone leaves nothing to repeat the erasure for.

    The whole file is copied, in memory and through the WAL: 0.2 s for 100,000 keys.

    Raises:
        KeyCopiesRemainError: the store is in use, or cannot be written.
    """
    try:
        conn.execute("PRAGMA secure_delete=ON")
        # Not a temporary file: it would hold the keys of all subjects.
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("VACUUM")
        # The old pages stay in the main file until the WAL is folded in.
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.Error as exc:
        why = str(exc)
    else:
        if not busy:
            return
        why = "another program is reading it"
    raise KeyCopiesRemainError(
        f"the key store could not be cleared of older copies of its keys ({why}). The key was "
        "kept. Stop what is using dek.db, or free disk space, and try again"
    )


def _held_receipt(
    subject_id: str, capsule_ids: list[str], holds: list[ErasureHold], now: datetime
) -> ErasureHeldReceipt:
    hold_ids = [h.hold_id for h in holds]
    logger.info(
        "dek_erasure_held",
        extra={
            "event": "dek_erasure_held",
            "subject_sha256_prefix": _subject_hash_prefix(subject_id),
            "hold_ids": hold_ids,
            "capsule_count": len(capsule_ids),
        },
    )
    return ErasureHeldReceipt(
        subject_id=subject_id,
        requested_at=now,
        held_capsules=[HeldCapsule(capsule_id=c, hold_ids=hold_ids) for c in capsule_ids],
        holds=holds,
        reason=(
            f"{len(holds)} active legal hold(s) ({', '.join(hold_ids)}) cover "
            "this subject's data. One DEK "
            "protects all of the subject's capsules, so the DEK is retained "
            "and nothing is erased (GDPR Art.17(3)(e)). Repeat the request "
            "after the holds are released."
        ),
    )


def _deferred_receipt(
    subject_id: str, deferral: Deferral, retention_months: int, now: datetime
) -> ErasureDeferredReceipt:
    logger.info(
        "dek_erasure_deferred",
        extra={
            "event": "dek_erasure_deferred",
            "subject_sha256_prefix": _subject_hash_prefix(subject_id),
            "earliest_erasure_at": deferral.earliest_erasure_at.isoformat(),
            "retention_months": retention_months,
        },
    )
    return ErasureDeferredReceipt(
        subject_id=subject_id,
        requested_at=now,
        earliest_erasure_at=deferral.earliest_erasure_at,
        reason=deferral.reason,
        retention_months=retention_months,
    )


def _unrecorded_rows(conn: sqlite3.Connection) -> list[tuple[str, bytes, bytes]]:
    cur = conn.execute(
        "SELECT CAST(record_id AS BLOB), CAST(receipt_json AS BLOB), "
        "CAST(record_json AS BLOB) FROM unrecorded_erasures ORDER BY rowid"
    )
    # A damaged row can hold NULL, in the primary key too.
    rows = [[column or b"" for column in row] for row in cur.fetchall()]
    return [(row[0].decode("utf-8", "replace"), row[1], row[2]) for row in rows]


class DEKStore:
    """SQLite-backed per-subject DEK store.

    Thread-safety: SQLite in WAL mode with ``check_same_thread=False`` is used;
    concurrent readers are safe and concurrent writers serialise naturally via
    SQLite's WAL write lock.  The ``isolation_level=None`` (autocommit) is NOT
    used — each mutation is wrapped in an explicit transaction to allow atomic
    overwrite-then-delete during erasure.

    The database file should be protected with filesystem permissions 0600.
    """

    def __init__(self, db_path: Path) -> None:
        """Open (or create) the DEK store at *db_path*."""
        self._db_path = db_path
        self._lock = threading.Lock()
        refuse_database_in_sealed_capsule(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        prepare_private_database(db_path)  # 0600 before the first key is written
        self._conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            timeout=30,
        )
        self._conn.text_factory = text_or_bytes  # see _readable_dek
        ensure_wal(self._conn, what="DEK database", required=False)
        self._conn.execute("PRAGMA synchronous=FULL")
        # ADR-0314: a destroyed DEK must not survive in freed pages.
        self._conn.execute("PRAGMA secure_delete=ON")
        self._bootstrap()

    def _bootstrap(self) -> None:
        """Create schema if not present."""
        self._conn.executescript(_DDL)
        self._conn.commit()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_or_create_dek(
        self,
        subject_id: str,
        tenant_id: str = "default",
    ) -> DataSubjectDEK:
        """Return the existing DEK for *subject_id*, or generate and store a new one.

        Idempotent: repeated calls with the same *subject_id* return the same DEK
        (as long as the DEK has not been erased). Each call records that the key is in
        use now, in the same transaction, which the retention window of an erasure counts
        from: a capture asks for the key before it writes text under it.

        Args:
            subject_id: Data subject identifier.
            tenant_id: Tenant namespace (default ``"default"``).

        Returns:
            The :class:`DataSubjectDEK` for this subject.

        Raises:
            RuntimeError: If the database is in an inconsistent state.
            StoredRecordError: the subject has a key, and it cannot be read.
        """
        with self._lock:
            # Generate a candidate key inside the lock.
            candidate_key = os.urandom(32)
            candidate_hex = candidate_key.hex()
            candidate_at = datetime.now(timezone.utc)

            with self._conn:
                # Use INSERT OR IGNORE so concurrent processes don't raise IntegrityError;
                # the loser's INSERT is silently discarded and the winner's row persists.
                self._conn.execute(
                    "INSERT OR IGNORE INTO data_subject_deks "
                    "(subject_id, tenant_id, dek_hex, created_at) VALUES (?, ?, ?, ?)",
                    (subject_id, tenant_id, candidate_hex, candidate_at.isoformat()),
                )
                # Always read back the persisted row (handles both insert and race-loss).
                cur = self._conn.execute(
                    "SELECT subject_id, tenant_id, dek_hex, created_at "
                    "FROM data_subject_deks WHERE subject_id = ?",
                    (subject_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise RuntimeError(
                        f"DEK insertion succeeded but row not found for subject_id={subject_id!r}. "
                        "This is a bug in DEKStore."
                    )
                key = _readable_dek(row)
                # A clock that was ahead keeps its later time: the safe side.
                self._conn.execute(
                    "INSERT INTO dek_last_used (dek_fingerprint, last_used_at) VALUES (?, ?) "
                    "ON CONFLICT (dek_fingerprint) DO UPDATE SET "
                    # What is no time (a damaged record) would sort after every time.
                    "last_used_at = CASE WHEN typeof(last_used_at) = 'text' "
                    "AND julianday(last_used_at) IS NOT NULL "
                    "THEN max(last_used_at, excluded.last_used_at) "
                    "ELSE excluded.last_used_at END",
                    (
                        dek_fingerprint(key.dek_hex),
                        candidate_at.isoformat(timespec="microseconds"),
                    ),
                )

            created = row[2] == candidate_hex

        # Log only if this thread created the row.
        if created:
            logger.info(
                "dek_created",
                extra={
                    "event": "dek_created",
                    "subject_sha256_prefix": _subject_hash_prefix(subject_id),
                    "tenant_id": tenant_id,
                },
            )

        return key

    def get_dek(self, subject_id: str) -> DataSubjectDEK | None:
        """Return the DEK for *subject_id*, or ``None`` if erased or not found.

        Args:
            subject_id: Data subject identifier.

        Returns:
            :class:`DataSubjectDEK` if found; ``None`` otherwise.

        Raises:
            StoredRecordError: the subject has a key, and it cannot be read.
        """
        cur = self._conn.execute(
            "SELECT subject_id, tenant_id, dek_hex, created_at "
            "FROM data_subject_deks WHERE subject_id = ?",
            (subject_id,),
        )
        row = cur.fetchone()
        return None if row is None else _readable_dek(row)

    def list_subjects(self) -> list[DEKSubjectRecord]:
        """Return all subjects with an active (non-erased) DEK, without key material.

        Read-only.  Erased subjects do not appear (their rows are deleted by
        :meth:`erase_subject`).

        Returns:
            List of :class:`DEKSubjectRecord` ordered by ``subject_id``.

        Raises:
            StoredRecordError: a row cannot be read. The list would lack a subject that has a
                key; :meth:`read_subjects` gives the others, and says that it does.
        """
        records, damaged = self.read_subjects()
        if damaged:
            raise StoredRecordError(_MAYBE_THIS_SUBJECT)
        return records

    def read_subjects(self) -> tuple[list[DEKSubjectRecord], int]:
        """The subjects whose rows can be read, and how many rows cannot.

        Such a row can be the key of any subject: while there is one, a subject that is not
        listed is not known to have no key. The key itself is not looked at.
        """
        records, damaged = _read_subjects(self._conn)
        if damaged:
            logger.warning(
                "%d subject key(s) in the DEK store cannot be read", damaged,
                extra={"event": "dek_rows_unreadable", "count": damaged},
            )
        return records, damaged

    def read_keys(self) -> list[DataSubjectDEK]:
        """The keys of the store that can be read, to find out which text they open."""
        return _read_keys(self._conn)

    def erase_subject(
        self,
        subject_id: str,
        capsule_ids: list[str],
        retention_months: int | None = None,
        *,
        hold_roots: Iterable[Path] = (),
        capsule_dirs: Iterable[Path] = (),
        look: Callable[[Sequence[Path], Sequence[Path]], window.Looked] | None = None,
        before_destroy: Callable[[ErasureReceipt], tuple[str, str] | None] | None = None,
    ) -> ErasureReceipt | ErasureDeferredReceipt | ErasureHeldReceipt:
        """Destroy the DEK for *subject_id* (experimental, ADR-0314; --pii-subject PII only).

        **Legal holds win (GDPR Art.17(3)(e)).** If any legal hold is active in the
        unified hold store (every registry; *hold_roots* adds legacy locations such
        as a serve capsule base), returns an :class:`ErasureHeldReceipt` and keeps
        the DEK. There is no override. A damaged hold ledger counts as a hold.

        If the newest use of the DEK is within the Art.17(3)(b) retention window
        (``retention_months``), or that cannot be established, returns an
        :class:`ErasureDeferredReceipt` without modifying the DEK
        (:mod:`novafabric.pii.dek.window`). The use is that of a capsule that carries the
        subject, or may, in the stores of *hold_roots*, *capsule_dirs* and the configured
        one, or the last time a capture was given the DEK. It is judged again before the DEK
        is destroyed, and a capture that takes the DEK after that is seen under the write
        lock that it needs for the DEK. The holds are read after that second judgement, which
        can take long, and the legal-hold ledgers once more under the write lock. What arrives
        at the top level of a store during *before_destroy* is listed and judged too.

        Otherwise: rewrites the store without its free space, where an older copy of the
        DEK can be (:func:`drop_old_key_copies`), overwrites the DEK bytes with
        ``os.urandom(32)``, deletes the row, and returns an :class:`ErasureReceipt`. Its
        ``unreadable_keys`` counts the keys that stay and may be this subject's too.

        The copies that ``nova pii dek-rows`` made of the subject's key are deleted with it
        (:mod:`novafabric.pii.dek.row_copies`); ``key_copies_may_remain`` counts the files that
        may still hold it. A subject with no row but such a copy is erased from the copy, under
        the same holds and retention window. The receipt names the key of the row, or of one
        copy, in ``dek_fingerprint``, and every further key in ``other_dek_fingerprints``; a
        key that another subject's row holds is not named. A copy of the key of the row goes
        before the commit; a copy that is the only one of its key goes after it. That commit
        keeps the note of *before_destroy*, if one is given, so such a key does not go before
        the note is kept. Without *before_destroy* the store keeps no record: the receipt
        that is returned is the only one.

        Args:
            subject_id: Data subject identifier.
            capsule_ids: List of capsule IDs associated with this subject
                         (recorded in the receipt; no capsule data is touched).
            retention_months: Minimum retention window in months. ``None`` means
                              ``NOVA_AI_ACT_RETENTION_MONTHS``, else 6, as in
                              ``nova pii erase``. ``0``: no window.
            capsule_dirs: further capsule stores to search for the subject's capsules.
            look: how the stores are read for the window, default :func:`window.look`. A sweep
                  passes one that reads them once for all its keys; the check before the
                  DEK is destroyed reads what changed since.
            before_destroy: Called right before the DEK is destroyed, with the receipt
                            that is returned after it (which can have
                            ``other_dek_fingerprints`` and ``key_text_may_remain`` too).
                            Not called for a DEK that the holds or the window keep by then.
                            The DEK can still be kept after it, for a hold, a capture or a
                            capsule that arrives meanwhile, so it must record nothing
                            itself. What it raises keeps the DEK. The
                            ``(record_id, record_json)`` it returns is kept with the
                            receipt, in the transaction that deletes the DEK, until
                            :meth:`forget_erasure`; see :meth:`unrecorded_erasures`.

        Returns:
            :class:`ErasureReceipt` on success, :class:`ErasureHeldReceipt` under a
            legal hold, or :class:`ErasureDeferredReceipt` if within the retention
            window.

        Raises:
            KeyError: If no DEK exists for *subject_id*, or another process destroyed it
                while the holds were read. :class:`UncheckedKeyCopiesError` when a copy of a
                key row cannot be told apart from this subject's.
            ValueError: the window, given or from the variable, is not a whole number
                of months from 0 to 1200. The DEK is kept.
            StoredRecordError: the subject has no readable row, and the store holds one whose
                subject cannot be read. Or the DEK, or the time it was created, cannot be read,
                so the receipt cannot name it or the window cannot be checked. The DEK is kept.
            KeyCopiesRemainError: the store is in use or cannot be written, so an older copy
                of the DEK could stay in the file. The DEK is kept.
        """
        from novafabric.pii.erasure_queue import (  # noqa: PLC0415 - it imports this module
            parse_retention_months,
            retention_months_from_env,
        )

        if retention_months is None:
            retention_months = retention_months_from_env()
        else:
            retention_months = parse_retention_months(retention_months, default=0)
        now = datetime.now(timezone.utc)
        from novafabric.pii.dek import row_copies, window  # noqa: PLC0415 - they import this
        from novafabric.retention.holds import HoldLocations  # noqa: PLC0415 - so does it

        # Both checks of the holds and of the window read them, so they are read once here.
        if not isinstance(hold_roots, HoldLocations):
            hold_roots = tuple(hold_roots)

        home = self._db_path.parent
        # *kept_out* holds the hold-placement lock, taken below, until the key is gone.
        with ExitStack() as kept_out, self._lock, self._conn:
            cur = self._conn.execute(
                "SELECT subject_id, tenant_id, dek_hex, created_at "
                "FROM data_subject_deks WHERE subject_id = ?",
                (subject_id,),
            )
            row = cur.fetchone()
            stored = self._conn.execute(
                "SELECT subject_id, dek_hex FROM data_subject_deks"
            ).fetchall()
            known = [name for name, _ in stored if isinstance(name, str)]
            nameless = len(stored) - len(known)
            others = [key for name, key in stored if isinstance(name, str) and name != subject_id]
            removed: list[row_copies.RowCopy] = []
            if row is None:  # `dek-rows remove` leaves the key in a copy
                copies = row_copies.find_row_copies(home, subject_id, other_keys=others)
                removed = copies.matched
                if not removed:
                    if nameless:
                        raise StoredRecordError(_MAYBE_THIS_SUBJECT)
                    message = (
                        f"No DEK found for subject_id={subject_id!r}. Either the subject was "
                        "never registered or the DEK has already been erased."
                    )
                    if copies.unchecked:
                        notice = row_copies.row_copies_notice(copies.unchecked)
                        raise UncheckedKeyCopiesError(f"{message} But {notice}", copies.unchecked)
                    raise KeyError(message)
                known.append(subject_id)
            # A key that another subject's row holds stays, so it is never named as destroyed.
            kept = {key.lower() for key in others if isinstance(key, str)}
            dek_hex = row[2] if row is not None else next(
                (
                    c.dek_hex for c in reversed(removed)
                    if c.dek_hex is not None and c.dek_hex.lower() not in kept
                ),
                None,
            )

            # Read immediately before the destructive step, under the store lock:
            # a hold placed after the caller planned the erasure still wins.
            holds = active_erasure_holds(
                hold_roots, subject_id=subject_id, known_subjects=known
            )
            if holds:
                return _held_receipt(subject_id, capsule_ids, holds, now)

            # No key in the error: it would put the subject's id in the server log.
            made: datetime | None = None
            with reading_stored_record("a stored subject key"):
                if row is not None and not isinstance(row[2], str):
                    raise TypeError("the key is not text")
                fingerprint = None if dek_hex is None else dek_fingerprint(dek_hex)
                # A copy with a damaged time is erased only when no window applies.
                if row is not None or retention_months:
                    made = (
                        datetime.fromisoformat(row[3]) if row is not None
                        else row_copies.newest_creation(removed)
                    )
                    if made is None:
                        raise TypeError("the time the key was made cannot be read")

            seen_stores = None
            #: The keys whose recorded uses count: that of the row, or those of the copies.
            used_keys = (
                [row[2]] if row is not None
                else [c.dek_hex for c in removed if c.dek_hex is not None]
            )

            def window_of(seen: window.Looked) -> Deferral | None:
                used, damaged = _last_use(self._conn, used_keys)
                return window.judge(
                    subject_id,
                    seen,
                    months=retention_months,
                    now=datetime.now(timezone.utc),
                    key_made=made,
                    last_used=used,
                    last_use_unreadable=damaged,
                    capsule_ids=capsule_ids,
                    known_subjects=known,
                )

            if retention_months:
                read = look or window.look
                seen_stores = read(*window.stores_of(hold_roots, capsule_dirs))
                deferral = window_of(seen_stores)
                if deferral is not None:
                    return _deferred_receipt(subject_id, deferral, retention_months, now)

            # No transaction is open: Python begins one at the first change of a row.
            drop_old_key_copies(self._conn)

            # The window is judged again here: the stores are walked, which takes long for a
            # large one. So it comes before the write lock, which a capture waits for, and
            # before the holds are read, so that one placed during the walk still wins.
            if seen_stores is not None:
                judged_use = _last_use(self._conn, used_keys)
                seen_stores = window.look_again(seen_stores)
                deferral = window_of(seen_stores)
                if deferral is not None:
                    return _deferred_receipt(subject_id, deferral, retention_months, now)

            # The walk, and the rewrite before it, can wait; a hold placed meanwhile wins.
            holds = active_erasure_holds(
                hold_roots, subject_id=subject_id, known_subjects=known
            )
            if holds:
                return _held_receipt(subject_id, capsule_ids, holds, now)

            receipt = ErasureReceipt(
                subject_id=subject_id,
                erased_at=now,
                capsule_ids_affected=list(capsule_ids),
                method="aes-256-gcm-dek-destruction",
                legal_basis="GDPR Art.17",
                # Taken before the key is destroyed (ADR-0181 D4 replay).
                dek_fingerprint=fingerprint,
                unreadable_keys=nameless or None,
            )

            # Not under the write lock: a sweep asks its holds and locks again here, which
            # can take longer than a capture waits for the lock. The key may still be kept
            # after this, so nothing is recorded by it: the note is inserted below.
            note = before_destroy(receipt) if before_destroy is not None else None

            # What was copied into a store meanwhile is judged too. A listing, not a walk:
            # the walk would leave what was just asked about the holds and locks behind.
            if seen_stores is not None:
                seen_stores = window.arrivals(seen_stores)
                deferral = window_of(seen_stores)
                if deferral is not None:
                    return _deferred_receipt(subject_id, deferral, retention_months, now)

            # Only what is quick runs under the write lock: the last use, the hold ledgers
            # and the destruction. A capture records its use of a key under that lock,
            # before it writes text, so a record that is the one judged shows that none
            # began since. No record: another erasure removed it, which the row shows below.
            # No hold can be placed from here until the key is gone: one that was
            # accepted before is read below, and a later one waits and is told. Taken
            # before the write lock, so this never waits for it while captures wait.
            kept_out.enter_context(_placements_kept_out(hold_roots))
            self._conn.execute("BEGIN IMMEDIATE")
            if seen_stores is not None:
                use = _last_use(self._conn, used_keys)
                if use != judged_use and use != (None, False):
                    self._conn.rollback()  # judged without the lock: it takes longer
                    deferral = window_of(seen_stores)
                    if deferral is None:
                        raise RuntimeError(
                            "the key was used while it was erased; repeat the erasure"
                        )
                    return _deferred_receipt(subject_id, deferral, retention_months, now)
            # The lock can be waited for, so the hold ledgers are read once more. That reads
            # no capsule; the holds of a retention binding do, and were read above.
            holds = active_erasure_holds(hold_roots)
            if holds:
                self._conn.rollback()
                return _held_receipt(subject_id, capsule_ids, holds, now)

            # Overwrite the DEK bytes before deleting (belt-and-suspenders). Only the DEK
            # that was read and checked: the receipt is about that one, and the checks take
            # a while, in which another process may erase it and a capture make a new one.
            if row is not None:
                overwrite_hex = os.urandom(32).hex()
                overwritten = self._conn.execute(
                    "UPDATE data_subject_deks SET dek_hex = ? "
                    "WHERE subject_id = ? AND dek_hex = ?",
                    (overwrite_hex, subject_id, row[2]),
                )
                if overwritten.rowcount != 1:
                    raise KeyError(f"The DEK of subject_id={subject_id!r} has just been erased.")
                self._conn.execute(
                    "DELETE FROM data_subject_deks WHERE subject_id = ?",
                    (subject_id,),
                )
            else:
                if self._conn.execute(
                    "SELECT 1 FROM data_subject_deks WHERE subject_id = ?", (subject_id,)
                ).fetchone():
                    raise RuntimeError("the subject has a new key; repeat the erasure")

            # Under the write lock, which `dek-rows` needs to make a copy. A copy of the key of
            # the row goes now: a crash leaves that key in dek.db to erase again, never only in
            # a copy. Any other copy is the only one of its key, so it goes after the commit.
            duplicates, only = row_copies.find_row_copies(
                home, subject_id, dek_hex, other_keys=others
            ).split(None if row is None else row[2])
            left = duplicates.delete()
            further = dict.fromkeys(
                dek_fingerprint(c.dek_hex) for c in only.matched
                if c.dek_hex is not None and c.dek_hex.lower() not in kept
            )
            further.pop(fingerprint or "", None)
            # The record of a key that another subject's row keeps stays with that key.
            forgotten = list(further)
            if fingerprint is not None and dek_hex is not None and dek_hex.lower() not in kept:
                forgotten.append(fingerprint)
            self._conn.executemany(
                "DELETE FROM dek_last_used WHERE dek_fingerprint = ?",
                [(name,) for name in forgotten],
            )
            # Until they are deleted, the note counts those that go after the commit.
            receipt = receipt.model_copy(
                update={
                    "other_dek_fingerprints": list(further) or None,
                    "key_copies_may_remain": left + len(only.matched) or None,
                }
            )
            if note is not None:
                self._conn.execute(
                    "INSERT INTO unrecorded_erasures (record_id, receipt_json, record_json) "
                    "VALUES (?, ?, ?)",
                    (note[0], receipt.model_dump_json(), note[1]),
                )
            self._conn.commit()

            if only.matched:
                receipt = self._delete_only_copies(
                    receipt, only, left,
                    note_id=None if note is None else note[0],
                    on_record=row is not None or note is not None,
                )

        # ADR-0314: the overwrite and delete above are WAL frames; the frames that
        # still hold the old key bytes stay in dek.db-wal until a checkpoint, and an
        # idle second connection (nova serve, the erasure queue) keeps the WAL alive.
        # Fold the WAL into the main file and truncate it now. Best effort: a busy
        # reader can defer it, so the receipt says so, and nothing is raised.
        try:
            busy, _log, _ckpt = self._conn.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)"
            ).fetchone()
        except sqlite3.Error:
            busy = 1
        if busy:
            receipt = receipt.model_copy(update={"key_text_may_remain": True})
            if note is not None:  # the entry written from it must say so too
                try:
                    with self._lock, self._conn:
                        self._conn.execute(
                            "UPDATE unrecorded_erasures SET receipt_json = ? WHERE record_id = ?",
                            (receipt.model_dump_json(), note[0]),
                        )
                except sqlite3.Error as exc:
                    logger.warning(
                        "dek_erasure_note_not_updated",
                        extra={
                            "event": "dek_erasure_note_not_updated",
                            "error": type(exc).__name__,
                        },
                    )
            logger.warning(
                "dek_erasure_wal_checkpoint_deferred",
                extra={
                    "event": "dek_erasure_wal_checkpoint_deferred",
                    "subject_sha256_prefix": _subject_hash_prefix(subject_id),
                },
            )

        logger.info(
            "dek_erased",
            extra={
                "event": "dek_erased",
                "subject_sha256_prefix": _subject_hash_prefix(subject_id),
                "capsule_count": len(capsule_ids),
                "method": "aes-256-gcm-dek-destruction",
            },
        )
        return receipt

    def _delete_only_copies(
        self,
        receipt: ErasureReceipt,
        copies: RowCopies,
        left: int,
        *,
        note_id: str | None,
        on_record: bool,
    ) -> ErasureReceipt:
        """Delete the copies that are the only ones of their keys, and count what stayed.

        The caller holds the lock and has committed. When the store cannot be locked, the
        copies stay and *receipt*, which counts them, is returned; unless nothing was
        *on_record* yet, so that the erasure did not happen and can be repeated.

        Raises:
            sqlite3.Error: as above.
        """
        locked = False
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                locked = True
                left += copies.delete()
                receipt = receipt.model_copy(update={"key_copies_may_remain": left or None})
                if note_id is not None:
                    self._conn.execute(
                        "UPDATE unrecorded_erasures SET receipt_json = ? WHERE record_id = ?",
                        (receipt.model_dump_json(), note_id),
                    )
        except sqlite3.Error as exc:
            if not locked and not on_record:
                raise
            # The note, if any, counts more copies than stayed: the safe side.
            logger.warning(
                "dek_erasure_copies_not_settled",
                extra={"event": "dek_erasure_copies_not_settled", "error": type(exc).__name__},
            )
        return receipt

    def unrecorded_erasures(self) -> list[tuple[str, bytes, bytes]]:
        """``(record_id, receipt_json, record_json)`` of each erasure not yet on record.

        A row is committed with the deletion of its DEK, so it proves that this DEK was
        destroyed. It names the subject, as the receipt does. Oldest first.

        The JSON is returned as stored: SQLite refuses a whole query for one text that is
        not UTF-8, and quotes that text in the error.
        """
        return _unrecorded_rows(self._conn)

    def forget_erasure(self, record_id: str) -> None:
        """Drop the row of an erasure whose receipt and audit entry are written."""
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM unrecorded_erasures WHERE record_id = ?", (record_id,)
            )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def read_keys_without_writing(
    db_path: Path, *, deadline: float | None = None
) -> list[DataSubjectDEK]:
    """:meth:`DEKStore.read_keys` of *db_path*, as :func:`read_subjects_without_writing` reads."""
    none: list[DataSubjectDEK] = []
    return _look_without_writing(db_path, _read_keys, none, deadline)


def read_subjects_without_writing(
    db_path: Path, *, deadline: float | None = None
) -> tuple[list[DEKSubjectRecord], int]:
    """:meth:`DEKStore.read_subjects` of *db_path*, which is neither changed nor copied.

    For a server's read. :class:`DEKStore` creates and narrows the file it opens. A copy of
    the store would be a copy of the keys, which a later erasure does not reach: a store
    that only a copy can read (a WAL left without its index) is refused.

    Raises:
        StoredRecordError: *db_path* is a link or not a regular file.
        SnapshotTooLargeError: only a copy could read it now.
        TimeoutError, OSError, sqlite3.Error: it cannot be read.
    """
    none: tuple[list[DEKSubjectRecord], int] = ([], 0)
    return _look_without_writing(db_path, _read_subjects, none, deadline)


def _look_without_writing(
    db_path: Path,
    query: Callable[[sqlite3.Connection], _T],
    empty: _T,
    deadline: float | None,
) -> _T:
    if not stat.S_ISREG(db_path.lstat().st_mode):
        raise StoredRecordError("the key store is not a regular file")

    def look(conn: sqlite3.Connection) -> _T:
        table = "SELECT 1 FROM sqlite_master WHERE name = 'data_subject_deks'"
        return query(conn) if conn.execute(table).fetchone() else empty

    live = open_in_use(db_path)
    if live is not None:
        with closing(live):
            return look(live)
    return read_without_writing(db_path, look, limit=CopyLimit(0, deadline))


def count_unreadable_rows(db_path: Path) -> tuple[int, int]:
    """How many rows may be of any subject, and how many others have a damaged key.

    The first are those that :meth:`DEKStore.read_subjects` cannot read. Makes no database.

    Raises:
        sqlite3.Error, OSError: the store is there and cannot be read.
    """

    return read_database(db_path, _unreadable_rows) if db_path.is_file() else (0, 0)


def count_unreadable_rows_without_writing(
    db_path: Path, *, deadline: float | None = None
) -> tuple[int, int]:
    """:func:`count_unreadable_rows`, neither changing nor copying *db_path*.

    Raises:
        StoredRecordError, SnapshotTooLargeError, TimeoutError, OSError, sqlite3.Error:
            as :func:`read_subjects_without_writing`.
    """
    if not db_path.is_file():
        return 0, 0
    if not stat.S_ISREG(db_path.lstat().st_mode):
        raise StoredRecordError("the key store is not a regular file")

    def look(conn: sqlite3.Connection) -> tuple[int, int]:
        table = "SELECT 1 FROM sqlite_master WHERE name = 'data_subject_deks'"
        return _unreadable_rows(conn) if conn.execute(table).fetchone() else (0, 0)

    live = open_in_use(db_path)
    if live is not None:
        with closing(live):
            return look(live)
    return read_without_writing(db_path, look, limit=CopyLimit(0, deadline))


def _unreadable_rows(conn: sqlite3.Connection) -> tuple[int, int]:
    anybodys = _read_subjects(conn)[1]
    keys = conn.execute("SELECT subject_id, tenant_id, dek_hex, created_at "
                        "FROM data_subject_deks").fetchall()
    return anybodys, sum(not _is_readable(row) for row in keys) - anybodys


def _is_readable(row: tuple[object, ...]) -> bool:
    try:
        _readable_dek(row)
    except StoredRecordError:
        return False
    return True


def has_unrecorded_erasures(db_path: Path) -> bool:
    """Whether *db_path* holds an erasure that is not on record; makes no database.

    A store of an older release has no such table, and none.

    Raises:
        sqlite3.Error, OSError: the store is there and cannot be read.
    """

    def look(conn: sqlite3.Connection) -> bool:
        table = "SELECT 1 FROM sqlite_master WHERE name = 'unrecorded_erasures'"
        row = "SELECT 1 FROM unrecorded_erasures LIMIT 1"
        return all(conn.execute(query).fetchone() is not None for query in (table, row))

    return db_path.is_file() and read_database(db_path, look)


def read_unrecorded_erasures(db_path: Path) -> list[tuple[str, bytes, bytes]]:
    """:meth:`DEKStore.unrecorded_erasures` of *db_path*; makes no database and no table.

    Raises:
        sqlite3.Error, OSError: the store is there, or may be, and cannot be read
            (:func:`~novafabric._safe_path.file_is_there`), or it is an empty file.
    """

    def look(conn: sqlite3.Connection) -> list[tuple[str, bytes, bytes]]:
        table = "SELECT 1 FROM sqlite_master WHERE name = 'unrecorded_erasures'"
        return _unrecorded_rows(conn) if conn.execute(table).fetchone() else []

    if not file_is_there(db_path):
        return []
    # A store has its tables from the start, so an empty one lost its content. Not opened:
    # SQLite takes it for a new database, and deletes the -wal beside it.
    if db_path.stat().st_size == 0:
        raise OSError("the key store is an empty file")
    return read_database(db_path, look)


def keep_unrecorded_erasures(db_path: Path, rows: list[tuple[str, bytes, bytes]]) -> None:
    """Put notes of another copy of the key store into *db_path*, for its next sweep to record.

    For a restore: the store it puts back is older than the shred, and does not have them.

    Raises:
        sqlite3.Error, OSError: *db_path* cannot be written.
    """
    refuse_database_in_sealed_capsule(db_path)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(_NOTES_DDL)
        conn.executemany(
            "INSERT OR IGNORE INTO unrecorded_erasures (record_id, receipt_json, record_json) "
            "VALUES (?, CAST(? AS TEXT), CAST(? AS TEXT))",
            rows,
        )


def open_dek_store(home: Path | None = None) -> DEKStore:
    """Open the DEK store using ``$NOVAFABRIC_HOME/dek.db`` (or *home*/dek.db).

    Args:
        home: Override for the NovaFabric home directory.  If ``None``,
              uses ``NOVAFABRIC_HOME`` env var or ``~/.novafabric``.

    Returns:
        A ready :class:`DEKStore` instance.
    """
    if home is None:
        home = _nf_paths.nova_home()
    db_path = home / "dek.db"
    return DEKStore(db_path)
