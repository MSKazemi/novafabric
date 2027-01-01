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
"""Persisted GDPR-erasure request queue (ADR-0210, experimental).

An ``erasure_requests`` table in a dedicated ``$NOVAFABRIC_HOME/erasure.db``
(sibling of ``dek.db`` — deliberately NOT a table in ``registry.db``).  Each
request is persisted PENDING *before* execution, then executed synchronously
through the exact code path of ``nova pii erase``
(:meth:`novafabric.pii.dek.DEKStore.erase_subject`) and transitioned to one of
the terminal states ``COMPLETED | DEFERRED | FAILED`` with a durable,
hash-verifiable receipt (``receipt_sha256``).

Privacy (normative, ADR-0210 D1): the plaintext ``subject_id`` is stored in
the queue rows and receipts only — it is the input ``erase_subject`` requires.
Structured logs emitted by this module carry ``subject_sha256`` prefixes,
never the raw subject.  Error details are sanitized so machinery exception
messages cannot echo the raw subject either.

Fail-closed (normative, ADR-0210 D3): every exception path ends in ``FAILED``
with an error receipt.  A row may remain ``PENDING`` only across a process
crash between commit and execution; the next duplicate POST re-attaches to it
(ADR-0210 D4 — idempotency and crash recovery via one mechanism).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

from pydantic import BaseModel, Field

from novafabric import _paths as _nf_paths
from novafabric._safe_path import atomic_write_bytes
from novafabric._sqlite_util import (
    ensure_wal,
    read_database,
    refuse_database_in_sealed_capsule,
)
from novafabric._stored_record import StoredRecordError, stored_json, text_or_bytes
from novafabric.audit import resolve_audit_log_path
from novafabric.capture._ulid import new_ulid
from novafabric.pii._private_sqlite import prepare_private_database
from novafabric.pii.dek import ErasureDeferredReceipt, ErasureHeldReceipt, open_dek_store
from novafabric.pii.erasure_audit import NoteErasure, drop_erasure_note

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# States and constants
# ---------------------------------------------------------------------------

STATE_PENDING = "PENDING"
STATE_COMPLETED = "COMPLETED"
STATE_DEFERRED = "DEFERRED"
STATE_FAILED = "FAILED"
#: A legal hold kept the DEK (GDPR Art.17(3)(e)); nothing was erased. Terminal: a
#: new request after the holds are released creates a new row.
STATE_HELD = "HELD"

TERMINAL_STATES = frozenset({STATE_COMPLETED, STATE_DEFERRED, STATE_FAILED, STATE_HELD})

#: Never stored: what a reader says of a row that cannot be read. It may be in any state.
STATE_UNKNOWN = "UNKNOWN"

#: What an operator does about such a row.
DAMAGED_REQUEST_DOC = "docs/ops/backup-restore.md#an-erasure-request-that-cannot-be-read"

DEFAULT_REASON = "gdpr_art_17"

RETENTION_MONTHS_ENV = "NOVA_AI_ACT_RETENTION_MONTHS"
DEFAULT_RETENTION_MONTHS = 6
#: Upper bound for a caller-supplied retention window (100 years). The EU AI Act
#: provider-mode floor is 120 months; anything beyond this is an input error.
MAX_RETENTION_MONTHS = 1200

_ERROR_DETAIL_MAX_LEN = 500


class ErasureQueueError(Exception):
    """Raised for invalid erasure-queue operations (unknown request, bad state)."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def subject_sha256(subject_id: str) -> str:
    """Hex SHA-256 of the raw subject id — the only form allowed in logs."""
    return hashlib.sha256(subject_id.encode("utf-8")).hexdigest()


def canonical_receipt_json(receipt: dict[str, Any]) -> str:
    """Canonical (sorted-keys, compact) JSON serialisation of a receipt."""
    return json.dumps(receipt, sort_keys=True, separators=(",", ":"))


def receipt_sha256_of(receipt: dict[str, Any]) -> str:
    """Verification hash: SHA-256 over the canonical receipt JSON bytes."""
    return hashlib.sha256(canonical_receipt_json(receipt).encode("utf-8")).hexdigest()


