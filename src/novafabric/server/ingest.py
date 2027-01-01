"""Hardened capsule-ingest helpers (ADR-0203 P1, experimental).

Implements the normative streaming algorithm from
``the private design/spec/ingest-hardening-v0.md`` for ``POST /v0/capsules``:

- ``Content-Length`` fast-path rejection (413 ``payload_too_large``);
- chunked spool-to-disk body read with authoritative byte counting;
- ZIP central-directory prechecks and streamed, re-measured zip-bomb guards
  (422 ``zip_guard_violation`` with ``details.reason``);
- member-name guard closing the ADR-0203 Context §4 zip-slip traversal;
- streamed member extraction (never ``zf.read(member)``) into a caller-owned
  temp directory, so peak memory is O(``spool_chunk_bytes``).

Everything is bounded: one spool file per in-flight request, chunked reads,
chunked decompression, no unbounded buffering. Stdlib only (ADR-0024).
"""

from __future__ import annotations

import errno
import io
import logging
import lzma
import os
import shutil
import tempfile
import time as _time
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from fastapi import UploadFile

from novafabric.serve.paths import MAX_PATH_CHARS
from novafabric.server.config import IngestConfig
from novafabric.server.errors import (
    BadRequestError,
    PayloadTooLargeError,
    StorageWriteError,
    ValidationError,
)

logger = logging.getLogger(__name__)

# ``details.reason`` vocabulary (closed set, spec v0).
REASON_ENTRY_COUNT = "entry_count"
REASON_TOTAL_UNCOMPRESSED = "total_uncompressed"
REASON_COMPRESSION_RATIO = "compression_ratio"
REASON_UNSAFE_MEMBER_NAME = "unsafe_member_name"
REASON_NO_CAPSULE_ROOT = "no_capsule_root"

#: Ratio floor (normative): the compression-ratio guard is evaluated only once
#: the decompressed size exceeds this — tiny, highly compressible files must
#: not trip it.
RATIO_FLOOR_BYTES = 1_048_576  # 1 MiB

#: Spool + temp-extract directory, kept on the same filesystem as the capsule
#: store so the final publish rename is atomic.
SPOOL_DIR_NAME = ".ingest-tmp"

#: How far back a spool entry must be before it can be considered ownerless.
#: An upload is bounded by the ingest size cap and takes minutes at most, so an
#: hour is far beyond any live request while still reclaiming promptly after a
#: crash. This is the term that makes reaping safe under ``--workers N``, where
#: each worker reaps with its own start time (B9 follow-up).
SPOOL_REAP_GRACE_S = 3600.0


# --------------------------------------------------------------------------- #
# Error builders
# --------------------------------------------------------------------------- #


def _too_large(limit: int, received: int) -> PayloadTooLargeError:
    return PayloadTooLargeError(
        f"Upload exceeds max_upload_bytes ({limit}).",
        details={"limit_bytes": limit, "received_bytes": received},
    )


def _guard_violation(
    reason: str,
    message: str,
    limit: float,
    observed: float,
    member: str | None = None,
) -> ValidationError:
    details: dict[str, Any] = {"reason": reason, "limit": limit, "observed": observed}
    if member is not None:
        details["member"] = member
    return ValidationError(message, code="zip_guard_violation", details=details)


#: ZIP general-purpose flag bit 0: the member is encrypted (traditional PKWARE).
_ENCRYPTED_FLAG = 0x1

#: What :mod:`zipfile` and its decompressors raise for a member whose bytes are
#: bad: a CRC mismatch or a bad local header (``BadZipFile``), corrupt deflate or
#: LZMA data, a truncated member (``EOFError``), or a compression method this
#: Python cannot read (``NotImplementedError``). All describe the uploaded
#: archive, never the server, so they are a 400 like an unreadable ZIP, not a 500.
_CORRUPT_MEMBER_ERRORS: tuple[type[BaseException], ...] = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    NotImplementedError,
)


