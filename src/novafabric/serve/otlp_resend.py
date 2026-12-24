"""An OTLP trace request that is sent again gets the capsules it already made (ADR-0344).

An exporter that does not see our answer in time sends the same bytes again. Before,
that made a second capsule, and any total over both counted the run twice.

A request is recognised by a keyed digest (:func:`request_digest`). A small SQLite
index under ``$NOVAFABRIC_HOME/otlp-requests`` maps it to the ids of its capsules, so
one request costs one primary-key lookup whatever the size of the capsule store. The
index holds digests, capsule ids and counts, never content.

- **Who.** ``nova serve`` has no tenants: the principal is the presented credential,
  and its digest is part of the key. Two credentials that send the same bytes get two
  unrelated digests, so neither the answer, nor the time it takes, nor the digest in
  the manifest tells one that the other sent them.
- **Half-way failures.** The ids are planned before the first write, and each is
  marked when its capsule is finished. A later attempt keeps the finished capsules and
  writes the others. Attempts are serialised by ``flock``, which the kernel releases
  when a process dies, so no lease has to run out.
- **Deleted capsules.** A finished capsule that is gone was removed on purpose, by
  retention, erasure or a person. It is not written again: an automatic retry must not
  undo that.
- **Failures here** never fail an ingest. Without the key or the index the request is
  ingested as if it were new, and a WARNING says so.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from fastapi import HTTPException

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_capsule_file
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._paths import nova_home
from novafabric._sqlite_util import connect_sqlite
from novafabric.capsule._manifest_write import (
    MANIFEST_NAME,
    ManifestWriteError,
    is_sealed,
)
from novafabric.capsule._recorded_manifest import write_recorded_manifest
from novafabric.capture._ulid import new_ulid
from novafabric.capture.content_digest import keyed_digest
from novafabric.otel.content_gate import resolve_content_mode, resolve_digester
from novafabric.otel.genai_emitter import MAPPING_VERSION
from novafabric.pii._private_sqlite import prepare_private_database

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows: one server process at a time
    _fcntl = None  # type: ignore[assignment]

__all__ = [
    "MAX_REMEMBERED",
    "RECEIVED_AGAIN_KEY",
    "REQUEST_DIGEST_KEY",
    "Attempt",
    "Slot",
    "begin",
    "count_in_capsule",
    "exclusive",
    "finish",
    "index_path",
    "request_digest",
    "slot_state",
    "stored_manifest",
]

_log = logging.getLogger(__name__)

#: Manifest metadata: the digest of the request a capsule was made from.
REQUEST_DIGEST_KEY: Final[str] = "otlp.request_digest"
#: Manifest metadata of an unsealed capsule: how often its request came again.
RECEIVED_AGAIN_KEY: Final[str] = "otlp.request_received_again"

#: Requests the index remembers; the oldest are forgotten first.
MAX_REMEMBERED: Final[int] = 100_000
#: Longest wait for another copy of the same request, in seconds. After it the answer
#: is a 503 with ``Retry-After``, which OTLP exporters retry.
MAX_WAIT_S: Final[float] = 60.0
_POLL_S = 0.05
_DOMAIN = "otlp.request"
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024

#: Everything a broken home, index, link or manifest can raise here.
_INDEX_ERRORS = (OSError, sqlite3.Error, ValueError, ManifestWriteError, yaml.YAMLError)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    digest   TEXT NOT NULL UNIQUE,
    capsules TEXT NOT NULL,
    received INTEGER NOT NULL,
    first_at TEXT NOT NULL,
    last_at  TEXT NOT NULL
)
"""

SlotState = Literal["kept", "deleted", "unwritten"]


@dataclass
class Slot:
    """One capsule of a request: its id, and whether it was finished."""

    capsule_id: str
    finished: bool = False


@dataclass
class Attempt:
    """What the index knows about a request that is being handled now."""

    digest: str
    slots: list[Slot] = field(default_factory=list)
    #: times this request came before; 0 for a new one.
    received_before: int = 0