def _escaped_forms(subject_id: str) -> list[str]:
    """*subject_id* as it can appear inside an exception message, longest first.

    ``str(KeyError(msg))`` is ``repr(msg)``, and the DEK store builds *msg* with
    ``{subject_id!r}``: the subject arrives escaped twice. A quote or a backslash
    then no longer reads as the raw id (``o'brien@x`` becomes ``o\\'brien@x``,
    ``CORP\\alice`` gains three backslashes), so a plain ``replace`` missed it.
    """
    forms = {subject_id}
    for _ in range(2):
        for form in list(forms):
            body = repr(form)[1:-1]
            forms.update(
                (body, body.replace("'", "\\'"), body.replace('"', '\\"'))
            )
    return sorted(forms, key=len, reverse=True)


def mask_subject_id(text: str, subject_id: str) -> str:
    """*text* with the raw subject id, plain or escaped, replaced by its hash prefix."""
    if subject_id:
        marker = "sha256:" + subject_sha256(subject_id)[:12]
        for form in _escaped_forms(subject_id):
            text = text.replace(form, marker)
    return text


def sanitize_error_detail(detail: str, subject_id: str) -> str:
    """Replace any occurrence of the raw subject id with its hash prefix.

    Defense in depth: DEK-store exception messages can echo the primary key
    (e.g. ``KeyError: "No DEK found for subject_id='user@example.com'"``),
    escaped once or twice by ``repr`` -- every such form is replaced.
    """
    return mask_subject_id(detail, subject_id)[:_ERROR_DETAIL_MAX_LEN]