#: The methods a sized read inflates in steps on every supported Python, and the only
#: ones the clients write. Some releases inflate a bzip2 or LZMA member whole for one
#: sized read, before any guard here sees a byte of it.
_STEPPED_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


def _unreadable_member(name: str, why: str) -> BadRequestError:
    return BadRequestError(f"Archive member '{name}' cannot be read: {why}.")


def _open_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> IO[bytes]:
    """``zf.open(info)``, with an unreadable member reported as a 400."""
    if info.flag_bits & _ENCRYPTED_FLAG:
        # zipfile would raise a bare RuntimeError asking for a password.
        raise _unreadable_member(info.filename, "it is encrypted")
    if info.compress_type not in _STEPPED_METHODS:
        raise _unreadable_member(
            info.filename, f"compression method {info.compress_type} is not accepted"
        )
    try:
        return zf.open(info)
    except _CORRUPT_MEMBER_ERRORS as exc:
        raise _unreadable_member(info.filename, str(exc) or type(exc).__name__) from exc


def _read_member_chunk(src: IO[bytes], size: int, info: zipfile.ZipInfo) -> bytes:
    """``src.read(size)``, with corrupt member data reported as a 400."""
    try:
        return src.read(size)
    except _CORRUPT_MEMBER_ERRORS as exc:
        raise _unreadable_member(info.filename, str(exc) or type(exc).__name__) from exc
    except OSError as exc:
        # The bz2 decompressor reports corrupt data as an OSError without an errno. One
        # with an errno is the server's own disk and stays a 500.
        if info.compress_type == zipfile.ZIP_BZIP2 and exc.errno is None:
            raise _unreadable_member(info.filename, "corrupt bzip2 data") from exc
        raise


@contextmanager
def storage_refusals() -> Iterator[None]:
    """Report a full or read-only store as :class:`StorageWriteError` (507 / 503).

    Every path an ingest writes is the server's own, so these errors never describe
    the uploaded archive. Any other ``OSError`` (a broken disk) propagates: a 500.
    """
    try:
        yield
    except OSError as exc:
        refused = StorageWriteError.of(exc)
        if refused is None:
            raise
        logger.warning("capsule upload refused, the store cannot be written: %s", exc)
        raise refused from exc


# --------------------------------------------------------------------------- #
# Step 1 — Content-Length fast path
# --------------------------------------------------------------------------- #


def check_content_length(content_length: str | None, limits: IngestConfig) -> None:
    """Reject a declared-oversize request before reading any body bytes.

    ``received_bytes`` in the envelope is the *declared* length on this path.
    A missing or unparseable header falls through to the authoritative
    counted-stream path in :func:`spool_upload`.
    """
    if not limits.max_upload_bytes or content_length is None:
        return
    try:
        declared = int(content_length)
    except ValueError:
        return
    if declared > limits.max_upload_bytes:
        raise _too_large(limits.max_upload_bytes, declared)


# --------------------------------------------------------------------------- #
# Step 2 — chunked spool to disk (authoritative size enforcement)
# --------------------------------------------------------------------------- #


