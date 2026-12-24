"""Where an export builds a bundle: a private folder in the evidence folder.

The staging copy is capsule content. In the system's temporary folder, an export killed
half-way left it outside the store for good. Here it is mode ``0700``, beside the bundles it
was meant for, and the next export or the next ``nova serve`` removes it, unless the process
that made it is still running (:mod:`novafabric._staging`).
"""

from __future__ import annotations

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
from novafabric.capture._ulid import new_ulid

log = logging.getLogger(__name__)

_CLAIMS = 3


@contextmanager
def export_workspace(folder: Path) -> Iterator[Path]:
    """A new private directory in the evidence *folder*, removed on exit.

    First removes what killed exports left there.

    Raises:
        SealedCapsuleError: *folder* is inside a sealed capsule.
        OSError: the directory cannot be made, or its parent is a link.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(folder)
    sweep_exports(folder)
    area = folder / _staging.EXPORT_STAGING
    if area.is_symlink():
        raise OSError(errno.ELOOP, "the export staging folder is a link", str(area))
    folder.mkdir(parents=True, exist_ok=True)
    name = new_ulid()
    for _ in range(_CLAIMS):
        area.mkdir(mode=0o700, exist_ok=True)
        work, lock = _staging.claim(folder, name, area=_staging.EXPORT_STAGING)
        if lock is not None:
            break  # else another export, as it ended, may have removed the empty area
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