def parse_retention_months(value: object, *, default: int) -> int:
    """Validate a caller-supplied Art.17(3)(b) retention window, in months.

    ``None`` means *default*. Anything else must be an ``int`` (``bool`` is refused
    although Python counts it as one) in ``0..MAX_RETENTION_MONTHS``. No coercion: a
    string, a float or a negative number used to be ``int()``-ed into a window that
    could lie in the past, which made the deferral a no-op.

    Raises:
        ValueError: the value is not an integer in range (message names the field).
    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"retention_months must be an integer number of months, got "
            f"{type(value).__name__}"
        )
    if not 0 <= value <= MAX_RETENTION_MONTHS:
        raise ValueError(
            f"retention_months must be between 0 and {MAX_RETENTION_MONTHS}, got {value}"
        )
    return value


def retention_months_source() -> str:
    """Where :func:`retention_months_from_env` takes its value from."""
    if os.environ.get(RETENTION_MONTHS_ENV, "").strip():
        return RETENTION_MONTHS_ENV
    return "default"


def retention_window_notice(months: int, *, from_option: bool) -> str:
    """One line naming the window in force and where it came from.

    Shown before a key can be destroyed: v0.122.0 ignored the variable in the CLI, so
    a short value left in an environment now takes effect, and that cannot be undone.
    """
    if from_option:
        source = "--retention-months"
    else:
        source = retention_months_source()
        if source == "default":
            source = "the default"
    return f"Retention window for destroying a key: {months} month(s), from {source}."


def retention_months_from_env() -> int:
    """Art.17(3)(b) retention window from ``NOVA_AI_ACT_RETENTION_MONTHS``.

    Unset or blank means the default. Any other value that is not a whole number
    in range is refused: falling back to a shorter window than the operator meant
    would destroy a key that cannot be recovered.

    Raises:
        ValueError: the value is not an integer in ``0..MAX_RETENTION_MONTHS``.
    """
    raw = os.environ.get(RETENTION_MONTHS_ENV, "").strip()
    if not raw:
        return DEFAULT_RETENTION_MONTHS
    try:
        return parse_retention_months(int(raw), default=DEFAULT_RETENTION_MONTHS)
    except ValueError:
        raise ValueError(
            f"{RETENTION_MONTHS_ENV}={raw[:32]!r} is not a whole number of months "
            f"between 0 and {MAX_RETENTION_MONTHS}; nothing was erased"
        ) from None


def erasure_audit_log_path() -> Path:
    """Path of the hash-chained audit log the ``erasure.request`` events ride on.

    Resolved at call time by :func:`novafabric.audit.resolve_audit_log_path`,
    so ``NOVAFABRIC_AUDIT_LOG_PATH`` / ``NOVAFABRIC_HOME`` redirect it.
    """
    return resolve_audit_log_path()


# ---------------------------------------------------------------------------
# Record model
# ---------------------------------------------------------------------------


class ErasureRequestRecord(BaseModel):
    """Frozen view of one ``erasure_requests`` row."""

    request_id: str = Field(..., description="ULID primary key")
    subject_id: str = Field(..., description="Plaintext data-subject id (rows/receipts only)")
    subject_sha256: str = Field(..., description="Hex SHA-256 of subject_id")
    capsule_ids: list[str] = Field(default_factory=list)
    reason: str = Field(default=DEFAULT_REASON)
    state: str = Field(..., description="PENDING | COMPLETED | DEFERRED | FAILED")
    requested_at: str = Field(..., description="ISO-8601 UTC")
    requested_by: str = Field(default="", description="serve token fingerprint / principal")
    executed_at: str | None = Field(default=None, description="ISO-8601 UTC; NULL while PENDING")
    receipt: dict[str, Any] | None = Field(
        default=None, description="Full receipt (success, deferred, or error receipt)"
    )
    receipt_sha256: str | None = Field(
        default=None, description="SHA-256 over the canonical receipt JSON bytes"
    )
    error_class: str | None = None
    error_detail: str | None = None

    model_config = {"frozen": True}

    def api_view(self) -> dict[str, Any]:
        """Hash-only row view for API responses (no top-level raw subject).

        The raw subject still appears *inside* success/deferred receipts —
        the spec allows it on the authenticated ``/status`` surface.
        """
        return {
            "request_id": self.request_id,
            "subject_sha256": self.subject_sha256,
            "state": self.state,
            "reason": self.reason,
            "requested_at": self.requested_at,
            "requested_by": self.requested_by,
            "executed_at": self.executed_at,
            "capsule_ids": list(self.capsule_ids),
            "receipt": self.receipt,
            "receipt_sha256": self.receipt_sha256,
            "error_class": self.error_class,
            "error_detail": self.error_detail,
        }


class UnreadableErasureRequest(BaseModel):
    """A row that cannot be read: it may be a request in any state, a completed one too.

    It holds only the stored values that have the form of an id or of a hash.
    """

    request_id: str | None = None
    subject_sha256: str | None = None
    #: Whose row it is, when the id and its hash agree; None when it may be anybody's.
    subject_id: str | None = Field(default=None, repr=False)
    state: str = STATE_UNKNOWN

    model_config = {"frozen": True}

    def may_be_of(self, subject_id: str) -> bool:
        return self.subject_id is None or self.subject_id == subject_id

    def api_view(self) -> dict[str, Any]:
        """The keys of :meth:`ErasureRequestRecord.api_view`; None is "not known"."""
        view: dict[str, Any] = dict.fromkeys(_API_KEYS)
        return {
            **view,
            "request_id": self.request_id,
            "subject_sha256": self.subject_sha256,
            "state": self.state,
        }


class ErasureListing(NamedTuple):
    """The rows that match, newest first, and what the list does not show."""

    requests: list[ErasureRequestRecord | UnreadableErasureRequest]
    #: More rows match than were asked for.
    truncated: bool
    #: How many rows of the queue may match and cannot be read, listed or not.
    unreadable: int


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS erasure_requests (
    request_id     TEXT PRIMARY KEY,
    subject_id     TEXT NOT NULL,
    subject_sha256 TEXT NOT NULL,
    capsule_ids    TEXT NOT NULL DEFAULT '[]',
    reason         TEXT NOT NULL DEFAULT 'gdpr_art_17',
    state          TEXT NOT NULL DEFAULT 'PENDING',
    requested_at   TEXT NOT NULL,
    requested_by   TEXT NOT NULL DEFAULT '',
    executed_at    TEXT,
    receipt_json   TEXT,
    receipt_sha256 TEXT,
    error_class    TEXT,
    error_detail   TEXT
);
CREATE INDEX IF NOT EXISTS idx_erasure_requests_subject_state
    ON erasure_requests (subject_id, state);
"""

_COLUMNS = (
    "request_id, subject_id, subject_sha256, capsule_ids, reason, state, "
    "requested_at, requested_by, executed_at, receipt_json, receipt_sha256, "
    "error_class, error_detail"
)

_API_KEYS = (
    "request_id", "subject_sha256", "state", "reason", "requested_at", "requested_by",
    "executed_at", "capsule_ids", "receipt", "receipt_sha256", "error_class", "error_detail",
)

_ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def read_row(row: tuple[Any, ...]) -> ErasureRequestRecord | UnreadableErasureRequest:
    """The request that a row of ``_COLUMNS`` holds, if all of it is what a queue writes.

    The connection needs ``text_factory = text_or_bytes``. No error or log says what is stored.
    """
    try:
        return _whole_row(row)
    except (ValueError, TypeError, RecursionError):
        request_id, subject_id, digest = row[:3]
        return UnreadableErasureRequest(
            request_id=_of_form(_ULID_RE, request_id),
            subject_sha256=_of_form(_SHA256_RE, digest),
            subject_id=(
                subject_id
                if isinstance(subject_id, str) and subject_sha256(subject_id) == digest
                else None
            ),
        )