def reap_orphaned_spools(spool_dir: Path, *, started_at: float) -> int:
    """Delete ingest temporaries that cannot belong to any live request.

    The spool directory holds two kinds of transient: the ``.spool`` file the
    body streams into, and the ``<run_id>.<hex>`` directory the archive extracts
    into. Both are owned by one request and removed on every exit path — but a
    crash between creation and cleanup strands them, and nothing ever reclaimed
    them. One such orphan was measured surviving 52 minutes and a full service
    restart on a busy hub (B9). The leak is small per event and unbounded in time.

    Both kinds are reaped. Reaping only the file was the first cut, and a live
    crash-injection run on Azure showed why that is not enough: killing the hub
    during extraction reclaimed a 201 MB spool and left a 28 MB extraction
    directory behind for good. A partial reaper still leaks, just more slowly.

    *started_at* is this process's start time. An entry is reaped only when it
    is older than **both** that and ``now - SPOOL_REAP_GRACE_S``.

    Requiring both matters under ``--workers N``. Each worker runs its own
    lifespan, so each runs this reaper with its *own* start time, and uvicorn
    respawns a worker that dies. A worker respawned at T would see every other
    worker's in-flight spool (created before T) as "predating the current
    server" and delete it mid-upload — the file *and* the half-extracted
    directory. Measured: a reaper given a start time 50 ms after two in-flight
    entries removed both. The grace period is the half that holds in a
    multi-process deployment; the start time only narrows it further on a single
    one.

    Everything under the spool directory is transient by construction —
    published capsules live in the capsule store, reached by an atomic rename
    out of here — so age is a sufficient test once it is measured against a
    horizon no live request can be behind.

    Fail-open — a missing directory or an unreadable entry returns/skips rather
    than raising, because reclamation must never prevent the server starting.
    Returns the number of entries removed.
    """
    removed = 0
    # Older than this process AND older than any plausible in-flight upload.
    # min() is "older than both": on a fresh boot the grace term dominates, and
    # on a respawn it is what stops this worker eating a sibling's upload.
    cutoff = min(started_at, _time.time() - SPOOL_REAP_GRACE_S)
    try:
        entries = list(spool_dir.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            is_dir = entry.is_dir()
            if not is_dir and entry.suffix != ".spool":
                continue
            if entry.stat().st_mtime >= cutoff:
                continue  # may belong to an in-flight request, here or in a sibling worker
            if is_dir:
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink()
            removed += 1
        except OSError:  # pragma: no cover — racing cleanup or permissions
            continue
    return removed


async def spool_upload(
    upload: UploadFile, spool_dir: Path, limits: IngestConfig
) -> tuple[Path, int]:
    """Stream the upload to a named spool file in bounded chunks.

    Returns ``(spool_path, received_bytes)``. The caller owns the spool file
    and must delete it on every exit path. Raises
    :class:`PayloadTooLargeError` the moment the byte count exceeds
    ``max_upload_bytes`` — this holds even when ``Content-Length`` is absent
    or lies. The partial spool is removed on every error.
    """
    spool_dir.mkdir(parents=True, exist_ok=True)
    cap = limits.max_upload_bytes
    received = 0
    fh = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed below, inside the try
        dir=spool_dir, suffix=".spool", delete=False
    )
    spool_path = Path(fh.name)
    try:
        # The close is inside the try: it writes the last buffered bytes, so on a full
        # volume it is the close that fails, and the spool file must go then too.
        with fh:
            while True:
                chunk = await upload.read(limits.spool_chunk_bytes)
                if not chunk:
                    break
                received += len(chunk)
                if cap and received > cap:
                    raise _too_large(cap, received)
                fh.write(chunk)
    except BaseException:
        spool_path.unlink(missing_ok=True)
        raise
    return spool_path, received


# --------------------------------------------------------------------------- #
# Member-name length and depth
# --------------------------------------------------------------------------- #

#: The most segments a member name may have. NovaFabric writes at most four (the
#: capsule's folder, then ``scores/<run>/<seal>.jsonl``), and each level costs work
#: for every member below it.
MAX_MEMBER_SEGMENTS = 32

#: How much of a refused name the answer carries.
_SHOWN_NAME_CHARS = 120


def check_member_names(names: Iterable[str]) -> None:
    """Refuse a member name too long or too deep, before any path is built from it.

    The length limit is that of a request path; the depth limit is lower.
    """
    for name in names:
        chars = len(name)
        segments = name.strip("/").count("/") + 1
        if chars > MAX_PATH_CHARS:
            limit, observed, unit = MAX_PATH_CHARS, chars, "characters"
        elif segments > MAX_MEMBER_SEGMENTS:
            limit, observed, unit = MAX_MEMBER_SEGMENTS, segments, "segments"
        else:
            continue
        shown = name[:_SHOWN_NAME_CHARS]
        raise _guard_violation(
            REASON_UNSAFE_MEMBER_NAME,
            f"Archive member name starting '{shown}' has more than {limit} {unit}.",
            limit,
            observed,
            member=shown,
        )


