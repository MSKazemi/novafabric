"""The ``SessionManifest`` record and its local-first storage (ADR-0122).

A session lives entirely on local disk:
``$NOVAFABRIC_HOME/sessions/<session_id>/session.json`` (override the root
with ``NOVAFABRIC_SESSION_DIR``). The manifest is the **authoritative**
ordered index of the session's member runs; each member is referenced by a
content-addressed ``capsule_ref`` (``[<relative-path>@]sha256:<hex>`` over
the member's ``capsule.yaml`` bytes) and is never copied.

Schema: ``schemas/session-manifest.schema.json`` (v0.1.0), graduated from
the accepted design draft (``the private design/spec/session-capsule-v0.md``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._decode_error import without_document
from novafabric._paths import nova_home
from novafabric._safe_path import atomic_write_bytes
from novafabric.capture._ulid import new_ulid

logger = logging.getLogger(__name__)

SESSION_MANIFEST_FILENAME = "session.json"
SESSION_SCHEMA_VERSION = "0.1.0"
#: Empty file beside ``session.json``; only its ``flock`` matters.
SESSION_LOCK_FILENAME = ".session.lock"

_ULID_PATTERN = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
_CAPSULE_REF_PATTERN = re.compile(r"^(?:(?P<path>.+)@)?sha256:(?P<digest>[0-9a-f]{64})\Z")

SessionKind = Literal["conversation", "workflow", "custom"]


class SessionError(Exception):
    """Base class for session-manifest errors (ADR-0122)."""


class SessionNotFoundError(SessionError):
    """No ``session.json`` exists for the requested session id."""


class SessionIntegrityError(SessionError):
    """The manifest violates a session invariant (ordering, uniqueness, ids)."""


class SessionTooLargeError(SessionIntegrityError):
    """The manifest is over the size its caller reads."""


class SessionFinalizedError(SessionError):
    """The session is finalized; adding members requires ``reopen=True``."""


class DuplicateMemberError(SessionError):
    """The capsule's ``run_id`` is already a member of this session."""