def _of_form(form: re.Pattern[str], stored: object) -> str | None:
    return stored if isinstance(stored, str) and form.fullmatch(stored) else None


def _whole_row(row: tuple[Any, ...]) -> ErasureRequestRecord:
    """Raises ValueError, TypeError or RecursionError when the row is not a whole one."""
    receipt_raw = row[9]
    if not all(isinstance(value, str) for value in (*row[:7], row[7] or "")) or not all(
        value is None or isinstance(value, str) for value in (row[8], *row[10:])
    ):
        raise TypeError("a column has another type")
    request_id, subject_id, digest, capsule_ids, reason, state, requested_at = row[:7]
    executed_at, receipt_sha256 = row[8], row[10]
    if subject_sha256(subject_id) != digest:
        raise ValueError("the subject is not the one of the hash")
    if state != STATE_PENDING and state not in TERMINAL_STATES:
        raise ValueError("no such state")
    datetime.fromisoformat(requested_at)
    if executed_at is not None:
        datetime.fromisoformat(executed_at)
    if (executed_at is None) != (state == STATE_PENDING):
        raise ValueError("the state and the time of its execution do not agree")
    receipt: dict[str, Any] | None = None
    if state == STATE_COMPLETED:
        # The proof of the erasure: without it the row does not show that a key is gone.
        receipt = stored_json(receipt_raw, dict)
        if receipt_sha256_of(receipt) != receipt_sha256:
            raise ValueError("the receipt is not the one of the hash")
        if receipt.get("subject_id", subject_id) != subject_id:
            raise ValueError("the receipt is of another subject")
    elif receipt_raw:
        try:
            receipt = stored_json(receipt_raw, dict)
        except (ValueError, TypeError, RecursionError):
            receipt = {"kind": "unparseable_receipt"}
        # Only a completed erasure has one of these: see ErasureReceipt and execute_request.
        if "erased_at" in receipt or receipt.get("kind") == "already_erased":
            raise ValueError("the receipt says completed and the state does not")
    return ErasureRequestRecord(
        request_id=request_id,
        subject_id=subject_id,
        subject_sha256=digest,
        capsule_ids=stored_json(capsule_ids, list) if capsule_ids else [],
        reason=reason,
        state=state,
        requested_at=requested_at,
        requested_by=row[7] or "",
        executed_at=executed_at,
        receipt=receipt,
        receipt_sha256=receipt_sha256,
        error_class=row[11],
        error_detail=row[12],
    )


def all_rows(
    conn: sqlite3.Connection,
) -> Iterator[ErasureRequestRecord | UnreadableErasureRequest]:
    """Every row of the queue, newest first.

    A ``WHERE`` on a damaged column would leave its row out without a word.
    """
    conn.text_factory = text_or_bytes
    for row in conn.execute(
        f"SELECT {_COLUMNS} FROM erasure_requests ORDER BY request_id DESC"  # noqa: S608
    ):
        yield read_row(row)


class QueueMerge(NamedTuple):
    """What :func:`merge_queue` did."""

    added: int
    #: Requests that were open here and finished in the copy.
    finished: int
    #: Ids of requests that the two queues say different things about.
    conflicts: list[str]


