"""Server capsules in an S3-compatible bucket (experimental, opt-in).

One capsule is a set of content-addressed file objects and one commit object::

    <prefix>/blobs/<run_id>/<sha256>    one per distinct file content
    <prefix>/commits/<run_id>.json      names every file, its size and sha256

The commit is created last, with ``If-None-Match: *``, so a capsule is there
whole or not at all and a stored one is never replaced. Publishing reads every
file back before the commit. Reading downloads into a temporary directory and
checks the sizes, the digests, the run id and the capsule's own seal. Only
``max_concurrent_downloads`` copies exist at once in one server process; a read
beyond that is refused at once and never queued.

The list and the parent check download no capsule. They compare the commit with
what the bucket lists: a commit that is unreadable, or names a file that is gone
or has another size, is never reported as whole. A file changed in place at the
same size shows only when the capsule is read.

Rules:

* only capsules whose NovaSeal seal verifies are taken;
* a store that does not answer raises
  :class:`~novafabric.server.capsule_store.CapsuleStoreUnavailableError`, never
  "not found", and nothing falls back to the local capsule directory;
* the runs index behind the list is derived, kept in its own database file and
  rebuilt from the commit objects.

Nothing here deletes or rewrites a stored capsule. ``boto3`` is imported only
when this store is configured (extra ``worm-s3`` or ``scale``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import stat
import tempfile
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from novafabric import _bounded_yaml
from novafabric._paths import registry_db_path
from novafabric._safe_path import is_safe_path_segment, require_path_segment
from novafabric.registry.runs_cache import upsert_run
from novafabric.server import capsule_index
from novafabric.server.capsule_store import (
    CapsuleAlreadyStoredError,
    CapsuleNotSealedError,
    CapsuleNotStoredError,
    CapsuleRejectedError,
    CapsuleStoreBusyError,
    CapsuleStoreError,
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
    CapsuleStoreUnsupportedError,
)
from novafabric.server.config import CapsuleStoreConfig
from novafabric.storage.nova_object_store import NovaObjectStore, ObjectLockNotSupportedError

logger = logging.getLogger(__name__)

#: Status of a list row whose stored capsule fails its checks.
UNREADABLE_STATUS = "unreadable"

_MAX_COMMIT_BYTES = 32 * 1024 * 1024
_MAX_ENTRIES = 100_000
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MANIFEST = "capsule.yaml"
#: Beside ``runs_cache`` in the derived index: what a row was read from, so that
#: a later listing can tell whether it still holds without reading the capsule.
_SEEN_DDL = (
    "CREATE TABLE IF NOT EXISTS capsule_files "
    "(run_id TEXT PRIMARY KEY, commit_stamp TEXT NOT NULL, files TEXT NOT NULL)"
)
_CLIENT_OPTIONS: dict[str, Any] = {
    "connect_timeout": 10,
    "read_timeout": 60,
    "retries": {"max_attempts": 3, "mode": "standard"},
}


def _require_relative(path: str) -> str:
    for segment in path.split("/"):
        require_path_segment(segment, "capsule file path")
    return path


class _FileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    _safe = field_validator("path")(_require_relative)


class _Commit(BaseModel):
    """The commit object: everything a stored capsule is made of."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal[1] = 1
    run_id: str
    publish_id: str  # tells this writer's commit from another writer's equal one
    directories: list[str] = Field(max_length=_MAX_ENTRIES)
    files: list[_FileEntry] = Field(max_length=_MAX_ENTRIES)

    _safe = field_validator("directories")(lambda v: [_require_relative(p) for p in v])

    @model_validator(mode="after")
    def _one_tree(self) -> _Commit:
        files = [entry.path for entry in self.files]
        folders = set(self.directories)
        for path in [*files, *self.directories]:
            parts = path.split("/")
            folders.update("/".join(parts[:i]) for i in range(1, len(parts)))
        if len(set(files)) != len(files) or folders & set(files):
            raise ValueError("the commit names one path twice")
        return self


