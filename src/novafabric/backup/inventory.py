"""Read-only backup-set inventory (ADR-0201 P7 dashboard status surface).

``list_backup_sets`` scans a directory for ``nova-backup-*.tar.gz`` archives
and summarises each from its embedded ``manifest.json`` — set_id, profile,
member/byte counts, signing status — **without** extracting members or
verifying hashes/signatures. It is a cheap listing, not a
:func:`novafabric.backup.verify.verify_backup` (which opens and hashes every
member); a summary here therefore says nothing about integrity, only about
what the manifest claims. An archive that is unreadable, lacks a manifest, or
whose manifest fails the closed schema is reported with ``ok=False`` and a
reason rather than skipped silently — an unlistable backup is a fact worth
showing, not a fact to hide.
"""

from __future__ import annotations

import tarfile
import zlib
from pathlib import Path

from pydantic import BaseModel

from novafabric._capsule_fs import read_at_most
from novafabric.backup._archive import load_manifest_json, manifest_limits, open_set
from novafabric.backup.create import MANIFEST_NAME
from novafabric.backup.models import BackupManifest

#: Default cap on the number of archives summarised in one listing, so a
#: directory with thousands of sets cannot produce an unbounded response.
DEFAULT_LIMIT = 200

_ARCHIVE_GLOB = "nova-backup-*.tar.gz"


class BackupSetSummary(BaseModel):
    """One archive's manifest-claimed summary (no integrity assertion)."""

    filename: str
    ok: bool
    set_id: str | None = None
    created_at: str | None = None
    profile: str | None = None
    nova_version: str | None = None
    member_count: int | None = None
    member_bytes: int | None = None
    archive_bytes: int | None = None
    signing_status: str | None = None
    error: str | None = None


def _summarize(archive: Path) -> BackupSetSummary:
    try:
        archive_bytes = archive.stat().st_size
    except OSError:
        archive_bytes = None
    try:
        with open_set(archive) as tar:
            size = tar.getmember(MANIFEST_NAME).size
            member = tar.extractfile(MANIFEST_NAME)
            if member is None:
                return BackupSetSummary(
                    filename=archive.name,
                    ok=False,
                    archive_bytes=archive_bytes,
                    error=f"no {MANIFEST_NAME} in archive",
                )
            most, most_values = manifest_limits(archive_bytes or 0)
            raw = read_at_most(member, size, most)
        if len(raw) > most:
            raise ValueError(f"{MANIFEST_NAME} is larger than {most} bytes")
        manifest = BackupManifest.model_validate(load_manifest_json(raw, most_values))
    except (
        tarfile.TarError,
        OSError,
        # A truncated .tar.gz (a disk-full or interrupted copy) raises EOFError,
        # and corrupt deflate data can raise zlib.error, from inside tarfile.
        EOFError,
        zlib.error,
        # JSONDecodeError, UnicodeDecodeError (non-UTF-8 manifest bytes) and
        # pydantic's ValidationError are all ValueErrors.
        ValueError,
        RecursionError,  # a manifest of deeply nested JSON arrays
        KeyError,
    ) as exc:
        return BackupSetSummary(
            filename=archive.name,
            ok=False,
            archive_bytes=archive_bytes,
            error=f"{type(exc).__name__}: {exc}",
        )
    return BackupSetSummary(
        filename=archive.name,
        ok=True,
        set_id=manifest.set_id,
        created_at=manifest.created_at,
        profile=manifest.profile,
        nova_version=manifest.nova_version,
        member_count=len(manifest.members),
        member_bytes=sum(m.size_bytes for m in manifest.members),
        archive_bytes=archive_bytes,
        signing_status=manifest.signing_status,
    )


def list_backup_sets(
    directory: Path, *, limit: int = DEFAULT_LIMIT
) -> tuple[list[BackupSetSummary], bool]:
    """Summarise the backup archives in *directory* (non-recursive).

    Returns ``(summaries, truncated)``. Summaries are ordered by
    ``created_at`` descending (newest first); unreadable archives sort last
    with an empty key. ``truncated`` is True when more than *limit* archives
    were present and the tail was dropped. A missing directory yields
    ``([], False)`` — an honest "no backups here", not an error.
    """
    if not directory.is_dir():
        return [], False
    archives = sorted(directory.glob(_ARCHIVE_GLOB))
    summaries = [_summarize(a) for a in archives]
    summaries.sort(key=lambda s: s.created_at or "", reverse=True)
    truncated = len(summaries) > limit
    return summaries[:limit], truncated