def merge_queue(incoming: Path, into: Path) -> QueueMerge:
    """Add to the queue *into* the requests that *incoming*, a copy of a queue, has more of.

    A finished request is never changed, so a completed erasure is not undone. A
    request that *into* lacks is added; one that is open in *into* and finished in
    the copy is finished. Any other difference is returned as a conflict and left
    as *into* has it.

    Raises:
        sqlite3.Error: either file cannot be read as a queue, or *into* cannot be written.
    """

    def rows_of(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
        conn.text_factory = text_or_bytes
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'erasure_requests'"
        ).fetchone():
            return []
        return conn.execute(f"SELECT {_COLUMNS} FROM erasure_requests").fetchall()  # noqa: S608

    rows = read_database(incoming, rows_of)
    if not rows:
        return QueueMerge(0, 0, [])
    refuse_database_in_sealed_capsule(into)
    added = finished = 0
    conflicts: list[str] = []
    # mode=rw: a queue that is not there is an error here, never a new empty one.
    conn = sqlite3.connect(
        f"file:{quote(str(into.resolve()))}?mode=rw", uri=True, timeout=30, isolation_level=None
    )
    try:
        conn.text_factory = text_or_bytes
        conn.execute("BEGIN IMMEDIATE")  # closing without COMMIT rolls back
        mine = {
            row[0]: row
            for row in conn.execute(f"SELECT {_COLUMNS} FROM erasure_requests")  # noqa: S608
        }
        for row in rows:
            here = mine.get(row[0])
            if here == row:
                continue
            if here is not None:
                kept, copy = read_row(here), read_row(row)
                if isinstance(kept, ErasureRequestRecord) and kept.state in TERMINAL_STATES:
                    if (
                        isinstance(copy, UnreadableErasureRequest)
                        or copy.state == STATE_PENDING
                    ):
                        continue  # this queue is further on
                    conflicts.append(kept.request_id)
                    continue
                if not (
                    isinstance(kept, ErasureRequestRecord)
                    and isinstance(copy, ErasureRequestRecord)
                    and copy.state in TERMINAL_STATES
                ):
                    conflicts.append(kept.request_id or "no readable id")
                    continue
                finished += 1
            else:
                added += 1
            conn.execute(
                f"INSERT OR REPLACE INTO erasure_requests ({_COLUMNS}) "  # noqa: S608
                f"VALUES ({', '.join('?' * len(row))})",
                row,
            )
        conn.execute("COMMIT")
    finally:
        conn.close()
    return QueueMerge(added, finished, conflicts)


def _listing(
    conn: sqlite3.Connection, subject_id: str | None, state: str | None, limit: int
) -> ErasureListing:
    """A row that cannot be read matches every filter, except the subject that it is not."""
    requests: list[ErasureRequestRecord | UnreadableErasureRequest] = []
    matching = unreadable = 0
    for request in all_rows(conn):
        if isinstance(request, UnreadableErasureRequest):
            if subject_id is not None and not request.may_be_of(subject_id):
                continue
            unreadable += 1
        elif (subject_id is not None and request.subject_id != subject_id) or (
            state is not None and request.state != state
        ):
            continue
        matching += 1
        if matching <= limit:
            requests.append(request)
    return ErasureListing(requests, matching > limit, unreadable)


