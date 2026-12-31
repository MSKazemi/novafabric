"""Where the server keeps capsules: the interface for ingest and reads.

:class:`CapsuleStore` is what ``POST /v0/capsules``, ``GET /v0/capsules`` and
``GET /v0/capsules/{run_id}`` go through, and, with a store other than the
filesystem one, evidence export and seal verification. :class:`FilesystemCapsuleStore`, one
directory per run under the server's capsule directory, is the default;
:class:`~novafabric.server.s3_capsule_store.S3CapsuleStore` (experimental) is
selected by ``server.capsule_store.backend: s3``.

Governed delete, score submission, replay, registration suggestions and usage
reports do not use this interface: they work on the capsule directory path
directly, so the server refuses them when the capsules are not there
(:func:`novafabric.server.deps.require_local_capsules`).

Every method that takes a ``run_id`` raises
:class:`~novafabric._safe_path.UnsafePathSegmentError` or
:class:`~novafabric._safe_path.PathEscapeError` for an id it will not turn into
a location.
"""

from __future__ import annotations

import errno
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any, Protocol

from novafabric._capsule_fs import check_capsule_root_pins
from novafabric._safe_path import fsync_dir, fsync_tree, require_path_segment, safe_child
from novafabric.server import capsule_delete, capsule_index
from novafabric.server.ingest import SPOOL_DIR_NAME

logger = logging.getLogger(__name__)


class CapsuleStoreError(Exception):
    """A capsule store refused an operation."""


class CapsuleAlreadyStoredError(CapsuleStoreError):
    """Something is already stored under this run id."""


class CapsuleNotStoredError(CapsuleStoreError):
    """No capsule is stored under this run id."""


class CapsuleUnreadableError(CapsuleStoreError):
    """The capsule of ``run_id`` is there, and the server may not read its directory."""

    def __init__(self, run_id: str) -> None:
        super().__init__(run_id)
        self.run_id = run_id


class CapsuleNotSealedError(CapsuleStoreError):
    """The store takes sealed capsules only, and this one has no seal that verifies."""


class CapsuleRejectedError(CapsuleStoreError):
    """The capsule holds something the store cannot keep exactly (a link, an unsafe name)."""


class CapsuleStoreUnavailableError(CapsuleStoreError):
    """The store did not answer or did not confirm; nothing may be concluded. Retry."""


class CapsuleStoreBusyError(CapsuleStoreUnavailableError):
    """The server is at its download limit; the store was not asked. Retry."""


class CapsuleStoreIntegrityError(CapsuleStoreError):
    """What the store holds is not the capsule that was published."""


class CapsuleStoreUnsupportedError(CapsuleStoreError):
    """The configured store lacks a guarantee this server relies on."""


class ScannedManifest(dict[str, Any]):
    """A manifest from ``scan_manifests`` that remembers the directory it came from.

    The directory need not be named after the manifest's ``run_id``.
    """

    def __init__(self, manifest: dict[str, Any], capsule_dir: Path) -> None:
        super().__init__(manifest)
        self.capsule_dir = capsule_dir


def capsule_is_there(folder: Path, run_id: str) -> bool:
    """True when *folder*, the capsule directory of *run_id*, holds a ``capsule.yaml``.

    Raises:
        CapsuleUnreadableError: the filesystem denies the look; that is not absence.
        CapsuleStoreUnavailableError: it denies a look at the store itself, so nothing
            is known about the run.
    """
    try:
        return capsule_delete.capsule_exists(folder.parent, folder.name)
    except PermissionError as exc:
        try:
            folder.lstat()  # needs access to the store, not to the capsule
        except PermissionError as denied:
            logger.error("the capsule store cannot be read: %s", denied)
            raise CapsuleStoreUnavailableError(
                "the server may not read its capsule store"
            ) from denied
        except OSError:
            pass  # changed meanwhile: the first answer stands
        raise CapsuleUnreadableError(run_id) from exc


class CapsuleStore(Protocol):
    """The capsules a server has accepted, by run id."""

    @property
    def staging_dir(self) -> Path:
        """Local directory where an upload is spooled and unpacked before :meth:`publish`."""
        ...

    def exists(self, run_id: str) -> bool:
        """True when *run_id* is taken, whether or not what is there is a readable capsule."""
        ...

    def has_capsule(self, run_id: str, *, field: str = "run_id") -> bool:
        """True when a capsule is stored under *run_id* and is not known to be incomplete.

        *field* names the id in errors.

        Raises:
            CapsuleUnreadableError: the filesystem denies the look; that is not absence.
        """
        ...

    def publish(self, staged: Path, run_id: str) -> Path | None:
        """Store the validated capsule tree at *staged*.

        Returns the capsule directory, or None when the store keeps no local one.

        The capsule appears whole or not at all. On success *staged* is gone.

        Raises:
            CapsuleAlreadyStoredError: *run_id* is taken; *staged* is left alone.
        """
        ...

    def materialize(self, run_id: str) -> AbstractContextManager[Path]:
        """Lend the capsule of *run_id* as a directory, for reading, until the context exits.

        Raises:
            CapsuleNotStoredError: at the call, not on entering the context.
        """
        ...

    def open_index(self, db_path: Path | None) -> sqlite3.Connection:
        """Open the derived runs index of this store. The caller closes it."""
        ...

    def open_index_copy(self, db_path: Path | None) -> sqlite3.Connection:
        """A private copy of the index, in memory, that can be synced when the index is locked.

        The caller closes it. It is empty when the index cannot be read.
        """
        ...

    def index_published(
        self, db_path: Path | None, run_id: str, manifest: dict[str, Any]
    ) -> None:
        """Add a just-published capsule to the index; a no-op where listing backfills."""
        ...

    def sync_index(self, conn: sqlite3.Connection) -> None:
        """Bring the derived runs index in *conn* up to date with the stored capsules."""
        ...

    def scan_manifests(self) -> Iterator[dict[str, Any]]:
        """Each readable capsule's manifest, by run id in descending order."""
        ...