def request_digest(
    body: bytes, *, media_type: str, credential: str, capsule_dir: Path, split: bool
) -> str | None:
    """The keyed digest of one request, or ``None`` when no digest key is available.

    *body* is the request after gunzip, so a retry compares equal whether or not it is
    compressed. The digest also covers what decides the outcome: the encoding, who sent
    it, the capsule store, splitting, the content mode and the mapping version. The key
    is the installation's content-digest key.
    """
    key = resolve_digester().key
    if key is None:
        return None
    bound = [
        hashlib.sha256(credential.encode("utf-8", "surrogatepass")).hexdigest(),
        "protobuf" if media_type == "application/x-protobuf" else "json",
        str(capsule_dir.resolve()),
        split,
        resolve_content_mode(None).value,
        MAPPING_VERSION,
        hashlib.sha256(body).hexdigest(),
    ]
    return keyed_digest(key, json.dumps(bound), domain=_DOMAIN)


def index_path() -> Path:
    """``$NOVAFABRIC_HOME/otlp-requests/index.db``."""
    return nova_home() / "otlp-requests" / "index.db"


# ── one attempt at a time ────────────────────────────────────────────────────

#: Digests being handled in this process.
_active: set[str] = set()


def _try_lock(digest: str) -> int | None:
    """An open, locked file descriptor (-1 without ``flock``), or ``None`` when busy.

    One of 256 files, chosen by the digest: a fixed number of files, at the price that
    two unrelated requests can now and then wait for each other.
    """
    if _fcntl is None:  # pragma: no cover - Windows
        return -1
    directory = index_path().parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(directory / f"lock-{digest[:2].lower()}", flags, 0o600)
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