def check_directory_count(names: Iterable[str], limits: IngestConfig) -> None:
    """Refuse an archive that implies more directories than it may have entries.

    A directory counts whether or not it is listed. Call after
    :func:`check_member_names`, which bounds the work done for each name here.
    """
    limit = limits.zip_max_entries
    if not limit:
        return
    seen: set[str] = set()
    for name in names:
        prefix = ""
        for part in name.split("/")[:-1]:
            if part in ("", "."):
                continue
            prefix = f"{prefix}/{part}"
            seen.add(prefix)
        if len(seen) > limit:
            raise _guard_violation(
                REASON_ENTRY_COUNT,
                f"Archive names more than zip_max_entries ({limit}) directories.",
                limit,
                len(seen),
            )


# --------------------------------------------------------------------------- #
# Step 3 — central-directory prechecks (advisory; step 5 re-measures)
# --------------------------------------------------------------------------- #

#: Room for one entry in the central directory: 46 bytes of header, the name, and
#: the extra fields and comment a ZIP writer adds. Capsule names are far shorter.
_DIRECTORY_BYTES_PER_ENTRY = 512


def check_directory_size(path: Path, limits: IngestConfig) -> None:
    """Refuse a central directory too large for ``zip_max_entries``, before it is read.

    :class:`zipfile.ZipFile` builds an object for every entry as it opens, so the
    entry count of :func:`precheck_central_directory` is checked after the memory
    is already spent. A file that is no ZIP is left for ``ZipFile`` to refuse.
    """
    if not limits.zip_max_entries:
        return
    limit = limits.zip_max_entries * _DIRECTORY_BYTES_PER_ENTRY
    # The end record as ``ZipFile`` itself reads it, ZIP64 included.
    with path.open("rb") as handle:
        try:
            end = zipfile._EndRecData(handle)  # type: ignore[attr-defined]  # noqa: SLF001
        except OSError:
            return
    if end is None:
        return
    size = end[zipfile._ECD_SIZE]  # type: ignore[attr-defined]  # noqa: SLF001
    if size > limit:
        raise _guard_violation(
            REASON_ENTRY_COUNT,
            f"Archive's central directory is {size} bytes; zip_max_entries "
            f"({limits.zip_max_entries}) allows {limit}.",
            limit,
            size,
        )


def precheck_central_directory(zf: zipfile.ZipFile, limits: IngestConfig) -> None:
    """Reject early on attacker-declared metadata; streaming re-verifies."""
    infos = zf.infolist()
    if limits.zip_max_entries and len(infos) > limits.zip_max_entries:
        raise _guard_violation(
            REASON_ENTRY_COUNT,
            f"Archive has {len(infos)} entries; zip_max_entries is "
            f"{limits.zip_max_entries}.",
            limits.zip_max_entries,
            len(infos),
        )
    check_member_names(i.filename for i in infos)
    check_directory_count((i.filename for i in infos), limits)
    if limits.zip_max_uncompressed_bytes:
        declared = sum(i.file_size for i in infos)
        if declared > limits.zip_max_uncompressed_bytes:
            raise _guard_violation(
                REASON_TOTAL_UNCOMPRESSED,
                f"Archive declares {declared} uncompressed bytes; "
                f"zip_max_uncompressed_bytes is "
                f"{limits.zip_max_uncompressed_bytes}.",
                limits.zip_max_uncompressed_bytes,
                declared,
            )


# --------------------------------------------------------------------------- #
# Step 4 — guarded single-member read (manifest peek)
# --------------------------------------------------------------------------- #