class NotACapsuleError(SessionError):
    """The given path is not a readable Run Capsule directory."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class MemberRun(BaseModel):
    """One ordered member reference — a reference to a capsule, never a copy."""

    run_id: str
    capsule_ref: str
    sequence: int = Field(ge=0)
    started_at: str
    role: str | None = None

    def to_json_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "capsule_ref": self.capsule_ref,
            "sequence": self.sequence,
            "started_at": self.started_at,
        }
        if self.role is not None:
            data["role"] = self.role
        return data


class SessionManifest(BaseModel):
    """``session.json`` — ordered, by-reference grouping of N independent runs."""

    schema_version: str = SESSION_SCHEMA_VERSION
    session_id: str
    session_kind: SessionKind
    created_at: str
    member_runs: list[MemberRun] = Field(default_factory=list)
    user_ref: str | None = None
    metadata: dict[str, str] | None = None
    finalized_at: str | None = None

    def to_json_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "session_kind": self.session_kind,
            "created_at": self.created_at,
            "member_runs": [m.to_json_dict() for m in self.member_runs],
        }
        if self.user_ref is not None:
            data["user_ref"] = self.user_ref
        if self.metadata is not None:
            data["metadata"] = self.metadata
        if self.finalized_at is not None:
            data["finalized_at"] = self.finalized_at
        return data


def validate_ordering(manifest: SessionManifest) -> None:
    """Enforce the cross-item invariants JSON Schema cannot express.

    ``sequence`` values MUST be unique and ``member_runs`` sorted ascending
    (session-capsule-v0 §Edge cases).

    Raises:
        SessionIntegrityError: On a duplicate or out-of-order ``sequence``.
    """
    sequences = [m.sequence for m in manifest.member_runs]
    if len(set(sequences)) != len(sequences):
        raise SessionIntegrityError(
            f"session {manifest.session_id}: duplicate sequence values "
            f"{sorted(s for s in sequences if sequences.count(s) > 1)}"
        )
    if sequences != sorted(sequences):
        raise SessionIntegrityError(
            f"session {manifest.session_id}: member_runs are not sorted by "
            f"ascending sequence ({sequences})"
        )


def sessions_root(root: Path | None = None) -> Path:
    """Root directory holding session manifests.

    Override with ``NOVAFABRIC_SESSION_DIR``; falls back to
    ``$NOVAFABRIC_HOME/sessions``.
    """
    if root is not None:
        return root
    env = os.environ.get("NOVAFABRIC_SESSION_DIR")
    return Path(env) if env else nova_home() / "sessions"


def _check_session_id(session_id: str) -> None:
    """Refuse a session id that is not a ULID — it becomes a directory name.

    The schema pins ``session_id`` to a ULID; without this check an id such as
    ``../elsewhere`` (a CLI argument, or the ``session_id`` inside a hand-edited
    manifest) would place the read or write outside the sessions root.

    Raises:
        SessionIntegrityError: *session_id* is not a 26-character ULID.
    """
    if not _ULID_PATTERN.match(session_id):
        raise SessionIntegrityError(
            f"invalid session id {session_id!r}: must be a 26-character Crockford "
            "base32 ULID (create one with `nova session new`)"
        )


def session_manifest_path(session_id: str, root: Path | None = None) -> Path:
    """``<sessions-root>/<session_id>/session.json``.

    Raises:
        SessionIntegrityError: *session_id* is not a ULID.
    """
    _check_session_id(session_id)
    return sessions_root(root) / session_id / SESSION_MANIFEST_FILENAME


def new_session(
    kind: SessionKind = "conversation",
    user_ref: str | None = None,
    metadata: dict[str, str] | None = None,
) -> SessionManifest:
    """Create an empty session manifest with a fresh time-prefixed ULID."""
    return SessionManifest(
        session_id=new_ulid(),
        session_kind=kind,
        created_at=_now(),
        user_ref=user_ref,
        metadata=metadata,
    )


@contextmanager
def session_lock(session_id: str, root: Path | None = None) -> Iterator[None]:
    """Hold one session's writer lock around a load, change and save.

    :func:`save_session` replaces the whole manifest, so two processes that load
    it at the same time each write a member list without the other's member.
    Without ``fcntl`` (Windows), or on a filesystem that refuses ``flock``,
    nothing is locked. A session that does not exist is left for
    :func:`load_session` to report.

    Raises:
        SessionIntegrityError: *session_id* is not a ULID.
    """
    session_dir = session_manifest_path(session_id, root).parent
    try:
        import fcntl  # noqa: PLC0415 - absent on Windows
    except ImportError:
        yield
        return
    if not (session_dir / SESSION_MANIFEST_FILENAME).is_file():
        yield
        return
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(session_dir)
    fd = -1
    try:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(session_dir / SESSION_LOCK_FILENAME, flags, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as exc:
        logger.warning("session %s is written without a lock: %s", session_id, exc)
    try:
        yield
    finally:
        if fd >= 0:
            os.close(fd)  # also releases the lock


def save_session(manifest: SessionManifest, root: Path | None = None) -> Path:
    """Write ``session.json`` atomically (after re-checking ordering).

    The manifest is written to a sibling temp file, fsynced and ``os.replace``-d
    into place (then the directory is fsynced), so a concurrent reader never sees
    a torn manifest and a crash never leaves an empty one. When a P3
    session index already exists, its row for this session is refreshed
    (best-effort — an index failure never fails the save; the index is a
    rebuildable cache and a stale row is detected on the next listing).

    Returns:
        The path of the written ``session.json``.

    Raises:
        SessionIntegrityError: Broken ordering, or a ``session_id`` that is not
            a ULID (it names the directory written to).
    """
    validate_ordering(manifest)
    path = session_manifest_path(manifest.session_id, root)
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(
        path,
        (json.dumps(manifest.to_json_dict(), indent=2) + "\n").encode("utf-8"),
        mode=None,
    )
    # Deferred import: the index module imports this one.
    from novafabric.session.index import upsert_session

    upsert_session(path.parent.name, root=root)
    return path


def load_session(
    session_id: str,
    root: Path | None = None,
    *,
    follow_links: bool = True,
    max_bytes: int | None = None,
) -> SessionManifest:
    """Load and integrity-check one session manifest.

    Raises:
        SessionNotFoundError: No manifest exists for *session_id*.
        SessionIntegrityError: *session_id* is not a ULID, the manifest is
            malformed or breaks ordering, or it declares a different
            ``session_id`` than the directory it was read from.
        SessionTooLargeError: The manifest is over *max_bytes* and was not read.

    Without *follow_links* a session whose directory or manifest is a link is not found.
    """
    path = session_manifest_path(session_id, root)
    linked = not follow_links and (path.parent.is_symlink() or path.is_symlink())
    if linked or not path.is_file():
        raise SessionNotFoundError(
            f"unknown session {session_id!r}: no {SESSION_MANIFEST_FILENAME} "
            f"under {path.parent.parent}"
        )
    manifest = load_manifest_file(path, max_bytes=max_bytes)
    if manifest.session_id != session_id:
        # save_session writes to the directory named by manifest.session_id, so
        # a copied or edited manifest would otherwise overwrite another session.
        raise SessionIntegrityError(
            f"{path} declares session_id {manifest.session_id!r}, not {session_id!r}; "
            "a session directory must be named after the session it holds"
        )
    return manifest


def load_manifest_file(path: Path, *, max_bytes: int | None = None) -> SessionManifest:
    """Parse and integrity-check one ``session.json`` file.

    Raises:
        SessionIntegrityError: Unreadable JSON, a schema violation, or an
            ordering violation.
        SessionTooLargeError: The file is over *max_bytes* (``None``: any size).
    """
    try:
        if max_bytes is None:
            text = path.read_text(encoding="utf-8")
        else:
            with path.open("rb") as handle:
                data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise SessionTooLargeError(f"{path} is over the limit of {max_bytes} bytes")
            text = data.decode("utf-8")
        raw = json.loads(text)
        manifest = SessionManifest.model_validate(raw)
    except (ValueError, OSError) as exc:  # json, pydantic, io
        raise SessionIntegrityError(
            f"unreadable session manifest {path}: {exc}"
        ) from without_document(exc)
    validate_ordering(manifest)
    return manifest


def session_dir_entries(base: Path, *, follow_links: bool = True) -> list[tuple[str, Path]]:
    """``(dir_name, manifest_path)`` for every session directory under *base*.

    The single entry filter shared by the authoritative scan
    (:func:`list_sessions`) and the index freshness check
    (:mod:`novafabric.session.index`), so the two can never disagree about
    which sessions exist. A candidate is a *real* directory (a symlinked
    directory is skipped — it could alias another session or point outside
    the root) holding a regular-file ``session.json``. Sorted by name. Without
    *follow_links* a manifest that is a link is left out too.
    """
    if not base.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    with os.scandir(base) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            path = Path(entry.path) / SESSION_MANIFEST_FILENAME
            if path.is_file() and (follow_links or not path.is_symlink()):
                found.append((entry.name, path))
    return sorted(found)


def list_sessions(root: Path | None = None) -> list[SessionManifest]:
    """Enumerate sessions by scanning the sessions root (newest first).

    The authoritative directory scan; the ADR-0122 P3 SQLite index
    (:func:`novafabric.session.index.list_sessions_fast`) is a cache over it
    and falls back to this function whenever it is missing or stale. ULIDs
    are time-prefixed so lexicographic order is creation order.
    Unreadable manifests are warned about and skipped, never fatal;
    symlinked session directories are skipped (:func:`session_dir_entries`).
    """
    return [manifest for manifest in iter_sessions(root) if manifest is not None]


def iter_sessions(
    root: Path | None = None,
    *,
    follow_links: bool = True,
    max_bytes: int | None = None,
    quote_errors: bool = True,
) -> Iterator[SessionManifest | None]:
    """Each session of :func:`list_sessions`, read when asked for; ``None`` if unreadable.

    A manifest over *max_bytes* counts as unreadable. Without *quote_errors* the log
    names the error class of an unreadable one, not its text, which can quote the file.
    """
    entries = session_dir_entries(sessions_root(root), follow_links=follow_links)
    for _name, path in reversed(entries):
        try:
            manifest = load_manifest_file(path, max_bytes=max_bytes)
        except SessionIntegrityError as exc:
            if quote_errors:
                logger.warning("Skipping unreadable session manifest: %s", exc)
            else:
                cause = type(exc.__cause__ or exc).__name__
                logger.warning("Skipping unreadable session manifest %s (%s)", path, cause)
            yield None
        else:
            yield manifest


def capsule_manifest_digest(capsule_dir: Path) -> str:
    """``sha256:<hex>`` over the member capsule's ``capsule.yaml`` bytes."""
    try:
        raw = read_capsule_file(capsule_dir, "capsule.yaml", operation="a session")
    except (FileNotFoundError, CapsuleEntryError):
        raise NotACapsuleError(
            f"{capsule_dir} has no regular capsule.yaml (links are never followed) "
            "— not a Run Capsule"
        ) from None
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def parse_capsule_ref(capsule_ref: str) -> tuple[str | None, str]:
    """Split a ``[<path>@]sha256:<hex>`` ref into ``(path_prefix, digest)``."""
    match = _CAPSULE_REF_PATTERN.match(capsule_ref)
    if match is None:
        raise SessionIntegrityError(f"malformed capsule_ref {capsule_ref!r}")
    return match.group("path"), "sha256:" + match.group("digest")


