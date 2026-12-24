"""Filesystem-backed store for promote proposal and approval bundles."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric._decode_error import without_document
from novafabric._safe_path import (
    atomic_write_bytes,
    fsync_dir,
    fsync_file,
    is_safe_path_segment,
)
from novafabric.promote.bypass_notify import (
    BypassEvent,
    BypassNotifier,
    build_notifier_from_env,
    channel_names,
    dispatch_bypass_event,
)
from novafabric.promote.exceptions import (
    BundleNotFoundError,
    BypassAuditError,
    BypassStoreError,
    DamagedBundleError,
    UnsafeBundleIdError,
)
from novafabric.promote.state_migration import copy_new

if TYPE_CHECKING:
    from novafabric.audit import AuditLog

try:
    import fcntl
except ImportError:  # pragma: no cover - not a POSIX system
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

#: Holds the approvals a later approval of the same proposal replaced.
REPLACED_APPROVALS = "approval-replaced"


@dataclass(frozen=True)
class ReplacedApproval:
    """An approval kept after a later one of the same proposal took its place.

    ``approval_uuid`` is ``None`` when the file does not name one, and ``envelope`` is
    ``None`` when it holds no readable envelope. Neither is checked: the signature is
    the caller's to verify.
    """

    proposal_uuid: str
    approval_uuid: str | None
    envelope: bytes | None
    path: Path


def _approval_uuid_of(data: bytes) -> str | None:
    """The ``approval_uuid`` stored in the approval file *data*, if it is a UUID."""
    try:
        return str(uuid.UUID(json.loads(data)["approval_uuid"]))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


@contextmanager
def _one_writer(folder: Path) -> Iterator[None]:
    """Let one approval at a time replace a file in *folder*, across processes.

    Without it two approvals that replace the same file at once both keep the older
    one, and one of the two new ones is lost. A file system without locks gives none.
    """
    if fcntl is None:  # pragma: no cover - not a POSIX system
        yield
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            logger.warning(
                "approvals in %s are replaced without a lock: %s", folder, type(exc).__name__
            )
        yield
    finally:
        os.close(fd)


def _read_bundle_field(path: Path, field: str, what: str) -> str:
    """The string *field* of the bundle file at *path*; *what* names it in the error.

    Raises:
        DamagedBundleError: the file cannot be read, is not a JSON object, or does
            not hold *field* as a string.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))[field]
        if not isinstance(value, str):
            raise TypeError(f"{field} is not a string")
        value.encode("utf-8")
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise DamagedBundleError(
            f"{what} is damaged: its {field!r} cannot be read ({type(exc).__name__})"
        ) from without_document(exc)
    return value


def audit_log_damage(audit_log: AuditLog) -> str | None:
    """Why *audit_log* does not verify, or ``None`` when it does or does not exist yet.

    Names the number of problems and the first line, never what the log holds.
    Raises ``OSError`` when the log cannot be read.
    """
    errors = audit_log.verify()
    if not errors:
        return None
    where = errors[0].partition(":")[0]  # the rest can quote the entry
    return f"the audit log does not verify ({len(errors)} problem(s), the first on {where})"


def _require_intact_audit_log(capsule_id: str) -> None:
    """Refuse a bypass that verification would never honour.

    A damaged log vouches for no bypass, and later entries do not heal it.

    Raises:
        BypassAuditError: the audit log cannot be read or does not verify.
    """
    from novafabric.audit import AuditLog, resolve_audit_log_path  # noqa: PLC0415

    try:
        damage = audit_log_damage(AuditLog(resolve_audit_log_path()))
    except (OSError, ValueError, RecursionError) as exc:
        logger.error(
            "bypass refused: the audit log could not be read: %s",
            type(exc).__name__,
            extra={"capsule_id": capsule_id},
        )
        raise BypassAuditError(
            f"bypass refused: the audit log could not be read ({type(exc).__name__}); "
            "nothing was stored"
        ) from exc
    if damage is not None:
        logger.error("bypass refused: %s", damage, extra={"capsule_id": capsule_id})
        raise BypassAuditError(
            f"bypass refused: {damage}, so no bypass would count; nothing was stored. "
            "Keep the damaged log as evidence, start a new one and create the bypass again"
        )