def read_member_guarded(
    zf: zipfile.ZipFile, name: str, limits: IngestConfig
) -> bytes:
    """Chunked decompression of one member with the per-member guards live.

    Used only for the ``capsule.yaml`` peek that must happen before
    extraction (run_id resolution + duplicate/orphan checks). Memory is
    bounded by the zip guards, not by the archive's declared sizes. A member
    that is encrypted or corrupt raises :class:`BadRequestError` (400).
    """
    info = zf.getinfo(name)
    compressed = max(info.compress_size, 1)
    out = io.BytesIO()
    produced = 0
    with _open_member(zf, info) as src:
        while True:
            chunk = _read_member_chunk(src, limits.spool_chunk_bytes, info)
            if not chunk:
                break
            produced += len(chunk)
            _check_member_guards(limits, name, produced, compressed)
            out.write(chunk)
    return out.getvalue()


def _check_member_guards(
    limits: IngestConfig, name: str, produced: int, compressed: int
) -> None:
    """Per-member caps, enforced as decompressed bytes are produced."""
    if (
        limits.zip_max_uncompressed_bytes
        and produced > limits.zip_max_uncompressed_bytes
    ):
        raise _guard_violation(
            REASON_TOTAL_UNCOMPRESSED,
            f"Member '{name}' exceeded zip_max_uncompressed_bytes "
            f"({limits.zip_max_uncompressed_bytes}) while decompressing.",
            limits.zip_max_uncompressed_bytes,
            produced,
            member=name,
        )
    if limits.zip_max_ratio and produced > RATIO_FLOOR_BYTES:
        ratio = produced / compressed
        if ratio > limits.zip_max_ratio:
            raise _guard_violation(
                REASON_COMPRESSION_RATIO,
                f"Member '{name}' expanded past {limits.zip_max_ratio:g}:1 "
                f"(observed {ratio:.1f}:1).",
                limits.zip_max_ratio,
                round(ratio, 1),
                member=name,
            )


# --------------------------------------------------------------------------- #
# Step 5 — member-name guard + streamed extraction
# --------------------------------------------------------------------------- #


def archive_strip_top(names: Iterable[str]) -> bool:
    """Whether one leading path component may be dropped from every member.

    True only when every *file* member shares a single top-level directory —
    the ``<run_id>/capsule.yaml`` layout of an archived capsule directory,
    where that directory is packaging and not part of the capsule.

    Any member sitting at the archive root, or a second distinct top-level
    directory, makes the strip destructive: ``outputs/stdout.txt`` would become
    ``stdout.txt`` and could overwrite a sibling that flattens onto the same
    name (ADR-0260). In those shapes nothing may be dropped.

    Deliberately does not validate names — the per-member ``..``/absolute-path
    guard in :func:`safe_member_relpath` remains the sole authority on safety.
    """
    tops: set[str] = set()
    for name in names:
        if name.endswith("/"):
            continue
        parts = Path(name).parts
        if parts and parts[0] in ("/", "\\"):
            parts = parts[1:]
        if len(parts) < 2:
            return False  # a member at the archive root
        tops.add(parts[0])
        if len(tops) > 1:
            return False
    return len(tops) == 1


def safe_member_relpath(name: str, *, strip_top: bool = True) -> Path | None:
    """Extraction-relative path for a member, or ``None`` for directory entries.

    Drops the leading path component when *strip_top* — which the caller
    determines once per archive via :func:`archive_strip_top`, because the
    decision cannot be made correctly from a single member's name.
    Rejects any name containing a ``..`` segment or resolving to an absolute
    path — the ADR-0203 Context §4 zip-slip guard.
    """
    if name.endswith("/"):
        return None
    parts = Path(name).parts
    if ".." in parts:
        raise _guard_violation(
            REASON_UNSAFE_MEMBER_NAME,
            f"Archive member '{name}' contains a '..' path segment.",
            0,
            0,
            member=name,
        )
    # Drop a leading root ('/') so absolute names are treated as relative,
    # matching the historical (incidental) behavior — then strip one level.
    if parts and parts[0] in ("/", "\\"):
        parts = parts[1:]
    if not parts:
        return None
    rel = Path(*parts[1:]) if (strip_top and len(parts) > 1) else Path(*parts)
    if rel.is_absolute():  # pragma: no cover — defense in depth
        raise _guard_violation(
            REASON_UNSAFE_MEMBER_NAME,
            f"Archive member '{name}' resolves to an absolute path.",
            0,
            0,
            member=name,
        )
    return rel


