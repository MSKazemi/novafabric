"""The record of an erasure: a hash-only ``erasure.request`` audit entry (ADR-0210).

``nova pii erase`` always wrote one; ``POST /api/compliance/pii/erase`` in
``nova serve`` wrote none, so an Art.17 erasure through the dashboard left no
record in the hash-chained log (review serve-04). Both now call
:func:`audit_erasure`.

The subject never enters the log, and neither does a bare hash of it: subject ids
are emails and user ids, and ``sha256("alice@example.com")`` is reversed by a
dictionary in seconds — in a log that cannot be edited after the erasure it
records, and that is shipped to SIEM (review compliance-privacy-15, EDPB 01/2025).
The entry carries :func:`subject_audit_ref` instead: the HMAC keyed with
``NOVA_PII_PEPPER``, the same subject reference the redaction manifest uses, or
nothing when no pepper is configured.

The entry is written after the key is gone. So that no key goes without a record, the command,
the REST routes and the queue pass :class:`NoteErasure` to ``DEKStore.erase_subject``: the store
keeps the note in ``dek.db``, in the transaction that destroys the key, until the entry is
written. :func:`record_pending_erasures` writes the entries of the notes that are left.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from novafabric.audit import AuditLog
    from novafabric.pii.dek.store import (
        DEKStore,
        ErasureDeferredReceipt,
        ErasureHeldReceipt,
        ErasureReceipt,
    )

logger = logging.getLogger(__name__)


#: Environment variable holding the HMAC pepper (ADR-0314).
PEPPER_ENV = "NOVA_PII_PEPPER"


def subject_audit_ref(subject_id: str) -> str | None:
    """``sha256:<hex>`` HMAC of *subject_id* keyed with ``NOVA_PII_PEPPER``; ``None`` without it.

    Correlates with the capsule redaction manifest's subject reference for an
    operator who holds the pepper; reveals nothing to a reader who does not.
    """
    pepper = os.environ.get(PEPPER_ENV, "")
    if not pepper:
        return None
    from novafabric.pii.envelope import subject_ref

    return subject_ref(pepper.encode("utf-8"), subject_id)


def named_fingerprints(data: Mapping[str, object]) -> list[str]:
    """The keys that a receipt or an audit entry's details name as destroyed."""
    others = data.get("other_dek_fingerprints")
    named = [data.get("dek_fingerprint"), *(others if isinstance(others, list) else [])]
    return [name for name in named if isinstance(name, str)]