class ErasureQueue:
    """SQLite-backed persisted erasure-request queue (WAL, 0600 posture).

    Same concurrency posture as :class:`novafabric.pii.dek.DEKStore`:
    ``check_same_thread=False`` + a process-level lock; each mutation runs in
    an explicit transaction.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        refuse_database_in_sealed_capsule(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        prepare_private_database(db_path)  # 0600 before SQLite writes a byte
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
        ensure_wal(self._conn, what="erasure queue", required=False)
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.text_factory = text_or_bytes  # see read_row
        self._conn.executescript(_DDL)
        self._conn.commit()

    # -- writes ---------------------------------------------------------

    def create_request(
        self,
        *,
        subject_id: str,
        capsule_ids: list[str] | None = None,
        reason: str = DEFAULT_REASON,
        requested_by: str = "",
    ) -> ErasureRequestRecord:
        """Persist a new PENDING request (committed before any execution)."""
        request_id = new_ulid()
        requested_at = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO erasure_requests "
                "(request_id, subject_id, subject_sha256, capsule_ids, reason, "
                " state, requested_at, requested_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    request_id,
                    subject_id,
                    subject_sha256(subject_id),
                    json.dumps(list(capsule_ids or [])),
                    reason,
                    STATE_PENDING,
                    requested_at,
                    requested_by,
                ),
            )
        record = self.get(request_id)
        assert record is not None  # row committed just above
        logger.info(
            "erasure_request_created",
            extra={
                "event": "erasure_request_created",
                "request_id": request_id,
                "subject_sha256_prefix": record.subject_sha256[:12],
                "state": STATE_PENDING,
            },
        )
        return record

    def finalize(
        self,
        request_id: str,
        *,
        state: str,
        receipt: dict[str, Any] | None,
        error_class: str | None = None,
        error_detail: str | None = None,
    ) -> ErasureRequestRecord:
        """Transition a PENDING request to a terminal state with its receipt."""
        if state not in TERMINAL_STATES:
            raise ErasureQueueError(f"not a terminal state: {state!r}")
        if state == STATE_COMPLETED and receipt is None:
            raise ErasureQueueError("a completed request needs its receipt")
        receipt_json = canonical_receipt_json(receipt) if receipt is not None else None
        receipt_hash = receipt_sha256_of(receipt) if receipt is not None else None
        executed_at = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE erasure_requests SET state = ?, executed_at = ?, "
                "receipt_json = ?, receipt_sha256 = ?, error_class = ?, error_detail = ? "
                "WHERE request_id = ?",
                (
                    state,
                    executed_at,
                    receipt_json,
                    receipt_hash,
                    error_class,
                    error_detail,
                    request_id,
                ),
            )
            if cur.rowcount != 1:
                raise ErasureQueueError(f"unknown request_id: {request_id!r}")
        record = self.get(request_id)
        assert record is not None
        return record

    # -- reads ----------------------------------------------------------

    def get(self, request_id: str) -> ErasureRequestRecord | None:
        """The request, or None when the queue has none with that id.

        Raises:
            StoredRecordError: its row cannot be read, or there is none and the id of a row
                cannot be read.
        """
        cur = self._conn.execute(
            f"SELECT {_COLUMNS} FROM erasure_requests WHERE request_id = ?",  # noqa: S608
            (request_id,),
        )
        row = cur.fetchone()
        if row is None:
            if any(request.request_id is None for request in all_rows(self._conn)):
                raise StoredRecordError("the id of a stored erasure request cannot be read")
            return None
        request = read_row(row)
        if isinstance(request, UnreadableErasureRequest):
            raise StoredRecordError("a stored erasure request cannot be read")
        return request

    def find_pending(self, subject_id: str) -> ErasureRequestRecord | None:
        """Oldest PENDING request for *subject_id* (re-attach target, ADR-0210 D4).

        One that cannot be read is not found: a new request then erases the subject, and the
        damaged one stays as it is.
        """
        cur = self._conn.execute(
            f"SELECT {_COLUMNS} FROM erasure_requests "  # noqa: S608
            "WHERE subject_id = ? AND state = ? ORDER BY request_id ASC",
            (subject_id, STATE_PENDING),
        )
        return _first_whole(cur)

    def latest_completed(
        self, subject_id: str, *, exclude_request_id: str | None = None
    ) -> ErasureRequestRecord | None:
        """Most recent COMPLETED request for *subject_id* (already-erased proof).

        Raises:
            StoredRecordError: there is none, and a row that cannot be read may be one.
        """
        cur = self._conn.execute(
            f"SELECT {_COLUMNS} FROM erasure_requests "  # noqa: S608
            "WHERE subject_id = ? AND state = ? AND request_id != ? "
            "ORDER BY request_id DESC",
            (subject_id, STATE_COMPLETED, exclude_request_id or ""),
        )
        found = _first_whole(cur)
        if found is None and any(
            isinstance(request, UnreadableErasureRequest) and request.may_be_of(subject_id)
            for request in all_rows(self._conn)
        ):
            raise StoredRecordError(
                "there is no key for this subject, and a stored erasure request that may be "
                "theirs cannot be read, so whether their key was erased is not known"
            )
        return found

    def list_requests(
        self, *, subject_id: str | None = None, limit: int = 200
    ) -> list[ErasureRequestRecord | UnreadableErasureRequest]:
        """All requests, newest first; optional exact-match subject filter."""
        return self.listing(subject_id=subject_id, limit=limit).requests

    def listing(self, *, subject_id: str | None = None, limit: int = 200) -> ErasureListing:
        """:meth:`list_requests`, with what the list does not show."""
        return _listing(self._conn, subject_id, None, max(1, int(limit)))

    def close(self) -> None:
        self._conn.close()


def _first_whole(rows: Iterable[tuple[Any, ...]]) -> ErasureRequestRecord | None:
    for request in map(read_row, rows):
        if isinstance(request, ErasureRequestRecord):
            return request
    return None


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def erasure_db_path(home: Path | None = None) -> Path:
    """``$NOVAFABRIC_HOME/erasure.db`` (or *home*/erasure.db)."""
    if home is None:
        home = _nf_paths.nova_home()
    return home / "erasure.db"


def open_erasure_queue(home: Path | None = None) -> ErasureQueue:
    """Open the erasure queue at ``$NOVAFABRIC_HOME/erasure.db`` (or *home*)."""
    return ErasureQueue(erasure_db_path(home))


class ErasureQueueUnreadable(ErasureQueueError):
    """``erasure.db`` exists but could not be read; never an empty answer."""


#: Upper bound for one read-only listing (``nova pii erasure-queue list --limit``).
MAX_LIST_LIMIT = 10_000


def read_erasure_requests(
    db_path: Path,
    *,
    subject_id: str | None = None,
    state: str | None = None,
    limit: int = 200,
) -> ErasureListing:
    """Requests in an existing ``erasure.db``, newest first, opened **read-only**.

    Unlike :class:`ErasureQueue` this never creates, migrates or writes the
    database (ADR-0210 P2, ``nova pii erasure-queue list``): a listing must not
    leave a file behind on a home that never had a queue. The caller decides what
    an absent file means; an existing one that cannot be read raises.

    A partial list is said to be partial: *truncated* is True when more matching rows
    exist than *limit*, and *unreadable* counts the rows that may match and cannot be
    read. Such a row is listed too, in the state ``UNKNOWN``.

    Raises:
        ValueError: *limit* is outside ``1..MAX_LIST_LIMIT``.
        ErasureQueueUnreadable: the file cannot be listed as a request queue
            (not a SQLite database, no ``erasure_requests`` table). The message
            names the file, never a subject.
    """
    if not 1 <= limit <= MAX_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIST_LIMIT}, got {limit}")
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise ErasureQueueUnreadable(
            f"cannot open {db_path} read-only: {type(exc).__name__}: {exc}"
        ) from None
    try:
        return _listing(conn, subject_id, state, limit)
    except sqlite3.Error as exc:
        raise ErasureQueueUnreadable(
            f"cannot read the erasure queue in {db_path}: {type(exc).__name__}: {exc}"
        ) from None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Synchronous execution (the one code path — CLI parity)
# ---------------------------------------------------------------------------


def _write_receipt_file(
    receipt_dir: Path, record: ErasureRequestRecord
) -> str | None:
    """Persist the receipt under the retention receipt directory (best-effort).

    Naming matches ``retention/actions.py::_write_receipt`` so ADR-0181
    restore-time crypto-shred replay can resolve subjects from the file.
    A file-write failure never un-does a completed erasure: it is logged
    (hash-only) and the row's ``receipt_json`` remains the durable record.
    """
    if record.receipt is None:  # pragma: no cover - defensive
        return None
    suffix = {
        STATE_DEFERRED: "deferred.receipt.json",
        STATE_HELD: "held.receipt.json",
    }.get(record.state, "receipt.json")
    path = receipt_dir / f"{record.request_id}.{suffix}"
    try:
        receipt_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(record.receipt, indent=2, sort_keys=True) + "\n"
        atomic_write_bytes(path, text.encode("utf-8"), mode=0o600)  # names the subject
    except OSError as exc:
        logger.warning(
            "erasure_receipt_file_write_failed",
            extra={
                "event": "erasure_receipt_file_write_failed",
                "request_id": record.request_id,
                "subject_sha256_prefix": record.subject_sha256[:12],
                "error": str(exc),
            },
        )
        return None
    return str(path)


def _finalize_failed(
    queue: ErasureQueue, record: ErasureRequestRecord, error_class: str, exc: Exception
) -> ErasureRequestRecord:
    detail = sanitize_error_detail(str(exc), record.subject_id)
    final = queue.finalize(
        record.request_id,
        state=STATE_FAILED,
        receipt={"kind": "error", "error_class": error_class, "error_detail": detail},
        error_class=error_class,
        error_detail=detail,
    )
    logger.warning(
        "erasure_request_failed",
        extra={
            "event": "erasure_request_failed",
            "request_id": final.request_id,
            "subject_sha256_prefix": record.subject_sha256[:12],
            "error_class": error_class,
        },
    )
    return final


def key_text_may_remain(record: ErasureRequestRecord | UnreadableErasureRequest) -> bool:
    """Whether the receipt of *record* says that the text of the destroyed key may remain."""
    receipt = record.receipt if isinstance(record, ErasureRequestRecord) else None
    return bool(receipt and receipt.get("key_text_may_remain") is True)


def key_copies_may_remain(record: ErasureRequestRecord | UnreadableErasureRequest) -> int:
    """How many copies of key rows the receipt of *record* says may still hold a key."""
    receipt = record.receipt if isinstance(record, ErasureRequestRecord) else None
    count = receipt.get("key_copies_may_remain") if receipt else None
    return count if isinstance(count, int) else 0


def execute_request(
    queue: ErasureQueue,
    record: ErasureRequestRecord,
    *,
    home: Path,
    retention_months: int | None = None,
    hold_roots: Iterable[Path] = (),
    noted: NoteErasure | None = None,
) -> ErasureRequestRecord:
    """Execute one PENDING request synchronously through ``DEKStore.erase_subject``.

    Identical machinery call to ``nova pii erase`` (ADR-0069).  Outcome
    mapping per ADR-0210 D3 (fail-closed — every exception ends in FAILED):

    - ``ErasureReceipt``           -> COMPLETED (receipt verbatim)
    - ``ErasureDeferredReceipt``   -> DEFERRED (receipt verbatim)
    - ``ErasureHeldReceipt``       -> HELD (legal hold, DEK retained; receipt verbatim)
    - ``KeyError`` + prior COMPLETED row -> COMPLETED (``already_erased``)
    - ``KeyError``, no prior completion  -> FAILED (``subject_not_found``)
    - ``KeyError``, a row that may be one cannot be read -> FAILED (``StoredRecordError``)
    - any other exception          -> FAILED (error receipt, sanitized detail)

    The store keeps a note of an erasure, in the transaction that destroys the key, until the
    row holds the receipt. With *noted* it keeps it longer: the caller writes the
    ``erasure.request`` audit entry with ``noted.record_id``, and then drops the note
    (``drop_erasure_note``).
    """
    if record.state != STATE_PENDING:
        return record  # terminal already — nothing to (re-)execute
    note = noted or NoteErasure(
        actor=f"dashboard:{record.requested_by}",
        via="POST /api/compliance/erasure/request",
    )
    hash_prefix = record.subject_sha256[:12]
    receipt_dir = home / "evidence" / "erasure"

    try:
        if retention_months is None:
            retention_months = retention_months_from_env()
        dek_store = open_dek_store(home)
        try:
            result = dek_store.erase_subject(
                subject_id=record.subject_id,
                capsule_ids=list(record.capsule_ids),
                retention_months=retention_months,
                hold_roots=hold_roots,
                before_destroy=note,
            )
        finally:
            dek_store.close()
    except KeyError as exc:
        try:
            prior = queue.latest_completed(
                record.subject_id, exclude_request_id=record.request_id
            )
        except StoredRecordError as unreadable:
            return _finalize_failed(queue, record, type(unreadable).__name__, unreadable)
        if prior is not None:
            receipt: dict[str, Any] = {
                "kind": "already_erased",
                "prior_request_id": prior.request_id,
                "prior_receipt_sha256": prior.receipt_sha256,
            }
            # The key destroyed then, so a restore can match this record too.
            for name in ("dek_fingerprint", "other_dek_fingerprints"):
                if value := (prior.receipt or {}).get(name):
                    receipt[name] = value
            if key_text_may_remain(prior):  # nothing shows that it was cleared since
                receipt["key_text_may_remain"] = True
            if unchecked := getattr(exc, "count", 0):  # UncheckedKeyCopiesError
                receipt["key_copies_may_remain"] = unchecked
            final = queue.finalize(
                record.request_id, state=STATE_COMPLETED, receipt=receipt
            )
            _write_receipt_file(receipt_dir, final)
            logger.info(
                "erasure_request_completed",
                extra={
                    "event": "erasure_request_completed",
                    "request_id": final.request_id,
                    "subject_sha256_prefix": hash_prefix,
                    "outcome": "already_erased",
                },
            )
            return final
        why = "row_copies_unchecked" if getattr(exc, "count", 0) else "subject_not_found"
        return _finalize_failed(queue, record, why, exc)
    except Exception as exc:  # noqa: BLE001 — fail-closed: FAILED, never PENDING
        return _finalize_failed(queue, record, type(exc).__name__, exc)

    receipt = json.loads(result.model_dump_json())
    if isinstance(result, ErasureHeldReceipt):
        state = STATE_HELD
    elif isinstance(result, ErasureDeferredReceipt):
        state = STATE_DEFERRED
    else:
        state = STATE_COMPLETED
    final = queue.finalize(record.request_id, state=state, receipt=receipt)
    _write_receipt_file(receipt_dir, final)
    if noted is None:
        drop_erasure_note(home, note.record_id)
    event = f"erasure_request_{state.lower()}"
    logger.info(
        event,
        extra={
            "event": event,
            "request_id": final.request_id,
            "subject_sha256_prefix": hash_prefix,
            "state": state,
        },
    )
    return final