@dataclass
class _GuardState:
    """Running totals for the streamed (authoritative) archive guards."""

    limits: IngestConfig
    entries: int = 0
    total_uncompressed: int = 0
    total_compressed: int = field(default=0)

    def add_entry(self) -> None:
        self.entries += 1
        limit = self.limits.zip_max_entries
        if limit and self.entries > limit:
            raise _guard_violation(
                REASON_ENTRY_COUNT,
                f"Archive exceeded zip_max_entries ({limit}) while extracting.",
                limit,
                self.entries,
            )

    def add_bytes(self, n: int, member: str, member_compressed: int) -> None:
        self.total_uncompressed += n
        limits = self.limits
        if (
            limits.zip_max_uncompressed_bytes
            and self.total_uncompressed > limits.zip_max_uncompressed_bytes
        ):
            raise _guard_violation(
                REASON_TOTAL_UNCOMPRESSED,
                f"Archive exceeded zip_max_uncompressed_bytes "
                f"({limits.zip_max_uncompressed_bytes}) while decompressing.",
                limits.zip_max_uncompressed_bytes,
                self.total_uncompressed,
                member=member,
            )
        if (
            limits.zip_max_ratio
            and self.total_uncompressed > RATIO_FLOOR_BYTES
        ):
            denom = max(self.total_compressed + member_compressed, 1)
            ratio = self.total_uncompressed / denom
            if ratio > limits.zip_max_ratio:
                raise _guard_violation(
                    REASON_COMPRESSION_RATIO,
                    f"Archive total expanded past {limits.zip_max_ratio:g}:1 "
                    f"(observed {ratio:.1f}:1).",
                    limits.zip_max_ratio,
                    round(ratio, 1),
                    member=member,
                )


def _member_clash(name: str, rel: Path, why: str) -> ValidationError:
    return _guard_violation(
        REASON_UNSAFE_MEMBER_NAME,
        f"Archive member '{name}' cannot be extracted to '{rel.as_posix()}': {why}.",
        0,
        0,
        member=name,
    )


def _create_member_file(out_path: Path, name: str, rel: Path) -> IO[bytes]:
    """Create the extraction target for one member, parents included.

    *tmp_root* is a fresh directory only this request writes, so a path that
    already exists as the other kind (``EEXIST``/``ENOTDIR``/``EISDIR``) can only
    be a clash between two members, and ``ENAMETOOLONG`` is a name the archive
    chose. Those are the client's archive (422); any other ``OSError`` (a full
    disk) is the server's and propagates.
    """
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        return out_path.open("wb")
    except (FileExistsError, NotADirectoryError, IsADirectoryError) as exc:
        raise _member_clash(
            name, rel, "another member uses that path as both a file and a directory"
        ) from exc
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise _member_clash(name, rel, "the name is too long for the filesystem") from exc
        raise