def _sha256_of(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _walk(root: Path) -> tuple[list[str], list[str]]:
    """Relative ``(directories, files)`` under *root*; anything else is refused."""
    directories: list[str] = []
    files: list[str] = []
    def _unlisted(error: OSError) -> None:
        raise error  # os.walk skips a directory it cannot list, silently by default

    for parent, dirs, names in os.walk(root, followlinks=False, onerror=_unlisted):
        dirs.sort()
        for name in [*dirs, *sorted(names)]:
            path = Path(parent) / name
            relative = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                directories.append(relative)
            elif stat.S_ISREG(mode):
                files.append(relative)
            else:
                raise CapsuleRejectedError(f"{relative!r} is not a regular file or directory")
            if len(directories) + len(files) > _MAX_ENTRIES:
                raise CapsuleRejectedError("the capsule has too many entries")
    return sorted(directories), sorted(files)


def _seal_problem(capsule_dir: Path) -> str | None:
    """Why *capsule_dir* does not carry a seal that verifies, or None.

    Only a ``bound`` seal is taken, so a removed seal cannot pass as a good one here: it
    is refused like a capsule that was never sealed, without the shared removed-seal check.
    """
    from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict  # noqa: PLC0415
    from novafabric.trust.novaseal.config import load_signing_profile  # noqa: PLC0415

    verdict = capsule_seal_verdict(capsule_dir, profile_loader=load_signing_profile)
    if verdict.coverage == "bound":
        return None
    return "it is not sealed" if verdict.coverage == "absent" else str(verdict.reason)


def _read_manifest(path: Path) -> dict[str, Any]:
    """The manifest at *path*; ``ValueError``, naming no content, when it cannot be served."""
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            raise ValueError("too large")
        manifest = _bounded_yaml.safe_load(path.read_bytes())
    except Exception as exc:  # noqa: BLE001 — any unreadable manifest is refused
        raise ValueError(f"its {_MANIFEST} is not readable or is too large") from exc
    if not isinstance(manifest, dict):
        raise ValueError(f"its {_MANIFEST} is not a mapping")
    return manifest


class S3CapsuleStore:
    """:class:`~novafabric.server.capsule_store.CapsuleStore` over an S3-compatible bucket."""

    def __init__(
        self,
        objects: NovaObjectStore,
        *,
        prefix: str,
        staging_dir: Path,
        require_object_lock: bool = False,
        max_concurrent_downloads: int = 16,
    ) -> None:
        self._objects = objects
        self._prefix = f"{prefix}/" if prefix else ""
        self._staging_dir = staging_dir
        self._require_lock = require_object_lock
        self._download_slots = threading.BoundedSemaphore(max_concurrent_downloads)

    @property
    def staging_dir(self) -> Path:
        return self._staging_dir

    def check(self) -> None:
        """Refuse a store that cannot create an object only when it is absent.

        Some S3-compatible servers ignore ``If-None-Match`` and overwrite. With
        ``require_object_lock`` the bucket must also have COMPLIANCE default
        retention, checked before anything is written.

        Raises:
            CapsuleStoreUnsupportedError: the second create of one key succeeded, or
                the bucket lacks the required Object Lock.
            CapsuleStoreUnavailableError: the store did not answer.
        """
        if self._require_lock:
            self._check_bucket_lock()
        key = f"{self._prefix}probe/{secrets.token_hex(16)}"
        with self._reaching("the start-up check"):
            first = self._objects.put_object_if_absent(key, b"first")
            second = self._objects.put_object_if_absent(key, b"second")
            stored = self._read(key, limit=64)
        with suppress(Exception):  # the probe is not evidence; a locked bucket keeps it
            self._objects.delete_object(key)
        if not first or second or stored != b"first":
            raise CapsuleStoreUnsupportedError(
                "the object store does not honour conditional create (If-None-Match: *), "
                "so a stored capsule could be overwritten"
            )

    def _check_bucket_lock(self) -> None:
        def _validate() -> None:
            try:
                self._objects.validate()
            except ObjectLockNotSupportedError as exc:  # also its mode subclass
                raise CapsuleStoreUnsupportedError(
                    f"capsule_store.require_object_lock is set, but {exc}"
                ) from exc

        with self._reaching("the object lock check"):
            _validate()

    def _require_locked(self, key: str) -> None:
        """Refuse unless S3 reports COMPLIANCE retention that has not ended for *key*."""
        with self._reaching("a retention check"):
            retention = self._objects.get_object_retention(key)
        until = retention["retain_until"]
        if (
            retention["mode"] != "COMPLIANCE"
            or not isinstance(until, datetime)
            or until <= datetime.now(timezone.utc)
        ):
            logger.error(
                "capsule_store_retention_unconfirmed key=%r mode=%r", key, retention["mode"]
            )
            raise CapsuleStoreUnavailableError(
                "the capsule store did not confirm COMPLIANCE retention of what it wrote"
            )

    def exists(self, run_id: str) -> bool:
        key = self._commit_key(run_id)
        with self._reaching("a lookup"):
            return self._objects.object_exists(key)

    def has_capsule(self, run_id: str, *, field: str = "run_id") -> bool:
        """True when the capsule of *run_id* is there with every file at its size.

        False also for a damaged capsule, whose run id :meth:`exists` still
        reports as taken. A store that does not answer raises.
        """
        require_path_segment(run_id, field)
        try:
            self._complete_commit(run_id)
        except (CapsuleNotStoredError, CapsuleStoreIntegrityError):
            return False
        return True

    def publish(self, staged: Path, run_id: str) -> None:
        """Store the capsule tree at *staged*; return only once the commit is confirmed.

        Raises:
            CapsuleAlreadyStoredError: *run_id* is taken; *staged* is left alone.
            CapsuleNotSealedError: the seal is missing or does not verify.
            CapsuleRejectedError: the tree cannot be kept exactly.
            CapsuleStoreUnavailableError: the outcome is not a confirmed commit.
            CapsuleStoreIntegrityError: a file did not read back as written.
        """
        if self.exists(run_id):
            raise CapsuleAlreadyStoredError(run_id)
        directories, names = _walk(staged)
        try:
            for name in [*directories, *names]:
                _require_relative(name)
        except ValueError as exc:
            raise CapsuleRejectedError(str(exc)) from exc
        problem = _seal_problem(staged)
        if problem is not None:
            raise CapsuleNotSealedError(problem)
        # What a read would refuse must not be acknowledged.
        try:
            manifest = _read_manifest(staged / _MANIFEST)
        except ValueError as exc:
            raise CapsuleRejectedError(str(exc)) from exc
        if str(manifest.get("run_id")) != run_id:
            raise CapsuleRejectedError(f"its {_MANIFEST} names another run")

        entries = []
        for name in names:
            sha256, size = _sha256_of(staged / name)
            entries.append(_FileEntry(path=name, size=size, sha256=sha256))
        # Built and checked before anything is uploaded: a capsule refused here leaves
        # nothing in the bucket.
        try:
            commit = _Commit(
                run_id=run_id,
                publish_id=secrets.token_hex(16),
                directories=directories,
                files=entries,
            ).model_dump_json().encode()
        except ValueError as exc:
            raise CapsuleRejectedError("its files do not fit in one commit object") from exc
        if len(commit) > _MAX_COMMIT_BYTES:
            raise CapsuleRejectedError("the capsule has too many entries")

        try:
            for entry in entries:
                key = self._blob_key(run_id, entry.sha256)
                with self._reaching("a write"):
                    self._objects.put_object_from_file(key, staged / entry.path)
                    stored = self._digest(key, entry.size)
                if stored != (entry.sha256, entry.size):
                    raise CapsuleStoreIntegrityError(
                        f"{entry.path!r} did not read back as written"
                    )
                if self._require_lock:
                    self._require_locked(key)
            self._commit(run_id, commit)
        except CapsuleAlreadyStoredError:
            # A retry would be answered "already stored", so nothing reuses these.
            logger.warning(
                "capsule_store_publish_lost run_id=%r: another upload committed it first; "
                "files its commit does not name may be left under %sblobs/%s/",
                run_id, self._prefix, run_id,
            )
            raise
        except CapsuleStoreError:
            # Not deleted: a blob's key carries the file's SHA-256, so another upload of
            # the same files, perhaps running now, may name it in its commit.
            logger.warning(
                "capsule_store_publish_failed run_id=%r: files may be left under "
                "%sblobs/%s/; a retry of the upload reuses them",
                run_id, self._prefix, run_id,
            )
            raise
        if self._require_lock:
            # The capsule is already committed: a failure here leaves it stored and
            # visible, answers 503, and a retry is 409. Never a 201 without retention.
            self._require_locked(self._commit_key(run_id))
        shutil.rmtree(staged, ignore_errors=True)

    def materialize(self, run_id: str) -> AbstractContextManager[Path]:
        """Download the capsule of *run_id*, check it, and lend it until the context exits.

        Raises:
            CapsuleNotStoredError: no commit for *run_id*.
            CapsuleStoreIntegrityError: what is stored fails a check.
            CapsuleStoreUnavailableError: the store did not answer.
            CapsuleStoreBusyError: every download slot is taken. A slot is held from
                the first read until the lent copy is removed.
        """
        slots = self._download_slots
        if not slots.acquire(blocking=False):
            logger.info("capsule_store_busy: no download slot for run_id=%r", run_id)
            raise CapsuleStoreBusyError("every download slot is taken")
        try:
            capsule, scratch = self._fetch(run_id)
        except BaseException:
            slots.release()
            raise
        return _Lease(capsule, lambda: _discard(scratch, slots))

    def _fetch(self, run_id: str) -> tuple[Path, Path]:
        """Download and check the capsule; return it and the directory to remove."""
        commit = self._load_commit(run_id)
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix="materialized-", dir=self._staging_dir))
        try:
            capsule = scratch / run_id
            capsule.mkdir()
            for directory in commit.directories:
                (capsule / directory).mkdir(parents=True, exist_ok=True)
            for entry in commit.files:
                self._download(run_id, entry, capsule / entry.path)
            problem = _seal_problem(capsule)
            if problem is not None:
                raise self._damaged(run_id, f"its seal does not verify: {problem}")
            if str(self._manifest_of(run_id, capsule / _MANIFEST).get("run_id")) != run_id:
                raise self._damaged(run_id, "its manifest names another run")
        except BaseException:
            shutil.rmtree(scratch, ignore_errors=True)
            raise
        return capsule, scratch

    def open_index(self, db_path: Path | None) -> sqlite3.Connection:
        """A database of its own, so no row of a local capsule is ever listed or pruned."""
        conn = capsule_index.open_index(self._index_path(db_path))
        conn.execute(_SEEN_DDL)
        return conn

    def open_index_copy(self, db_path: Path | None) -> sqlite3.Connection:
        return capsule_index.open_copy(
            self._index_path(db_path), ddl=_SEEN_DDL, tables=("runs_cache", "capsule_files")
        )

    def _index_path(self, db_path: Path | None) -> Path:
        base = db_path if db_path is not None else registry_db_path()
        where = f"{self._objects.endpoint_url}\n{self._objects.bucket}\n{self._prefix}"
        tag = hashlib.sha256(where.encode()).hexdigest()[:12]
        return base.with_name(f"{base.stem}.capsules-{tag}.db")

    def index_published(
        self, db_path: Path | None, run_id: str, manifest: dict[str, Any]
    ) -> None:
        """Nothing to do: :meth:`sync_index` backfills from the commits."""

    def sync_index(self, conn: sqlite3.Connection) -> None:
        # Rows, then commits, then files. A row is written after its commit was seen,
        # so a row without a commit below is stale, not another request's new one. A
        # file is written before its commit, so every commit has its files listed.
        listed = {
            row["run_id"]: row["status"]
            for row in conn.execute("SELECT run_id, status FROM runs_cache")
        }
        seen = {
            row["run_id"]: (row["commit_stamp"], row["files"])
            for row in conn.execute("SELECT run_id, commit_stamp, files FROM capsule_files")
        }
        commits = self._commits()
        stored = self._sizes(f"{self._prefix}blobs/")
        gone = listed.keys() - commits.keys()
        for run_id in gone:
            capsule_index.remove_run(conn, run_id)
        conn.executemany(
            "DELETE FROM capsule_files WHERE run_id = ?",
            [(run_id,) for run_id in seen.keys() - commits.keys()],
        )
        # Never hold the write lock across a read of the bucket: another list request
        # waits for it only a few seconds and then fails.
        conn.commit()
        for run_id, stamp in sorted(commits.items()):
            # An unreadable capsule is looked at again, in case the bucket was repaired.
            if (
                run_id in seen
                and seen[run_id][0] == stamp
                and listed.get(run_id, UNREADABLE_STATUS) != UNREADABLE_STATUS
                and all(
                    stored.get(self._blob_key(run_id, sha256)) == size
                    for sha256, size in json.loads(seen[run_id][1])
                )
            ):
                continue
            manifest, files = self._listed(run_id)
            if self._index_one(conn, run_id, manifest) and files is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO capsule_files VALUES (?, ?, ?)",
                    (run_id, stamp, json.dumps(files)),
                )
            else:
                conn.execute("DELETE FROM capsule_files WHERE run_id = ?", (run_id,))
            conn.commit()

    def scan_manifests(self) -> Iterator[dict[str, Any]]:
        for run_id in sorted(self._commits(), reverse=True):
            yield self._listed(run_id)[0]

    # ---------- internals ----------

    def _commit_key(self, run_id: str) -> str:
        return f"{self._prefix}commits/{require_path_segment(run_id, 'run_id')}.json"

    def _blob_key(self, run_id: str, sha256: str) -> str:
        return f"{self._prefix}blobs/{require_path_segment(run_id, 'run_id')}/{sha256}"

    @contextmanager
    def _reaching(self, action: str) -> Iterator[None]:
        """Turn any failure of the object store into "unavailable", never "absent"."""
        try:
            yield
        except CapsuleStoreError:
            raise
        except Exception as exc:
            logger.warning(
                "capsule_store_unavailable action=%r error_type=%s", action, type(exc).__name__
            )
            raise CapsuleStoreUnavailableError(
                f"the capsule store did not complete {action}"
            ) from exc

    def _damaged(self, run_id: str, what: str) -> CapsuleStoreIntegrityError:
        logger.error("capsule_store_integrity_failed run_id=%r: %s", run_id, what)
        return CapsuleStoreIntegrityError(f"stored capsule {run_id!r}: {what}")

    def _read(self, key: str, *, limit: int) -> bytes | None:
        """At most ``limit + 1`` bytes of *key*, or None when it is not there."""
        chunks = self._objects.read_object_chunks(key)
        if chunks is None:
            return None
        data = bytearray()
        for chunk in chunks:
            data += chunk
            if len(data) > limit:
                break
        return bytes(data[: limit + 1])

    def _digest(self, key: str, expected_size: int) -> tuple[str, int] | None:
        chunks = self._objects.read_object_chunks(key)
        if chunks is None:
            return None
        digest = hashlib.sha256()
        size = 0
        for chunk in chunks:
            digest.update(chunk)
            size += len(chunk)
            if size > expected_size:
                break
        return digest.hexdigest(), size

    def _commit(self, run_id: str, commit: bytes) -> None:
        """Create the commit object; settle an unclear answer by reading it back."""
        key = self._commit_key(run_id)
        failure: Exception | None = None
        try:
            if self._objects.put_object_if_absent(key, commit):
                return
        except Exception as exc:  # noqa: BLE001 — the answer may be lost after the write
            failure = exc
        with self._reaching("the confirmation of a write"):
            stored = self._read(key, limit=len(commit))
        if stored == commit:  # ours: the write happened although its answer did not arrive
            return
        if stored is not None:
            raise CapsuleAlreadyStoredError(run_id)
        raise CapsuleStoreUnavailableError(
            "the capsule store did not confirm the write"
        ) from failure

    def _load_commit(self, run_id: str) -> _Commit:
        key = self._commit_key(run_id)
        with self._reaching("a read"):
            data = self._read(key, limit=_MAX_COMMIT_BYTES)
        if data is None:
            raise CapsuleNotStoredError(run_id)
        if len(data) > _MAX_COMMIT_BYTES:
            raise self._damaged(run_id, "its commit is too large")
        try:
            commit = _Commit.model_validate_json(data)
        except ValueError as exc:
            raise self._damaged(run_id, "its commit is not readable") from exc
        if commit.run_id != run_id:
            raise self._damaged(run_id, "its commit names another run")
        # Publishing lists every folder, so this is damage and not a store to retry.
        folders = set(commit.directories)
        for entry in commit.files:
            folder = entry.path.rpartition("/")[0]
            if folder and folder not in folders:
                raise self._damaged(
                    run_id, f"its commit does not list the folder of {entry.path!r}"
                )
        return commit

    def _download(self, run_id: str, entry: _FileEntry, target: Path) -> None:
        digest = hashlib.sha256()
        size = 0
        with self._reaching("a read"):
            chunks = self._objects.read_object_chunks(self._blob_key(run_id, entry.sha256))
            if chunks is None:
                raise self._damaged(run_id, f"{entry.path!r} is missing")
            with target.open("xb") as fh:
                for chunk in chunks:
                    size += len(chunk)
                    if size > entry.size:
                        break
                    digest.update(chunk)
                    fh.write(chunk)
        if (digest.hexdigest(), size) != (entry.sha256, entry.size):
            raise self._damaged(run_id, f"{entry.path!r} is not the stored file")

    def _manifest_of(self, run_id: str, path: Path) -> dict[str, Any]:
        try:
            return _read_manifest(path)
        except ValueError as exc:
            raise self._damaged(run_id, str(exc)) from exc

    def _entries(self, prefix: str) -> list[tuple[str, int | None, str | None]]:
        with self._reaching("a listing"):
            return list(self._objects.list_entries(prefix))

    def _sizes(self, prefix: str) -> dict[str, int | None]:
        return {key: size for key, size, _etag in self._entries(prefix)}

    def _commits(self) -> dict[str, str]:
        """Each committed run id, with a stamp that changes when its commit does."""
        head = f"{self._prefix}commits/"
        commits = {}
        for key, size, etag in self._entries(head):
            name = key[len(head) :]
            run_id = name[: -len(".json")]
            if name.endswith(".json") and is_safe_path_segment(run_id):
                commits[run_id] = f"{size}:{etag}"
        return commits

    def _complete_commit(self, run_id: str) -> _Commit:
        """The commit of *run_id*, once every file it names is listed at its size."""
        commit = self._load_commit(run_id)
        stored = self._sizes(f"{self._prefix}blobs/{run_id}/")
        for entry in commit.files:
            if stored.get(self._blob_key(run_id, entry.sha256)) != entry.size:
                raise self._damaged(run_id, f"{entry.path!r} is missing or has another size")
        return commit

    def _index_one(
        self, conn: sqlite3.Connection, run_id: str, manifest: dict[str, Any]
    ) -> bool:
        """Write the list row of *run_id*; False when it had to be written as unreadable."""
        where = f"s3://{self._objects.bucket}/{self._commit_key(run_id)}"
        try:
            if upsert_run(conn, capsule_index.summary_row(run_id, manifest, where)):
                return True
        except sqlite3.OperationalError:
            raise  # the index is locked or cannot be written: that says nothing of the capsule
        except (sqlite3.Error, TypeError, ValueError, OverflowError):
            # A value the index cannot hold must not take the whole list down.
            unreadable = {"run_id": run_id, "status": UNREADABLE_STATUS}
            upsert_run(conn, capsule_index.summary_row(run_id, unreadable, where))
        logger.warning("capsule_store_unindexable_manifest run_id=%r", run_id)
        return False

    def _listed(
        self, run_id: str
    ) -> tuple[dict[str, Any], list[tuple[str, int]] | None]:
        """The manifest for the list, and the files it stands on.

        A damaged or incomplete capsule is listed as unreadable, with no files.
        """
        try:
            commit = self._complete_commit(run_id)
            entry = next((f for f in commit.files if f.path == _MANIFEST), None)
            if entry is None:
                raise self._damaged(run_id, f"it has no {_MANIFEST}")
            self._staging_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix="materialized-", dir=self._staging_dir
            ) as scratch:
                self._download(run_id, entry, Path(scratch) / _MANIFEST)
                manifest = self._manifest_of(run_id, Path(scratch) / _MANIFEST)
        except (CapsuleStoreIntegrityError, CapsuleNotStoredError):
            return {"run_id": run_id, "status": UNREADABLE_STATUS}, None
        files = [(f.sha256, f.size) for f in commit.files]
        return {**manifest, "run_id": run_id}, files


