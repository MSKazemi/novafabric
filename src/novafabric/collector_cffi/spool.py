"""cffi-based Python wrapper for the NovaFabric Go spool library.

The Go shared library (libnovaspool.so) is built via::

    cd collector && go build -buildmode=c-shared -o ../lib/libnovaspool.so ./pkg/cffi/

If the shared library is not present, falls back to a pure-Python atomic-rename
spool implementation that matches the Go spool wire format (16-byte binary header
+ JSONL event body, committed via os.link from a .staged file).

Usage::

    from novafabric.collector_cffi.spool import NovaPySpool

    spool = NovaPySpool("/tmp/my-spool")
    spool.write(b'{"event_type": "run.start", ...}')
    spool.drain()
    spool.close()
"""

from __future__ import annotations

import json
import os
import struct
import threading
import time
from pathlib import Path
from typing import Any, NamedTuple, Union

from novafabric._safe_path import fsync_dir

# ---------------------------------------------------------------------------
# Constants matching collector/internal/spool/segment.go
# ---------------------------------------------------------------------------

_HEADER_SIZE: int = 16
_HEADER_VERSION: int = 1
_MIB = 1024 * 1024
#: ``checkpoint.json`` is a few dozen bytes; anything larger is not one.
_MAX_CHECKPOINT_BYTES = 64 * 1024
#: The longest line the forwarder reads (``spool.maxLineBytes``).
_MAX_LINE_BYTES = 1 << 20
#: Go's "never acknowledged" sentinel (``math.MaxUint64``) and anything near it.
_NEVER_ACKED = 2**63

# ---------------------------------------------------------------------------
# cffi load helpers
# ---------------------------------------------------------------------------