@asynccontextmanager
async def exclusive(digest: str) -> AsyncIterator[None]:
    """Hold *digest* while its request is handled; a second copy waits for the first.

    Polls instead of blocking a worker thread: with every thread waiting, the attempt
    they wait for could not write. Raises a 503 after :data:`MAX_WAIT_S`.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + MAX_WAIT_S
    while True:
        fd: int | None = None
        if digest not in _active:
            try:
                fd = _try_lock(digest)
            except OSError as exc:
                _log.warning(
                    "OTLP trace ingest: no lock between server processes (%s); a copy sent "
                    "to another process at the same time makes a second capsule",
                    type(exc).__name__,
                )
                fd = -1
        if fd is not None:
            break
        if loop.time() >= deadline:
            raise HTTPException(
                status_code=503,
                detail="the same request is still being stored; try again",
                headers={"Retry-After": "5"},
            )
        await asyncio.sleep(_POLL_S)
    _active.add(digest)
    try:
        yield
    finally:
        _active.discard(digest)
        if fd >= 0:
            os.close(fd)  # and with it the lock


# ── the index ────────────────────────────────────────────────────────────────


def _open() -> sqlite3.Connection:
    path = index_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    prepare_private_database(path)
    conn = connect_sqlite(path)
    try:
        conn.execute(_SCHEMA)
    except BaseException:
        conn.close()
        raise
    return conn


def _dump(slots: list[Slot]) -> str:
    return json.dumps([[slot.capsule_id, slot.finished] for slot in slots])


def _warn_unindexed(exc: BaseException) -> None:
    _log.warning(
        "OTLP trace ingest: the request index is not usable (%s); the request is ingested, "
        "but if it is sent again it makes a second capsule",
        type(exc).__name__,
    )


def begin(digest: str, capsules: int) -> Attempt | None:
    """Look *digest* up, and plan *capsules* ids for it when it is new.

    ``None`` when the index cannot be used. Call it inside :func:`exclusive`.
    """
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with closing(_open()) as conn, conn:
            row = conn.execute(
                "SELECT capsules, received FROM requests WHERE digest = ?", (digest,)
            ).fetchone()
            if row is not None:
                slots = [Slot(str(name), bool(done)) for name, done in json.loads(row[0])]
                if len(slots) == capsules:
                    conn.execute(
                        "UPDATE requests SET received = received + 1, last_at = ? "
                        "WHERE digest = ?",
                        (now, digest),
                    )
                    return Attempt(digest, slots, int(row[1]))
                # Another version grouped the spans in another way: start again.
                conn.execute("DELETE FROM requests WHERE digest = ?", (digest,))
            slots = [Slot(new_ulid()) for _ in range(capsules)]
            added = conn.execute(
                "INSERT INTO requests (digest, capsules, received, first_at, last_at) "
                "VALUES (?, ?, 1, ?, ?)",
                (digest, _dump(slots), now, now),
            )
            conn.execute(
                "DELETE FROM requests WHERE seq <= ?", ((added.lastrowid or 0) - MAX_REMEMBERED,)
            )
            return Attempt(digest, slots)
    except (*_INDEX_ERRORS, TypeError) as exc:
        _warn_unindexed(exc)
        return None


def _save(attempt: Attempt) -> None:
    try:
        with closing(_open()) as conn, conn:
            conn.execute(
                "UPDATE requests SET capsules = ? WHERE digest = ?",
                (_dump(attempt.slots), attempt.digest),
            )
    except _INDEX_ERRORS as exc:
        _warn_unindexed(exc)


def finish(attempt: Attempt, number: int, capsule: Path) -> None:
    """Record that *capsule*, of slot *number*, is written.

    Not when it has no manifest: its secret scan failed, and a retry may do better.
    """
    if os.path.lexists(capsule / MANIFEST_NAME):
        attempt.slots[number].finished = True
        _save(attempt)


def slot_state(attempt: Attempt, number: int, capsule_dir: Path) -> SlotState:
    """Whether the capsule of slot *number* is there, was removed, or is still to write.

    An unfinished one gets a new id: what the failed attempt left is not touched, and
    ``nova doctor --recover`` can still read it.
    """
    slot = attempt.slots[number]
    target = capsule_dir / slot.capsule_id
    if slot.finished:
        return "kept" if os.path.lexists(target / MANIFEST_NAME) else "deleted"
    if not os.path.lexists(target):
        return "unwritten"
    manifest = stored_manifest(target)
    # An attempt can die after the manifest and before the index: the manifest decides.
    if (
        manifest is not None
        and manifest["metadata"].get(REQUEST_DIGEST_KEY) == attempt.digest
        and incomplete_capsule_kind(target) is None
    ):
        return "kept"
    attempt.slots[number] = Slot(new_ulid())
    _save(attempt)
    return "unwritten"


# ── the capsule ──────────────────────────────────────────────────────────────


def stored_manifest(capsule: Path) -> dict[str, Any] | None:
    """The manifest of *capsule*, with a ``metadata`` mapping, or ``None`` if unreadable."""
    try:
        raw = read_capsule_file(
            capsule, MANIFEST_NAME, operation="OTLP ingest", max_bytes=_MAX_MANIFEST_BYTES
        )
        manifest = _bounded_yaml.safe_load(raw.decode("utf-8"))
    except (*_INDEX_ERRORS, RecursionError):
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("metadata"), dict):
        return None
    return manifest


def count_in_capsule(capsule: Path, *, actor: str) -> bool:
    """Count one more delivery in the manifest of *capsule*; ``False`` when not written.

    A capsule that is sealed, or that a legal hold or WORM lock covers, is never touched:
    for it the index and the server log hold the count. The change is an atomic
    replacement of ``capsule.yaml`` alone, with one ``capsule.rewrite`` audit entry in the
    name of *actor*; when the audit log cannot take that entry, nothing is counted.
    """
    from novafabric.audit._rewrite import RewriteUnrecordedError  # noqa: PLC0415

    if is_sealed(capsule):
        return False
    manifest = stored_manifest(capsule)
    if manifest is None:
        return False
    before = str(manifest["metadata"].get(RECEIVED_AGAIN_KEY, "0"))
    count = int(before) if before.isascii() and before.isdigit() and len(before) < 10 else 0
    manifest["metadata"][RECEIVED_AGAIN_KEY] = str(count + 1)
    try:
        write_recorded_manifest(
            capsule,
            yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
            command="POST /api/otlp/v1/traces",
            actor=actor,
        )
    except RewriteUnrecordedError as exc:
        _log.error("OTLP trace ingest: %s", exc)
    except _INDEX_ERRORS as exc:
        _log.warning(
            "OTLP trace ingest: capsule %s does not say it was received again: %s",
            capsule.name,
            exc if isinstance(exc, ManifestWriteError) else type(exc).__name__,
        )
        return False
    return True