def _relative_ref_path(capsule_dir: Path, session_dir: Path) -> str:
    """Portable path prefix for a capsule ref, relative to the manifest dir."""
    try:
        return os.path.relpath(capsule_dir.resolve(), session_dir.resolve())
    except ValueError:  # pragma: no cover - different drives (Windows only)
        return str(capsule_dir.resolve())


def add_member(
    manifest: SessionManifest,
    capsule_dir: Path,
    root: Path | None = None,
    role: str | None = None,
    reopen: bool = False,
) -> MemberRun:
    """Append *capsule_dir* as the next ordered member (in memory).

    Reads the member capsule (never writes it — one capsule, one writer),
    auto-assigns the next ``sequence``, and records a content-addressed
    ``capsule_ref`` (relative path + sha256 of ``capsule.yaml``). The caller
    persists with :func:`save_session`, holding :func:`session_lock` from the load.

    Raises:
        SessionFinalizedError: The session is finalized and ``reopen`` is False.
        NotACapsuleError: *capsule_dir* is not a readable Run Capsule.
        DuplicateMemberError: The capsule is already a member of this session.
    """
    if manifest.finalized_at is not None and not reopen:
        raise SessionFinalizedError(
            f"session {manifest.session_id} was finalized at "
            f"{manifest.finalized_at}; pass reopen to add more members"
        )

    manifest_file = capsule_dir / "capsule.yaml"
    if not manifest_file.is_file():
        raise NotACapsuleError(f"{capsule_dir} has no capsule.yaml — not a Run Capsule")
    try:
        capsule = _bounded_yaml.safe_load(
            read_capsule_file(capsule_dir, "capsule.yaml", operation="a session").decode("utf-8")
        )
    except CapsuleEntryError as exc:
        raise NotACapsuleError(f"capsule.yaml in {capsule_dir} not read: {exc}") from exc
    except yaml.YAMLError as exc:
        raise NotACapsuleError(f"unreadable capsule.yaml in {capsule_dir}: {exc}") from exc
    if not isinstance(capsule, dict) or "run_id" not in capsule:
        raise NotACapsuleError(f"{manifest_file} carries no run_id — not a Run Capsule")

    run_id = str(capsule["run_id"])
    if any(m.run_id == run_id for m in manifest.member_runs):
        raise DuplicateMemberError(
            f"run {run_id} is already a member of session {manifest.session_id} "
            "(a capsule appears at most once per session)"
        )

    # Manifest-wins advisory check: a capsule-side back-reference that points
    # at a DIFFERENT session is recorded verbatim in that capsule; the session
    # manifest being built here stays authoritative (warn, never repair).
    capsule_session_id = capsule.get("session_id")
    if capsule_session_id is not None and capsule_session_id != manifest.session_id:
        logger.warning(
            "capsule %s carries session_id %s but is being added to session %s "
            "— the session manifest is authoritative (capsule fields are advisory)",
            run_id,
            capsule_session_id,
            manifest.session_id,
        )

    session_dir = session_manifest_path(manifest.session_id, root).parent
    digest = capsule_manifest_digest(capsule_dir)
    member = MemberRun(
        run_id=run_id,
        capsule_ref=f"{_relative_ref_path(capsule_dir, session_dir)}@{digest}",
        sequence=(max(m.sequence for m in manifest.member_runs) + 1 if manifest.member_runs else 0),
        started_at=str(capsule.get("created_at", _now())),
        role=role,
    )
    capsule_sequence = capsule.get("sequence")
    if (
        capsule_session_id == manifest.session_id
        and capsule_sequence is not None
        and capsule_sequence != member.sequence
    ):
        logger.warning(
            "capsule %s carries sequence %s but session %s assigns sequence %s "
            "— the session manifest is authoritative (capsule fields are advisory)",
            run_id,
            capsule_sequence,
            manifest.session_id,
            member.sequence,
        )
    manifest.member_runs.append(member)
    return member
