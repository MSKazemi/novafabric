"""Where an export builds a bundle: a private folder in the evidence folder.

The staging copy is capsule content. In the system's temporary folder, an export killed
half-way left it outside the store for good. Here it is mode ``0700``, beside the bundles it
was meant for, and the next export or the next ``nova serve`` removes it, unless the process
that made it is still running (:mod:`novafabric._staging`).
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from novafabric import _staging
from novafabric._hashutil import sha256_file_prefixed
from novafabric._safe_path import fsync_dir
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.capture import _run_lock
from novafabric.capture._ulid import new_ulid

log = logging.getLogger(__name__)

_CLAIMS = 20


class ExportStagingError(OSError):
    """The export staging folder cannot be used safely; nothing was staged."""


def _make_private(area: Path) -> None:
    """Close the staging folder *area* to other users.

    Raises:
        ExportStagingError: it is a link, or it is open to others and not ours.
    """
    if area.is_symlink():
        raise ExportStagingError(errno.ELOOP, "the export staging folder is a link", str(area))
    if not hasattr(os, "geteuid"):
        return  # no POSIX owner or mode to check
    fd = os.open(area, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        found = os.fstat(fd)
        if not found.st_mode & 0o077:
            return
        if found.st_uid != os.geteuid():
            raise ExportStagingError(
                errno.EPERM, "the export staging folder belongs to another user and is not "
                "private", str(area),
            )
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o700)
        if os.fstat(fd).st_mode & 0o077:  # a file system that keeps no modes
            log.warning("the export staging folder %s cannot be made private", area)
    finally:
        os.close(fd)


@contextmanager
def export_workspace(folder: Path) -> Iterator[Path]:
    """A new private directory in the evidence *folder*, removed on exit.

    First removes what killed exports left there.

    Raises:
        SealedCapsuleError: *folder* is inside a sealed capsule.
        ExportStagingError: the staging folder is a link, is another user's and not
            private, or cannot be locked.
        OSError: the directory cannot be made.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(folder)
    sweep_exports(folder)
    area = folder / _staging.EXPORT_STAGING
    folder.mkdir(parents=True, exist_ok=True)
    name = new_ulid()
    for _ in range(_CLAIMS):
        if not area.is_symlink():
            area.mkdir(mode=0o700, exist_ok=True)
        try:
            _make_private(area)
        except FileNotFoundError:
            continue  # another export removed it, empty, as it ended
        work, lock = _staging.claim(folder, name, area=_staging.EXPORT_STAGING)
        if lock is not None:
            break  # else another export, as it ended, may have removed the empty area
    else:
        # Without a lock a later export could remove this one's files as it works.
        if _run_lock.supported():
            with contextlib.suppress(OSError):
                area.rmdir()  # refuses a non-empty directory
            raise ExportStagingError(
                errno.ENOLCK, "the export staging folder cannot be locked", str(area)
            )
    try:
        work.mkdir(mode=0o700, parents=True)
        yield work
    finally:
        try:
            _finish_audited(work)
        except Exception:  # noqa: BLE001 - keep the bundle; the next export tries again
            log.exception("an audited export could not be moved out of %s", work)
            _staging.abandon(lock)
        else:
            _staging.discard(folder, name, lock, area=_staging.EXPORT_STAGING)


def sweep_exports(folder: Path) -> None:
    """Remove what killed exports left in the evidence *folder*. Never raises."""
    area = folder / _staging.EXPORT_STAGING
    if not os.path.lexists(area):
        return
    try:
        _make_private(area)
    except OSError as exc:
        log.warning("the export staging folder is not swept: %s", exc)
        return
    _staging.sweep(folder, area=_staging.EXPORT_STAGING, rescue=_finish_audited)


def _finish_audited(work: Path) -> None:
    """Put a finished cart bundle that the audit log already names where the log says it is.

    The audit entry is written just before the bundle is moved into place. A server stopped
    between the two must not lose a bundle that is on record as exported.
    """
    folder = work.parent.parent
    for bundle in sorted(work.glob("cart-*.zip")):
        final = folder / bundle.name
        if bundle.is_symlink() or not bundle.is_file() or os.path.lexists(final):
            continue
        digest = sha256_file_prefixed(bundle)
        exports = AuditLog(resolve_audit_log_path()).select({AuditEventType.EVIDENCE_EXPORT.value})
        if any(entry.get("resource_id") == digest for entry in exports):
            os.replace(bundle, final)
            fsync_dir(folder)
            log.warning("finished an interrupted export that the audit log names: %s", final)