def _find_libnovaspool() -> str | None:
    """Return the path to libnovaspool.so, or None if not found.

    Search order:
    1. ``NOVA_LIBSPOOL_PATH`` environment variable (absolute path to .so).
    2. ``<repo-root>/lib/libnovaspool.so`` (relative to this file's location).
    3. Standard LD_LIBRARY_PATH / dynamic linker paths via ``ctypes.util.find_library``.
    """
    env_path = os.environ.get("NOVA_LIBSPOOL_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    # Resolve relative to src/novafabric/collector_cffi/spool.py → ../../../../lib/
    here = Path(__file__).resolve().parent
    candidate = here.parents[3] / "lib" / "libnovaspool.so"
    if candidate.is_file():
        return str(candidate)

    # Fallback: ask the dynamic linker.
    try:
        import ctypes.util

        name = ctypes.util.find_library("novaspool")
        if name:
            return name
    except Exception:  # pragma: no cover
        pass

    return None


def _load_cffi_lib(lib_path: str) -> tuple[Any, Any]:
    """Load libnovaspool.so via cffi and return (ffi, lib) tuple."""
    import cffi

    ffi: Any = cffi.FFI()
    ffi.cdef(
        """
        int SpoolWrite(const char *spool_dir, const char *event_json, int event_len);
        int SpoolWriteBounded(const char *spool_dir, const char *event_json, int event_len,
                              long long max_bytes);
        int SpoolDrain(const char *spool_dir);
        char *SpoolLastError(void);
        void free(void *ptr);
        """
    )
    lib: Any = ffi.dlopen(lib_path)
    # A library built before the byte bound lacks this symbol: the AttributeError
    # sends the caller to the pure-Python writer rather than write unbounded.
    _ = lib.SpoolWriteBounded
    return ffi, lib


# ---------------------------------------------------------------------------
# Pure-Python fallback implementation
# ---------------------------------------------------------------------------


def _encode_segment_header(pid: int, seq: int, write_complete: bool) -> bytes:
    """Encode the 16-byte segment header (little-endian).

    Wire layout (matches collector/internal/spool/segment.go):
        Bytes  0– 3   Writer PID      (uint32, LE)
        Bytes  4–11   Sequence        (uint64, LE)
        Byte  12      WriteComplete   (0 or 1)
        Byte  13      Version         (always 1)
        Bytes 14–15   Reserved        (0x00 0x00)
    """
    return struct.pack(
        "<IQBBxx",
        pid & 0xFFFFFFFF,
        seq & 0xFFFFFFFFFFFFFFFF,
        1 if write_complete else 0,
        _HEADER_VERSION,
    )


#: Default cap on committed segments (each holds one event, typically < 1 KiB).
DEFAULT_MAX_FILES = 10_000
#: Attempts to find a free sequence when other processes keep committing first.
_MAX_COMMIT_ATTEMPTS = 1000


#: Largest event a writer accepts (``spool.MaxEventBytes``): NATS' default 1 MiB payload
#: limit less 4 KiB for the publish headers. The forwarder cannot send a larger one and
#: stops at it.
MAX_EVENT_BYTES = (1 << 20) - (4 << 10)


class EventTooLargeError(OSError):
    """The event is over :data:`MAX_EVENT_BYTES` and is not written."""


class SpoolFullError(OSError):
    """The spool holds ``max_files`` segments and none is acknowledged yet.

    Raised instead of evicting events no forwarder has drained; the caller counts
    the drop (review capture-runners-16).
    """


class SpoolBytesFullError(SpoolFullError):
    """The event would take the spool over its byte bound and none can be evicted."""


#: Operator-set bound on the bytes of committed segments in one spool directory.
SPOOL_MAX_MB_ENV = "NOVAFABRIC_SPOOL_MAX_MB"
#: Default bound, in MiB. Small enough for a tmpfs ``$TMPDIR`` on a diskless node.
DEFAULT_SPOOL_MAX_MB = 256
#: Smallest accepted bound, in MiB. There is no "unbounded" value.
MIN_SPOOL_MAX_MB = 16
_MIB = 1024 * 1024
#: Each committed segment carries a 16-byte header (collector/internal/spool/segment.go).
_SEGMENT_HEADER_BYTES = 16
#: After a rescan finds no room, further writes are refused without rescanning
#: for this long; also how old the running byte total may get before a rescan
#: picks up what other writers and the forwarder did.
_RESCAN_INTERVAL_S = 1.0

class SpoolSizeConfigError(ValueError):
    """``NOVAFABRIC_SPOOL_MAX_MB`` (or ``max_mb=``) is not an integer >= 16."""


def resolve_spool_max_mb(max_mb: int | str | None = None) -> int:
    """Return the spool byte bound in MiB: *max_mb*, else the env var, else 256.

    An empty environment value counts as unset. Anything else must be a decimal
    integer of at least :data:`MIN_SPOOL_MAX_MB`.

    Raises:
        SpoolSizeConfigError: the value is not an integer, or is below the minimum.
    """
    raw: int | str | None = max_mb
    source = "max_mb"
    if raw is None:
        raw = os.environ.get(SPOOL_MAX_MB_ENV)
        source = SPOOL_MAX_MB_ENV
        if raw is None or not raw.strip():
            return DEFAULT_SPOOL_MAX_MB
    if isinstance(raw, bool):
        raise SpoolSizeConfigError(f"{source} must be an integer number of MiB, not a bool")
    if isinstance(raw, str):
        text = raw.strip()
        if not (text.isascii() and text.isdigit()):
            raise SpoolSizeConfigError(
                f"{source}={raw[:32]!r} is not a whole number of MiB "
                f"(minimum {MIN_SPOOL_MAX_MB}, default {DEFAULT_SPOOL_MAX_MB})"
            )
        value = int(text)
    elif isinstance(raw, int):
        value = raw
    else:
        raise SpoolSizeConfigError(f"{source} must be an integer number of MiB")
    if value < MIN_SPOOL_MAX_MB:
        raise SpoolSizeConfigError(
            f"{source}={value} is below the minimum of {MIN_SPOOL_MAX_MB} MiB; "
            "there is no unbounded setting, set a larger number instead"
        )
    return value


def _segment_bytes(data: bytes) -> int:
    """On-disk size of the segment the spool commits for *data* (header + line)."""
    return _SEGMENT_HEADER_BYTES + len(data) + (0 if data.endswith(b"\n") else 1)


def _scan_segments(spool_dir: Path) -> list[tuple[int, Path, int]]:
    """Committed ``<seq>.jsonl`` segments as ``(seq, path, size)``, oldest first.

    Staged files, ``checkpoint.json`` and anything that is not a
    regular file are ignored. An unreadable directory reads as empty: the write
    that follows fails on its own and is counted there.
    """
    found: list[tuple[int, Path, int]] = []
    try:
        with os.scandir(spool_dir) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(".jsonl"):
                    continue
                stem = name[: -len(".jsonl")]
                if not (stem.isascii() and stem.isdigit()):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue  # removed under us (the forwarder reclaims acked segments)
                found.append((int(stem), Path(entry.path), size))
    except OSError:
        return []
    found.sort()
    return found


def _set_aside_bytes(spool_dir: Path) -> int:
    """Bytes of the segments the forwarder set aside (``*.unreadable``).

    They hold events that were never forwarded and nothing deletes them, so they
    count toward the spool's bound.
    """
    total = 0
    try:
        with os.scandir(spool_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".unreadable"):
                    continue
                try:
                    total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue  # moved by an operator while we looked
    except OSError:
        return 0
    return total


class _Checkpoint(NamedTuple):
    """What the forwarder has acknowledged: all below *seq*, and *seq* up to *offset*."""

    seq: int
    #: Bytes past the segment header; 0 means the whole segment, ``None`` that
    #: the file holds no usable number.
    offset: int | None


def _read_checkpoint(spool_dir: Path) -> _Checkpoint | None:
    """The forwarder's checkpoint, or ``None`` (none, or unreadable).

    An oversized, malformed or sentinel checkpoint acknowledges nothing, so
    nothing is evicted on its word.
    """
    try:
        with open(spool_dir / "checkpoint.json", "rb") as fh:
            raw = fh.read(_MAX_CHECKPOINT_BYTES + 1)
        doc = json.loads(raw) if len(raw) <= _MAX_CHECKPOINT_BYTES else None
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    seq = doc.get("last_ack_seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or not 0 <= seq < _NEVER_ACKED:
        return None
    offset = doc.get("last_ack_offset")
    if offset is None:
        return _Checkpoint(seq, 0)
    usable = isinstance(offset, int) and not isinstance(offset, bool)
    return _Checkpoint(seq, offset if usable else None)


def _partly_acked(path: Path, seq: int, checkpoint: _Checkpoint) -> int | None:
    """Where unsent events start in the checkpoint's own segment, else ``None``.

    The rule of Go's ``partlyAcked`` (collector/internal/spool/checkpoint.go),
    tested on the same cases (its ``testdata/format_cases.json``): the
    acknowledged offset, or the start of the line it lies in. A segment that
    exists but cannot be read counts as partly acknowledged.
    """
    offset = checkpoint.offset
    if seq != checkpoint.seq or offset is None or offset <= 0:
        return None
    try:
        if path.stat().st_size - _HEADER_SIZE <= offset:
            return None
        start = max(0, offset - _MAX_LINE_BYTES - 1)
        with open(path, "rb") as fh:
            fh.seek(_HEADER_SIZE + start)
            newline = fh.read(offset - start).rfind(b"\n")
    except FileNotFoundError:
        return None
    except OSError:
        return offset
    return start + newline + 1 if newline >= 0 else 0


def _evictable(path: Path, seq: int, checkpoint: _Checkpoint | None) -> bool:
    """Whether every event of segment *seq* has been sent, so a full spool may drop it."""
    if checkpoint is None or checkpoint.offset is None or seq > checkpoint.seq:
        return False
    return _partly_acked(path, seq, checkpoint) is None


class _ByteBudget:
    """Keeps one spool directory under the byte bound (same rules as Go's ``spool.Budget``).

    Acknowledged segments are evicted oldest-first, down to 90% of the bound; an
    unforwarded or set-aside segment never is. The total is a running estimate,
    so writers in several processes can overshoot by what they write within
    :data:`_RESCAN_INTERVAL_S`. Not thread-safe: the writer's lock guards it.
    """

    def __init__(self, spool_dir: Path, max_bytes: int) -> None:
        self._dir = spool_dir
        self.max_bytes = max_bytes
        self._total = 0
        self._scanned_at: float | None = None
        self._full_until = 0.0

    def reserve(self, size: int) -> None:
        """Account for a *size*-byte segment, or raise :class:`SpoolBytesFullError`."""
        now = time.monotonic()
        stale = self._scanned_at is None or now - self._scanned_at >= _RESCAN_INTERVAL_S
        if stale or self._total + size > self.max_bytes:
            if now < self._full_until or not self._rescan(size, now):
                raise SpoolBytesFullError(
                    f"spool {self._dir} is full ({self._total} bytes, bound {self.max_bytes}, "
                    f"{SPOOL_MAX_MB_ENV}); the event is not written"
                )
        self._total += size

    def _rescan(self, size: int, now: float) -> bool:
        """Recount, evict if needed, and return whether *size* more bytes fit."""
        segments = _scan_segments(self._dir)
        total = sum(n for _, _, n in segments) + _set_aside_bytes(self._dir)
        if total + size > self.max_bytes:
            checkpoint = _read_checkpoint(self._dir)
            for seq, path, seg_size in segments:
                if total + size <= self.max_bytes - self.max_bytes // 10:
                    break
                if not _evictable(path, seq, checkpoint):
                    break  # oldest-first: from here on there are unforwarded events
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass  # the forwarder reclaimed it first
                except OSError:
                    break
                total -= seg_size
        self._total = total
        self._scanned_at = now
        if total + size > self.max_bytes:
            self._full_until = now + _RESCAN_INTERVAL_S
            return False
        return True


class _PurePythonSpool:
    """Pure-Python spool writer; the same on-disk format and rules as the Go writer.

    Each call to ``write()`` commits one new segment ``<seq:020d>.jsonl``: a
    16-byte header plus the event. It is staged as
    ``<seq>.<pid>.<random>.jsonl.staged`` and committed with ``link(2)``, which fails
    when the name exists — ``rename(2)`` silently replaced another process's segment.
    The sequence starts above every committed segment and the forwarder's
    ``checkpoint.json``, so a new writer never reuses an acknowledged number the
    reader would skip. Only segments the checkpoint acknowledges are ever evicted; a
    spool full of unforwarded events raises :class:`SpoolFullError` (review
    capture-runners-16, mirroring go-collector-ts-packages-03).

    Thread-safe: a ``threading.Lock`` serialises writes in this process; ``link``
    arbitrates between processes (it is a POSIX commit primitive, not a lock, and
    works on NFS and Lustre).
    """

    def __init__(
        self,
        spool_dir: Path,
        max_files: int = DEFAULT_MAX_FILES,
        max_mb: int | None = None,
    ) -> None:
        max_bytes = resolve_spool_max_mb(max_mb) * _MIB
        self._budget = _ByteBudget(spool_dir, max_bytes)
        self._dir = spool_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq: int = 0  # this process's floor: one above its last commit
        self._max_files = max_files
        self._pid = os.getpid()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write(self, event_json: Union[bytes, str]) -> None:
        """Write a single JSON event to a new spool segment.

        ``event_json`` must be a valid JSON object (no embedded newlines).
        Bytes or str are both accepted; str is encoded as UTF-8.

        Raises:
            SpoolFullError: ``max_files`` segments are present and none is
                acknowledged, so none may be evicted.
        """
        if isinstance(event_json, str):
            data = event_json.encode("utf-8")
        else:
            data = event_json

        with self._lock:
            committed = self._committed()
            checkpoint = _read_checkpoint(self._dir)
            self._make_room(committed, checkpoint)
            self._budget.reserve(_segment_bytes(data))
            floor = max([self._seq, *(n + 1 for n, _ in committed)])
            if checkpoint is not None:
                floor = max(floor, checkpoint.seq + 1)
            self._seq = self._write_segment(floor, data) + 1

    def drain(self) -> None:
        """Flush all pending events.

        The pure-Python spool is always durable after each ``write()`` (fsynced
        commit).  This method is a no-op for API compatibility with the cffi
        path.
        """

    def close(self) -> None:
        """Release resources.  No-op for the pure-Python spool."""

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _committed(self) -> list[tuple[int, Path]]:
        """Committed segments as ``(seq, path)``, oldest first."""
        found: list[tuple[int, Path]] = []
        for path in self._dir.glob("*.jsonl"):
            try:
                found.append((int(path.stem), path))
            except ValueError:
                continue
        return sorted(found)

    def _make_room(
        self, committed: list[tuple[int, Path]], checkpoint: _Checkpoint | None
    ) -> None:
        """Evict acknowledged segments until one more fits; refuse if none can go."""
        if self._max_files <= 0:
            return
        excess = len(committed) - self._max_files + 1
        for seq, path in committed:
            if excess <= 0:
                return
            if not _evictable(path, seq, checkpoint):
                break  # oldest-first: from here on there are unforwarded events
            try:
                path.unlink()
            except FileNotFoundError:
                pass  # another writer evicted it
            excess -= 1
        if excess > 0:
            raise SpoolFullError(
                f"spool {self._dir} holds {len(committed)} unforwarded segment(s) "
                f"(max_files={self._max_files}); the event is not written"
            )

    def _write_segment(self, seq: int, data: bytes) -> int:
        """Commit *data* at the first free sequence from *seq*; return that sequence."""
        # Random, as in Go's spool.StagedName: a killed writer's file can carry this PID and
        # this sequence (a restarted container reuses both). It holds an event; leave it.
        name = f"{seq:020d}.{self._pid}.{os.urandom(8).hex()}.jsonl.staged"
        tmp_path = self._dir / name
        body = data if data.endswith(b"\n") else data + b"\n"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(_encode_segment_header(self._pid, seq, write_complete=False))
                f.write(body)
                f.seek(12)  # WriteComplete = 1 only once the body is on disk
                f.write(b"\x01")
                f.flush()
                os.fsync(f.fileno())
            for _ in range(_MAX_COMMIT_ATTEMPTS):
                dst = self._dir / f"{seq:020d}.jsonl"
                try:
                    os.link(tmp_path, dst)
                except FileExistsError:
                    seq += 1  # another process committed this sequence first
                else:
                    # Another writer may have committed this sequence and the
                    # forwarder drained it since it was chosen; at or below the
                    # checkpoint it is never read. A forwarder that read this very
                    # segment also lands here: it is then sent twice (at-least-once).
                    checkpoint = _read_checkpoint(self._dir)
                    if checkpoint is None or checkpoint.seq < seq:
                        fsync_dir(self._dir)
                        return seq
                    dst.unlink(missing_ok=True)
                    seq = checkpoint.seq + 1
                # The header records the sequence, so rewrite it before the next try.
                with open(tmp_path, "r+b") as f:
                    f.seek(4)
                    f.write(struct.pack("<Q", seq))
                    f.flush()
                    os.fsync(f.fileno())
            raise OSError(f"spool {self._dir}: no free sequence after {_MAX_COMMIT_ATTEMPTS} tries")
        finally:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------------------
# cffi-backed spool implementation
# ---------------------------------------------------------------------------


class _CFFISpool:
    """cffi-backed spool writer using libnovaspool.so."""

    def __init__(self, spool_dir: Path, ffi: Any, lib: Any, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._dir = str(spool_dir)
        spool_dir.mkdir(parents=True, exist_ok=True)
        self._ffi = ffi
        self._lib = lib

    def write(self, event_json: Union[bytes, str]) -> None:
        """Write a single JSON event via the Go SpoolWrite C export."""
        if isinstance(event_json, str):
            data = event_json.encode("utf-8")
        else:
            data = event_json

        rc = self._lib.SpoolWriteBounded(
            self._ffi.new("char[]", self._dir.encode()),
            self._ffi.new("char[]", data),
            len(data),
            self._max_bytes,
        )
        if rc != 0:
            err_ptr = self._lib.SpoolLastError()
            try:
                err_msg = self._ffi.string(err_ptr).decode("utf-8", errors="replace")
            finally:
                self._lib.free(err_ptr)
            if rc == -2:
                raise SpoolBytesFullError(f"SpoolWrite refused: {err_msg}")
            raise OSError(f"SpoolWrite failed: {err_msg}")

    def drain(self) -> None:
        """Call SpoolDrain to signal a flush."""
        rc = self._lib.SpoolDrain(self._ffi.new("char[]", self._dir.encode()))
        if rc != 0:
            err_ptr = self._lib.SpoolLastError()
            try:
                err_msg = self._ffi.string(err_ptr).decode("utf-8", errors="replace")
            finally:
                self._lib.free(err_ptr)
            raise OSError(f"SpoolDrain failed: {err_msg}")

    def close(self) -> None:
        """Release resources (no-op for the cffi backend)."""


# ---------------------------------------------------------------------------
# Public facade
# ---------------------------------------------------------------------------


class NovaPySpool:
    """Python spool writer for NovaFabric events.

    Tries to load ``libnovaspool.so`` at construction time.  Falls back to a
    pure-Python implementation that produces the same on-disk format if the
    shared library is not available.

    Args:
        spool_dir: Directory where spool segment files are written.  Created
            automatically if it does not exist.
        max_files: Maximum number of committed ``.jsonl`` segments. At the cap,
            only segments the forwarder's ``checkpoint.json`` acknowledges are
            evicted; with none, :meth:`write` raises :class:`SpoolFullError`.
            Applies to the pure-Python backend only. Defaults to
            :data:`DEFAULT_MAX_FILES`.
        max_mb: Byte bound on the committed and set-aside segments, in MiB, with
            either backend. Defaults to ``NOVAFABRIC_SPOOL_MAX_MB``, else 256;
            minimum 16. When only unforwarded segments are left, :meth:`write`
            raises :class:`SpoolBytesFullError` and counts it in :attr:`refused`.

    Raises:
        SpoolSizeConfigError: the bound is not an integer >= 16.

    Example::

        spool = NovaPySpool("/var/spool/novafabric")
        spool.write(b'{"event_type": "run.start", ...}')
        spool.drain()
        spool.close()
    """

    def __init__(
        self,
        spool_dir: Union[str, Path],
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_mb: int | None = None,
    ) -> None:
        max_mb_value = resolve_spool_max_mb(max_mb)  # before the directory is touched
        #: Writes refused because the spool was full (either bound).
        self.refused = 0
        self._spool_dir = Path(spool_dir)
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(self._spool_dir)
        self._backend: _PurePythonSpool | _CFFISpool

        lib_path = _find_libnovaspool()
        if lib_path is not None:
            try:
                ffi, lib = _load_cffi_lib(lib_path)
                self._backend = _CFFISpool(self._spool_dir, ffi, lib, max_mb_value * _MIB)
                self._using_cffi = True
                return
            except Exception:  # pragma: no cover
                # cffi load failed — fall through to pure-Python backend.
                pass

        self._backend = _PurePythonSpool(
            self._spool_dir, max_files=max_files, max_mb=max_mb_value
        )
        self._using_cffi = False

    @property
    def using_cffi(self) -> bool:
        """True when the cffi-backed Go library is active."""
        return self._using_cffi

    def write(self, event_json: Union[bytes, str]) -> None:
        """Write a single JSON event to the spool.

        ``event_json`` must be a JSON object without embedded newlines.
        Bytes or str are accepted.

        Raises:
            OSError: If the cffi backend returns an error.
            SpoolFullError: pure-Python backend, ``max_files`` unforwarded
                segments are present (an :class:`OSError`).
            SpoolBytesFullError: the byte bound is reached and no segment can be
                evicted (a :class:`SpoolFullError`).
            EventTooLargeError: the event is over :data:`MAX_EVENT_BYTES`
                (an :class:`OSError`).
            ValueError: If ``event_json`` is empty, or has a newline anywhere but
                at its end.
        """
        if not event_json:
            raise ValueError("event_json must be non-empty")
        data = event_json.encode("utf-8") if isinstance(event_json, str) else event_json
        line = data.removesuffix(b"\n")
        if b"\n" in line:
            raise ValueError("event_json has an embedded newline; a spool line is one event")
        if len(line) > MAX_EVENT_BYTES:
            raise EventTooLargeError(
                f"event is over {MAX_EVENT_BYTES} bytes; the forwarder could not send it"
            )
        try:
            self._backend.write(event_json)
        except SpoolFullError:
            self.refused += 1
            raise

    def drain(self) -> None:
        """Signal the spool to flush all pending events.

        For the pure-Python backend this is a no-op (every write is already
        durable via atomic rename).  For the cffi backend this calls
        ``SpoolDrain``.
        """
        self._backend.drain()

    def close(self) -> None:
        """Release resources held by the spool.

        After ``close()`` the spool must not be used.
        """
        self._backend.close()

    def __enter__(self) -> "NovaPySpool":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Minimal event envelope builder (used by integration tests)
# ---------------------------------------------------------------------------


def build_minimal_envelope(
    event_type: str = "run.start",
    *,
    run_id: str | None = None,
    agent_id: str = "test-agent",
) -> bytes:
    """Return a minimal EventEnvelope v1 JSON blob suitable for spool.write().

    The returned bytes pass ``jsonschema`` validation against
    ``schemas/event-envelope-v1/envelope-v1.json``.

    This helper is intended for tests only and is not part of the public API.
    """
    import uuid

    def _ulid() -> str:
        """Return a syntactically valid 26-char Crockford Base32 ULID stub."""
        import time as _t

        ts_ms = int(_t.time() * 1000)
        # Encode 10-byte (80-bit) value as 26 Crockford Base32 chars.
        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        rand_hi = int.from_bytes(os.urandom(8), "big") & 0xFFFFFFFFFFFF
        value = (ts_ms << 48) | rand_hi
        chars: list[str] = []
        for _ in range(26):
            chars.append(alphabet[value & 0x1F])
            value >>= 5
        return "".join(reversed(chars))

    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000+00:00", time.gmtime())
    rid = run_id or _ulid()
    trace_id = uuid.uuid4().hex + uuid.uuid4().hex[:0]
    trace_id = trace_id[:32]
    span_id = uuid.uuid4().hex[:16]

    envelope: dict[str, object] = {
        "envelope_version": "1",
        "schema_version": "event-envelope/1",
        "event_id": _ulid(),
        "global_run_id": rid,
        "run_id": rid,
        "parent_run_id": None,
        "event_type": event_type,
        "trace_id": trace_id,
        "span_id": span_id,
        "agent_id": agent_id,
        "cluster_id": None,
        "tenant_id": None,
        "started_at": ts,
        "payload": None,
        "payload_hash": None,
    }
    return json.dumps(envelope, separators=(",", ":")).encode("utf-8")