def extract_archive(
    zf: zipfile.ZipFile, tmp_root: Path, limits: IngestConfig
) -> None:
    """Streamed, guarded extraction of every member into *tmp_root*.

    Never calls ``zf.read(member)`` — each member is decompressed through a
    bounded chunk loop, with the entry-count, total-uncompressed and
    compression-ratio guards re-measured as bytes are produced, aborting
    mid-member on violation. The caller owns *tmp_root* cleanup.

    Two members that extract to one path (an exact duplicate name, or
    ``a/x`` and ``a/./x``) are refused as ``unsafe_member_name``: the later
    one would silently replace the earlier (the B12 loss again). So is a
    member that clashes with another as file versus directory (``a`` and
    ``a/x``), or whose name is too long for the filesystem — both used to
    surface as an unhandled ``OSError`` (a 500). An encrypted or corrupt
    member raises :class:`BadRequestError` (400).
    """
    resolved_root = str(tmp_root.resolve())
    # Compared as text: ``is_relative_to`` builds a path for each level.
    under_root = os.path.join(resolved_root, "")
    state = _GuardState(limits=limits)
    check_member_names(m.filename for m in zf.infolist())
    check_directory_count((m.filename for m in zf.infolist()), limits)
    strip_top = archive_strip_top(m.filename for m in zf.infolist())
    claimed: set[Path] = set()
    checked: set[Path] = set()  # parents already found inside the root
    for member in zf.infolist():
        state.add_entry()
        rel = safe_member_relpath(member.filename, strip_top=strip_top)
        if rel is None:
            continue
        if rel in claimed:
            raise _member_clash(member.filename, rel, "another member extracts to the same path")
        claimed.add(rel)
        out_path = tmp_root / rel
        # Once for each parent: the root is fresh and no member makes a link.
        parent = out_path.parent
        if parent not in checked and not os.path.join(str(parent.resolve()), "").startswith(
            under_root
        ):
            # Defense in depth: unreachable while safe_member_relpath rejects
            # every `..` segment and absolute name (we also never create
            # symlinks), but kept as the normative spec check.
            raise _guard_violation(  # pragma: no cover
                REASON_UNSAFE_MEMBER_NAME,
                f"Archive member '{member.filename}' resolves outside the "
                f"extraction root.",
                0,
                0,
                member=member.filename,
            )
        checked.add(parent)
        member_compressed = max(member.compress_size, 1)
        produced = 0
        with _open_member(zf, member) as src, _create_member_file(
            out_path, member.filename, rel
        ) as dst:
            while True:
                chunk = _read_member_chunk(src, limits.spool_chunk_bytes, member)
                if not chunk:
                    break
                produced += len(chunk)
                _check_member_guards(
                    limits, member.filename, produced, member_compressed
                )
                state.add_bytes(len(chunk), member.filename, member_compressed)
                dst.write(chunk)
        state.total_compressed += member.compress_size


def assert_capsule_at_root(tmp_root: Path) -> None:
    """The extracted tree must carry ``capsule.yaml`` at its own root.

    :func:`archive_strip_top` deliberately declines to reshape an archive whose
    members do not share one top-level directory — there is no single root to
    strip, and guessing one merges two namespaces. What is left, though, is a
    directory that is not a capsule: ``capsule.yaml`` sits a level down, every
    reader misses it, and the upload still answered 201. Silent acceptance of an
    unreadable capsule is the same defect ADR-0260 removed, wearing its other
    face, so this rejects instead. Found by driving real capsules through real
    REST ingest on a live cluster; no unit test had posed the shape.
    """
    if (tmp_root / "capsule.yaml").is_file():
        return
    raise _no_capsule_root()


def _no_capsule_root() -> ValidationError:
    return _guard_violation(
        REASON_NO_CAPSULE_ROOT,
        "Archive did not yield capsule.yaml at the capsule root: members must "
        "either sit at the archive root or share exactly one top-level directory.",
        0,
        0,
    )


def manifest_member(names: list[str]) -> str:
    """The one member that extraction writes to ``<capsule>/capsule.yaml``.

    The manifest the ingest checks (run_id, parent, duplicate) must be the one
    it publishes, so this maps names exactly as :func:`extract_archive` does —
    never "the first name ending in ``capsule.yaml``", which a decoy such as
    ``pkg/notes/capsule.yaml`` wins (review server-08). Raises the
    ``no_capsule_root`` guard violation when no member lands at the root, and
    ``unsafe_member_name`` when several do (``capsule.yaml`` and
    ``./capsule.yaml``): extraction would let the last one silently overwrite
    the one that was checked.
    """
    strip_top = archive_strip_top(names)
    root = Path("capsule.yaml")
    hits = [n for n in names if safe_member_relpath(n, strip_top=strip_top) == root]
    if not hits:
        raise _no_capsule_root()
    if len(hits) > 1:
        raise _guard_violation(
            REASON_UNSAFE_MEMBER_NAME,
            f"{len(hits)} archive members extract to capsule.yaml: {hits}",
            0,
            0,
        )
    return hits[0]