def _listed_manifest(entry: Path) -> dict[str, Any] | None:
    """The manifest of *entry* for a listing, read with the directory held; None to leave it out.

    Raises:
        CapsuleRootChangedError: *entry* changed while it was read. The listing is
            refused: it would be of another directory, or short of this run.
    """
    from fastapi import HTTPException  # noqa: PLC0415

    from novafabric.serve.capsule_access import held_while_written  # noqa: PLC0415
    from novafabric.serve.capsule_loader import load_manifest_for_index  # noqa: PLC0415

    try:
        with held_while_written(entry):
            manifest: dict[str, Any] | None
            try:
                manifest = load_manifest_for_index(entry)
            except FileNotFoundError:  # a link or a special file: listed, never read
                manifest = {}
            except Exception:  # noqa: BLE001 — one bad capsule must not fail the listing
                manifest = None
            check_capsule_root_pins(operation="capsule listing")
    except HTTPException:
        return None  # not a directory any more: as a linked entry, never listed
    return manifest


class FilesystemCapsuleStore:
    """One directory per run under *root*; publishing is a rename."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def staging_dir(self) -> Path:
        return self._root / SPOOL_DIR_NAME

    def exists(self, run_id: str) -> bool:
        return safe_child(self._root, run_id, field="run_id").exists()

    def has_capsule(self, run_id: str, *, field: str = "run_id") -> bool:
        return capsule_is_there(safe_child(self._root, run_id, field=field), run_id)

    def publish(self, staged: Path, run_id: str) -> Path:
        dest = self._root / require_path_segment(run_id, "run_id")
        if dest.exists():
            raise CapsuleAlreadyStoredError(run_id)
        fsync_tree(staged)
        try:
            os.rename(staged, dest)
        except OSError as exc:
            # Another upload of this run published since the check above.
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise
            raise CapsuleAlreadyStoredError(run_id) from exc
        fsync_dir(dest.parent)
        return dest

    def locate(self, run_id: str) -> Path:
        """The directory of a stored capsule (filesystem only; raises like :meth:`materialize`).

        In a request it is held until the request is answered.
        """
        from novafabric.server.run_hold import hold_run_directory  # noqa: PLC0415

        if not self.has_capsule(run_id):
            raise CapsuleNotStoredError(run_id)
        return hold_run_directory(self._root / run_id)

    def materialize(self, run_id: str) -> AbstractContextManager[Path]:
        return nullcontext(self.locate(run_id))

    def open_index(self, db_path: Path | None) -> sqlite3.Connection:
        return capsule_index.open_index(db_path)

    def open_index_copy(self, db_path: Path | None) -> sqlite3.Connection:
        return capsule_index.open_copy(db_path)

    def index_published(
        self, db_path: Path | None, run_id: str, manifest: dict[str, Any]
    ) -> None:
        with capsule_index.upload_turn():
            conn = capsule_index.open_index(db_path)
            try:
                capsule_index.upsert_capsule(conn, self._root, run_id, manifest)
            finally:
                conn.close()

    def sync_index(self, conn: sqlite3.Connection) -> None:
        capsule_index.sync_index(conn, self._root)

    def scan_manifests(self) -> Iterator[dict[str, Any]]:
        from novafabric.serve.capsule_loader import UNREADABLE_STATUS  # noqa: PLC0415

        if not self._root.exists():
            return
        for entry in sorted(self._root.iterdir(), key=lambda p: p.name, reverse=True):
            if entry.is_symlink() or not entry.is_dir():
                continue  # a scan never lists a linked entry (novafabric._capsule_fs)
            if not (entry / "capsule.yaml").exists():
                continue
            manifest = _listed_manifest(entry)
            if manifest is None:
                continue
            if manifest.get("status") == UNREADABLE_STATUS:
                # Over the read limit: named by its directory, as in the runs index.
                manifest.setdefault("run_id", entry.name)
            yield ScannedManifest(manifest, entry)
