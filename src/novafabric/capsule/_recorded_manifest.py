"""The one way NovaFabric writes a new ``capsule.yaml`` into a capsule that is already stored.

Commands, library calls and ``nova serve`` that add to a stored manifest go through here, so
that each such write follows legal holds and WORM locks and leaves one entry in the audit
log, as ``nova redact`` does.
"""

from __future__ import annotations

import os
from pathlib import Path

from novafabric._capsule_fs import sha256_required_capsule_file
from novafabric.capsule._manifest_write import (
    MANIFEST_NAME,
    ManifestWriteError,
    check_manifest_writable,
    write_capsule_manifest,
)


def write_recorded_manifest(
    capsule_dir: Path, text: str, *, command: str, actor: str, force_unseal: bool = False
) -> None:
    """Replace ``capsule.yaml`` with *text*, recorded as one ``capsule.rewrite`` entry.

    Raises:
        ManifestWriteError: nothing was changed: the capsule is sealed and *force_unseal*
            is not set, a path in it is not safe to write, a legal hold or WORM lock
            covers it or cannot be read, or the audit log cannot take the entry.
        RewriteUnrecordedError: the manifest was replaced and the entry could not be
            written; the message holds the record.
    """
    from novafabric.audit._rewrite import (  # noqa: PLC0415
        RewriteNotRecordableError,
        recorded_rewrite,
    )
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        check_rewritable,
        rewrite_guard,
    )

    capsule = capsule_dir
    if capsule.name in ("", ".."):  # ``.``: a lock is looked up by the directory's name
        capsule = Path(os.path.realpath(capsule_dir))
    sealed = check_manifest_writable(capsule, force_unseal=force_unseal)
    try:
        check_rewritable(capsule)
    except DeleteBlockedError as exc:
        raise ManifestWriteError(f"{exc} Nothing was changed.") from exc
    try:
        with (
            recorded_rewrite(capsule, command=command, actor=actor) as details,
            # A hold may have been placed since the check above: it is read again,
            # and none is placed until the manifest is written.
            rewrite_guard(capsule),
        ):
            details["replaced_manifest_sha256"] = _sha256_of(capsule / MANIFEST_NAME)
            details["seal_overridden"] = sealed
            write_capsule_manifest(capsule, text, force_unseal=force_unseal)
    except DeleteBlockedError as exc:
        raise ManifestWriteError(f"{exc} Nothing was changed.") from exc
    except RewriteNotRecordableError as exc:
        raise ManifestWriteError(f"nothing was changed: {exc}") from exc


def _sha256_of(manifest: Path) -> str | None:
    """The digest of the manifest that is replaced, or None when there is none."""
    return sha256_required_capsule_file(
        manifest.parent, manifest.name, operation="a manifest rewrite"
    )