def _discard(scratch: Path, slots: threading.BoundedSemaphore) -> None:
    try:
        shutil.rmtree(scratch, ignore_errors=True)
    finally:
        slots.release()


class _Lease(AbstractContextManager[Path]):
    """A downloaded copy, discarded once: when the context exits, or when the lease
    is dropped without being entered (a request cancelled between the two)."""

    def __init__(self, capsule: Path, discard: Callable[[], None]) -> None:
        self._capsule = capsule
        self._close = weakref.finalize(self, discard)

    def __enter__(self) -> Path:
        return self._capsule

    def __exit__(self, *exc_info: object) -> None:
        self._close()


def build_s3_capsule_store(config: CapsuleStoreConfig, staging_dir: Path) -> S3CapsuleStore:
    """The configured store, checked. Credentials come from the usual AWS sources."""
    objects = NovaObjectStore(bucket=config.bucket, client_options=_CLIENT_OPTIONS)
    # The configured endpoint only: NOVA_S3_ENDPOINT_URL does not redirect a server.
    objects.endpoint_url = config.endpoint_url
    # Likewise NOVA_S3_*_KEY: keys given to the client override the AWS chain for the
    # life of the process, so renewed credentials would never be picked up.
    objects.access_key = objects.secret_key = None
    objects._get_client()  # a missing boto3 says so, not "store unavailable"
    store = S3CapsuleStore(
        objects,
        prefix=config.prefix,
        staging_dir=staging_dir,
        require_object_lock=config.require_object_lock,
        max_concurrent_downloads=config.max_concurrent_downloads,
    )
    store.check()
    return store