class ErasureNote(BaseModel):
    """What ``dek.db`` keeps beside the receipt of an erasure that is not on record yet.

    It shares the table with the notes of retention shreds, whose record is another model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_id: str
    note: Literal["erasure.request"]
    actor: str
    via: str


def read_erasure_note(record_json: str | bytes) -> ErasureNote | None:
    """*record_json* as the note of an erasure; None when it is another note, or damaged."""
    try:
        return ErasureNote.model_validate_json(record_json)
    except ValueError:  # its text is not shown: it can name the subject
        return None


class NoteErasure:
    """A ``before_destroy`` of ``erase_subject`` that has the store keep a note."""

    def __init__(self, *, actor: str, via: str) -> None:
        self.actor = actor
        self.via = via
        #: Of the note, once the store asked for it.
        self.record_id: str | None = None

    def __call__(self, _: ErasureReceipt) -> tuple[str, str]:
        note = ErasureNote(
            record_id=uuid.uuid4().hex, note="erasure.request", actor=self.actor, via=self.via
        )
        self.record_id = note.record_id
        return note.record_id, note.model_dump_json()


def drop_erasure_note(home: Path, record_id: str | None) -> None:
    """Drop the note of an erasure whose audit entry is written.

    Never raises: the erasure happened. A note that stays is found on record the next time.
    """
    if record_id is None:
        return
    from novafabric.pii.dek.store import open_dek_store

    try:
        store = open_dek_store(home)
        try:
            store.forget_erasure(record_id)
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 - see above
        logger.warning(
            "erasure_note_not_dropped",
            extra={"event": "erasure_note_not_dropped", "error": type(exc).__name__},
        )


def record_pending_erasures(store: DEKStore, audit: AuditLog) -> tuple[int, int]:
    """Write the audit entries of the erasures that are noted in *store* and not on record.

    One whose entry is there already loses its note only. Its entry is the one with the note's
    ``record_id``: an entry that names the same key can be of an earlier destruction, of a
    copy that stayed or of a key that a restore brought back. The notes of retention shreds
    are left to the sweep.

    Returns:
        How many entries were written, and how many could not be.

    Raises:
        sqlite3.Error, OSError: the notes or the audit log cannot be read.
    """
    from novafabric.audit import AuditEventType
    from novafabric.pii.dek.store import ErasureReceipt

    pending = []
    for record_id, receipt_json, record_json in store.unrecorded_erasures():
        note = read_erasure_note(record_json)
        if note is None or note.record_id != record_id:
            continue
        try:
            pending.append((note, ErasureReceipt.model_validate_json(receipt_json)))
        except ValueError:  # the sweep names it; its text can name the subject
            continue
    if not pending:
        return 0, 0
    ids: set[object] = set()
    for entry in audit.select([AuditEventType.ERASURE_REQUEST]):
        details = entry.get("details")
        if isinstance(details, dict) and details.get("state") == "COMPLETED":
            ids.add(details.get("record_id"))
    written = left = 0
    for note, receipt in pending:
        try:
            if note.record_id not in ids:
                audit_erasure(
                    receipt.subject_id, receipt, actor=note.actor, via=note.via,
                    record_id=note.record_id, audit=audit,
                )
                written += 1
            store.forget_erasure(note.record_id)
        except Exception as exc:  # noqa: BLE001 - the note stays for the next time
            left += 1
            logger.warning(
                "erasure_still_not_on_record",
                extra={"event": "erasure_still_not_on_record", "error": type(exc).__name__},
            )
    return written, left


def settle_erasure_notes(home: Path) -> None:
    """:func:`record_pending_erasures` for the key store of *home*, before or after an erasure.

    Never raises, and makes no key store: what cannot be done now is done the next time.
    """
    from novafabric.audit import AuditLog, resolve_audit_log_path
    from novafabric.pii.dek.store import has_unrecorded_erasures, open_dek_store

    try:
        if not has_unrecorded_erasures(home / "dek.db"):
            return
        store = open_dek_store(home)
        try:
            record_pending_erasures(store, AuditLog(resolve_audit_log_path()))
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 - it must not stop the erasure that was asked for
        logger.warning(
            "erasure_notes_not_settled",
            extra={"event": "erasure_notes_not_settled", "error": type(exc).__name__},
        )


def audit_erasure(
    subject_id: str,
    result: ErasureReceipt | ErasureDeferredReceipt | ErasureHeldReceipt,
    *,
    actor: str,
    via: str,
    record_id: str | None = None,
    audit: AuditLog | None = None,
) -> None:
    """Append the ``erasure.request`` entry for one erasure outcome.

    *via* names the surface (``nova pii erase``, ``POST /api/compliance/pii/erase``);
    *actor* is who asked (``cli-user``, or a serve token fingerprint). *record_id* is that of
    the note that ``dek.db`` keeps of the erasure; *audit* is the log, else the configured one.

    Raises:
        Exception: whatever :meth:`novafabric.audit.AuditLog.append` raises; the
            caller decides how to report a record that could not be written.
    """
    from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
    from novafabric.pii.dek.store import ErasureDeferredReceipt, ErasureReceipt

    extra: dict[str, object]
    if isinstance(result, ErasureReceipt):
        state, extra = "COMPLETED", {"capsule_ids": list(result.capsule_ids_affected)}
        if result.dek_fingerprint is not None:
            # Names the destroyed key, never the subject: restore replays it (ADR-0181 D4).
            extra["dek_fingerprint"] = result.dek_fingerprint
        if result.other_dek_fingerprints:
            extra["other_dek_fingerprints"] = list(result.other_dek_fingerprints)
        if record_id is not None:
            extra["record_id"] = record_id
        if result.unreadable_keys is not None:  # each may be a further key of the subject
            extra["unreadable_keys"] = result.unreadable_keys
        if result.key_text_may_remain:
            extra["key_text_may_remain"] = True
        if result.key_copies_may_remain:
            extra["key_copies_may_remain"] = result.key_copies_may_remain
    elif isinstance(result, ErasureDeferredReceipt):
        state, extra = "DEFERRED", {"earliest_erasure_at": result.earliest_erasure_at.isoformat()}
    else:
        state, extra = "HELD", {
            "hold_ids": [h.hold_id for h in result.holds],
            "held_capsule_ids": [c.capsule_id for c in result.held_capsules],
            "dek_retained": True,
        }
    ref = subject_audit_ref(subject_id)
    receipt_sha256 = hashlib.sha256(result.model_dump_json().encode("utf-8")).hexdigest()
    (audit or AuditLog(resolve_audit_log_path())).append(
        event_type=AuditEventType.ERASURE_REQUEST,
        actor=actor,
        resource_id=ref[:19] if ref else f"erasure-receipt:sha256:{receipt_sha256[:12]}",
        details={
            "via": via,
            "subject_ref": ref,
            "state": state,
            "receipt_sha256": receipt_sha256,
            **extra,
        },
    )