def _audit_bypass_created(
    *,
    capsule_id: str,
    bypass_uuid: str,
    valid_until: str,
    envelope_bytes: bytes,
    actor: str,
    surface: str,
    authorized_by: str | None,
    channels: list[str],
) -> None:
    """Append the ``seal.bypass.create`` entry; raise :class:`BypassAuditError` if it fails.

    The log path comes from :func:`novafabric.audit.resolve_audit_log_path` at call
    time, like every other writer of the hash-chained log.
    """
    from novafabric.audit import (  # noqa: PLC0415 — keep the store import-light
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    details: dict[str, object] = {
        "bypass_uuid": bypass_uuid,
        "valid_until": valid_until,
        "envelope_sha256": hashlib.sha256(envelope_bytes).hexdigest(),
        "notification_channels": channels,
        "surface": surface,
    }
    if authorized_by is not None:
        details["authorized_by"] = authorized_by
    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.SEAL_BYPASS_CREATE,
            actor=actor,
            resource_id=capsule_id,
            details=details,
        )
    except Exception as exc:
        logger.error(
            "bypass refused: its audit entry could not be written: %s",
            type(exc).__name__,
            extra={"capsule_id": capsule_id, "bypass_uuid": bypass_uuid},
        )
        raise BypassAuditError(
            "bypass refused: the audit log could not be written "
            f"({type(exc).__name__}); nothing was stored"
        ) from exc


def _audit_bypass_aborted(
    *, capsule_id: str, bypass_uuid: str, actor: str, surface: str, error: BaseException
) -> bool:
    """Append the compensating ``seal.bypass.abort`` entry; ``False`` if it fails.

    Best effort: the bypass is already refused, so a failure here is logged at
    ERROR and reported to the caller, never raised in place of the refusal.
    """
    from novafabric.audit import (  # noqa: PLC0415 — keep the store import-light
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.SEAL_BYPASS_ABORT,
            actor=actor,
            resource_id=capsule_id,
            details={
                "bypass_uuid": bypass_uuid,
                "reason": "store_failed",
                "error": type(error).__name__,
                "surface": surface,
            },
        )
    except Exception as exc:
        logger.error(
            "bypass %s: its seal.bypass.abort entry could not be written (%s); the "
            "audit log shows a seal.bypass.create for a bypass that was never stored",
            bypass_uuid,
            type(exc).__name__,
            extra={"capsule_id": capsule_id, "bypass_uuid": bypass_uuid},
        )
        return False
    return True


def _names_a_stored_bundle(*ids: str) -> bool:
    """True when every id can name a directory or file of the store: one safe path segment.

    A read with any other id (``..``, a separator, an absolute path, NUL) finds
    nothing, so a request-supplied id can never reach a file outside the store.
    """
    return all(is_safe_path_segment(i) for i in ids)


def _require_store_ids(**ids: str) -> None:
    """Raise :class:`UnsafeBundleIdError` unless every id is one safe path segment.

    Writers call it before anything is created, staged or audited.
    """
    for field, value in ids.items():
        if not is_safe_path_segment(value):
            raise UnsafeBundleIdError(
                f"{field} {value!r} is not a run id: it must be one name without "
                "'/', '\\' or '..', not a path to the capsule"
            )


class PromoteBundleStore:
    """Stores proposal and approval DSSE envelopes on the local filesystem.

    Directory layout::

        {base_dir}/promote/{capsule_id}/proposal/{uuid}.json
        {base_dir}/promote/{capsule_id}/approval/{proposal_uuid}.json
        {base_dir}/promote/{capsule_id}/approval-replaced/{proposal_uuid}.{approval_uuid}.json

    ``approval/`` holds the approval that counts, one per proposal. A later approval of
    the same proposal takes its place, and the earlier file is kept unchanged under
    ``approval-replaced/``, which no check reads: see :meth:`replaced_approvals`.

    ``capsule_id`` is the capsule's run id and every UUID one name: an id that is
    not one safe path segment is refused by the writers
    (:class:`~novafabric.promote.exceptions.UnsafeBundleIdError`) and finds nothing
    in the readers, so no id reaches a file outside ``{base_dir}/promote``.

    *fallback_dirs* are read and never written: each read takes the first directory,
    ``base_dir`` first, that holds the file, and the listings are their union.
    """

    def __init__(
        self,
        base_dir: Path,
        notifier: BypassNotifier | None = None,
        *,
        fallback_dirs: Sequence[Path] = (),
    ) -> None:
        self._base = base_dir
        self._read_bases = (base_dir, *fallback_dirs)
        # Default: the channels NOVA_BYPASS_NOTIFY_FILE / _WEBHOOK configure (audit
        # H3 — the default was a no-op, so no bypass ever notified anyone).
        self._notifier: BypassNotifier = (
            notifier if notifier is not None else build_notifier_from_env()
        )

    def _proposal_path(self, capsule_id: str, proposal_uuid: str) -> Path:
        return self._base / "promote" / capsule_id / "proposal" / f"{proposal_uuid}.json"

    def _approval_path(self, capsule_id: str, proposal_uuid: str) -> Path:
        return self._base / "promote" / capsule_id / "approval" / f"{proposal_uuid}.json"

    def approval_path(self, capsule_id: str, proposal_uuid: str) -> Path:
        """Where :meth:`put_approval` stores the approval for *proposal_uuid*.

        Keyed by the proposal it approves, not by the approval's own UUID. For
        evidence that must point at the stored bundle (L21).
        """
        return self._approval_path(capsule_id, proposal_uuid)

    def bypass_path(self, capsule_id: str, bypass_uuid: str) -> Path:
        """Where :meth:`put_bypass` stores the bypass *bypass_uuid* (L21)."""
        return self._bypass_dir(capsule_id) / f"{bypass_uuid}.json"

    def _find(self, capsule_id: str, kind: str, name: str) -> Path | None:
        """The stored file ``<kind>/<name>.json`` of *capsule_id*, or ``None``."""
        if not _names_a_stored_bundle(capsule_id, name):
            return None
        for base in self._read_bases:
            path = base / "promote" / capsule_id / kind / f"{name}.json"
            if path.exists():
                return path
        return None

    def _list(self, capsule_id: str, kind: str) -> list[str]:
        """Sorted names of the *kind* files stored for *capsule_id*."""
        if not _names_a_stored_bundle(capsule_id):
            return []
        names: set[str] = set()
        for base in self._read_bases:
            folder = base / "promote" / capsule_id / kind
            if folder.exists():
                names.update(path.stem for path in folder.glob("*.json"))
        return sorted(names)

    # ------------------------------------------------------------------
    # Proposal
    # ------------------------------------------------------------------

    def put_proposal(self, capsule_id: str, envelope_bytes: bytes) -> str:
        """Write a proposal envelope; return the generated UUID.

        Raises:
            UnsafeBundleIdError: *capsule_id* is not one safe path segment (a run id).
        """
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(self._base)
        _require_store_ids(capsule_id=capsule_id)
        proposal_uuid = str(uuid.uuid4())
        path = self._proposal_path(capsule_id, proposal_uuid)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"envelope": envelope_bytes.decode("utf-8")}
        atomic_write_bytes(path, json.dumps(doc).encode("utf-8"), mode=None)
        return proposal_uuid

    def get_proposal(self, capsule_id: str, proposal_uuid: str) -> bytes:
        """Read a proposal envelope; raises BundleNotFoundError or DamagedBundleError."""
        path = self._find(capsule_id, "proposal", proposal_uuid)
        if path is None:
            raise BundleNotFoundError(
                f"Proposal bundle not found: capsule={capsule_id!r} uuid={proposal_uuid!r}"
            )
        return _read_bundle_field(
            path, "envelope", f"Proposal bundle capsule={capsule_id!r} uuid={proposal_uuid!r}"
        ).encode("utf-8")

    def list_proposals(self, capsule_id: str) -> list[str]:
        """Return sorted list of proposal UUIDs for *capsule_id*."""
        return self._list(capsule_id, "proposal")

    # ------------------------------------------------------------------
    # Approval
    # ------------------------------------------------------------------

    def put_approval(
        self,
        capsule_id: str,
        envelope_bytes: bytes,
        proposal_uuid: str,
    ) -> str:
        """Write an approval envelope linked to *proposal_uuid*; return the approval UUID.

        An approval already stored for the proposal is kept first (see the class
        docstring), whatever it holds; if it cannot be, nothing is written.

        Raises:
            UnsafeBundleIdError: *capsule_id* or *proposal_uuid* is not one safe path segment.
            OSError: the earlier approval could not be kept, or the new one not written.
        """
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(self._base)
        _require_store_ids(capsule_id=capsule_id, proposal_uuid=proposal_uuid)
        approval_uuid = str(uuid.uuid4())
        path = self._approval_path(capsule_id, proposal_uuid)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "envelope": envelope_bytes.decode("utf-8"),
            "approval_uuid": approval_uuid,
        }
        with _one_writer(path.parent):
            self._keep_approval(path, capsule_id, proposal_uuid)
            # Atomic: a second approval replaces this file, and a write that stops
            # part way must leave the stored approval readable.
            atomic_write_bytes(path, json.dumps(doc).encode("utf-8"), mode=None)
        return approval_uuid

    def _keep_approval(self, path: Path, capsule_id: str, proposal_uuid: str) -> None:
        """Copy the approval file at *path*, if there is one, to ``approval-replaced/``."""
        try:
            data = path.read_bytes()
            mode = stat.S_IMODE(path.stat().st_mode)
        except FileNotFoundError:
            return
        digest = f"sha256-{hashlib.sha256(data).hexdigest()}"
        folder = self._base / "promote" / capsule_id / REPLACED_APPROVALS
        # The second name is for a file that names no approval, or the id of another one.
        for name in (_approval_uuid_of(data) or digest, digest):
            kept = folder / f"{proposal_uuid}.{name}.json"
            try:
                copy_new(data, mode, kept)
                return
            except FileExistsError:
                if kept.read_bytes() == data:
                    return
        raise FileExistsError(f"the earlier approval of {proposal_uuid} could not be kept")

    def replaced_approvals(self, capsule_id: str) -> list[ReplacedApproval]:
        """The approvals of *capsule_id* that a later approval replaced, for every proposal.

        They are history: no check of a promotion reads them. An approval in a fallback
        directory that a different one in an earlier directory hides is one of them. The
        same file in two directories is listed once, and a file that cannot be read is
        listed without an envelope.
        """
        found: list[ReplacedApproval] = []
        seen: set[tuple[str, bytes]] = set()
        for proposal_uuid in self._list(capsule_id, "approval"):
            current = self._find(capsule_id, "approval", proposal_uuid)
            if current is not None:
                try:
                    seen.add((proposal_uuid, current.read_bytes()))
                except OSError:
                    continue  # get_approval reports the damaged current file
        for base in self._read_bases:
            for kind in (REPLACED_APPROVALS, "approval"):
                folder = base / "promote" / capsule_id / kind
                if not _names_a_stored_bundle(capsule_id) or not folder.is_dir():
                    continue
                for path in sorted(folder.glob("*.json")):
                    kept = kind == REPLACED_APPROVALS
                    proposal_uuid = path.stem.rpartition(".")[0] if kept else path.stem
                    if not kept and path == self._find(capsule_id, "approval", proposal_uuid):
                        continue
                    try:
                        data = path.read_bytes()
                    except OSError:
                        found.append(ReplacedApproval(proposal_uuid, None, None, path))
                        continue
                    if (proposal_uuid, data) in seen:
                        continue
                    seen.add((proposal_uuid, data))
                    try:
                        envelope = _read_bundle_field(path, "envelope", path.name).encode("utf-8")
                    except DamagedBundleError:
                        envelope = None
                    found.append(
                        ReplacedApproval(proposal_uuid, _approval_uuid_of(data), envelope, path)
                    )
        return found

    def get_approval(self, capsule_id: str, proposal_uuid: str) -> bytes:
        """Read approval envelope for *proposal_uuid*.

        Raises:
            BundleNotFoundError: there is none.
            DamagedBundleError: there is one and it cannot be read.
        """
        path = self._find(capsule_id, "approval", proposal_uuid)
        if path is None:
            raise BundleNotFoundError(
                f"Approval bundle not found: capsule={capsule_id!r} proposal={proposal_uuid!r}"
            )
        return _read_bundle_field(
            path,
            "envelope",
            f"Approval bundle capsule={capsule_id!r} proposal={proposal_uuid!r}",
        ).encode("utf-8")

    # ------------------------------------------------------------------
    # Bypass
    # ------------------------------------------------------------------

    def _bypass_dir(self, capsule_id: str) -> Path:
        return self._base / "promote" / capsule_id / "bypass"

    def notification_channels(self) -> list[str]:
        """The bypass notification channels this store will deliver to.

        Callers sign this list into the bypass predicate (``notification_sent_to``)
        *before* :meth:`put_bypass` delivers, so the signature covers the
        configuration, never a claimed delivery. Webhooks appear as
        ``webhook:scheme://host[:port]`` (no path, query or credential).
        """
        return channel_names(self._notifier)

    def put_bypass(
        self,
        capsule_id: str,
        envelope_bytes: bytes,
        valid_until: str,
        *,
        actor: str = "unspecified",
        surface: str = "api",
        authorized_by: str | None = None,
        recipients: list[str] | None = None,
    ) -> str:
        """Store a bypass envelope, audit it, then notify; return the generated UUID.

        Before anything is written, the audit log must verify, else
        :class:`BypassAuditError` is raised: verification honours no bypass while the
        log is damaged, so a new one would be reported as created and never count.

        Order, and why:

        1. The bundle is written to a temporary file the store never lists.
        2. A ``seal.bypass.create`` entry is appended to the hash-chained audit log.
           If that fails, the temporary file is removed and :class:`BypassAuditError`
           is raised: a bypass skips the two-person rule, and the audit entry is its
           compensating control, so no entry means no bypass (fail closed). Nothing
           is stored and nothing is announced.
        3. The file is renamed into place (atomic on one filesystem). If that
           fails, the staging file is removed, a compensating ``seal.bypass.abort``
           entry is appended for the same ``bypass_uuid`` and
           :class:`BypassStoreError` is raised: the log never shows a stored bypass
           that does not exist without also showing it was withdrawn.
        4. The configured channels are notified. A failing channel is logged and
           audited (``seal.bypass.notify``) but never blocks the bypass.

        A failure to write the staging file raises :class:`BypassStoreError`
        before anything is audited. Both refusals share the base
        :class:`~novafabric.promote.exceptions.BypassRefusedError`. A *capsule_id*
        that is not one safe path segment raises
        :class:`~novafabric.promote.exceptions.UnsafeBundleIdError` before anything
        is staged or audited.
        """
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(self._base)
        _require_store_ids(capsule_id=capsule_id)
        _require_intact_audit_log(capsule_id)
        bypass_uuid = str(uuid.uuid4())
        path = self.bypass_path(capsule_id, bypass_uuid)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "envelope": envelope_bytes.decode("utf-8"),
            "bypass_uuid": bypass_uuid,
            "valid_until": valid_until,
        }
        staged = path.with_name(f".{bypass_uuid}.json.staged")
        try:
            staged.write_text(json.dumps(doc), encoding="utf-8")
            fsync_file(staged)
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise BypassStoreError(
                f"bypass refused: it could not be staged ({type(exc).__name__}); "
                "nothing was stored or audited"
            ) from exc
        try:
            _audit_bypass_created(
                capsule_id=capsule_id,
                bypass_uuid=bypass_uuid,
                valid_until=valid_until,
                envelope_bytes=envelope_bytes,
                actor=actor,
                surface=surface,
                authorized_by=authorized_by,
                channels=self.notification_channels(),
            )
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        try:
            os.replace(staged, path)
            fsync_dir(path.parent)
        except BaseException as exc:
            staged.unlink(missing_ok=True)
            aborted = _audit_bypass_aborted(
                capsule_id=capsule_id,
                bypass_uuid=bypass_uuid,
                actor=actor,
                surface=surface,
                error=exc,
            )
            if not isinstance(exc, Exception):
                raise
            note = (
                "a seal.bypass.abort entry withdraws its seal.bypass.create"
                if aborted
                else "its abort entry could not be written either; the audit log "
                "shows a seal.bypass.create for a bypass that does not exist"
            )
            raise BypassStoreError(
                f"bypass refused: it could not be stored ({type(exc).__name__}); {note}"
            ) from exc
        dispatch_bypass_event(
            self._notifier,
            BypassEvent(
                event_type="bypass_created",
                capsule_id=capsule_id,
                bypass_uuid=bypass_uuid,
                valid_until=valid_until,
                requester_keyid=authorized_by,
                recipients=list(recipients or []),
            ),
        )
        return bypass_uuid

    def get_bypass(self, capsule_id: str, bypass_uuid: str) -> bytes:
        """Read bypass envelope; raises BundleNotFoundError or DamagedBundleError."""
        path = self._find(capsule_id, "bypass", bypass_uuid)
        if path is None:
            raise BundleNotFoundError(
                f"Bypass not found: capsule={capsule_id!r} uuid={bypass_uuid!r}"
            )
        return _read_bundle_field(
            path, "envelope", f"Bypass bundle capsule={capsule_id!r} uuid={bypass_uuid!r}"
        ).encode("utf-8")

    def list_bypasses(self, capsule_id: str) -> list[str]:
        """Return sorted list of bypass UUIDs for *capsule_id*."""
        return self._list(capsule_id, "bypass")

    def get_bypass_valid_until(self, capsule_id: str, bypass_uuid: str) -> str:
        """Return valid_until ISO string; raises BundleNotFoundError or DamagedBundleError."""
        path = self._find(capsule_id, "bypass", bypass_uuid)
        if path is None:
            raise BundleNotFoundError(
                f"Bypass not found: capsule={capsule_id!r} uuid={bypass_uuid!r}"
            )
        return _read_bundle_field(
            path, "valid_until", f"Bypass bundle capsule={capsule_id!r} uuid={bypass_uuid!r}"
        )
