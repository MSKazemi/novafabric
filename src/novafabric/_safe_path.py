"""Turn an untrusted id into a path under a base directory, and write files without following links.

Many NovaFabric ids end up as a file or directory name: a ``run_id`` from an
HTTP request body, a ``capsule_id`` from an import manifest, a ``run_id`` from a
broker event or from a capsule's own ``capsule.yaml``. All of those are
**untrusted input**. Joined with ``base / value``, an absolute value replaces
``base`` outright and a ``..`` value climbs out of it, so the caller writes (or
reads, or bundles) wherever the sender chose.

This module is the one place that turns such an id into a path:

* :func:`require_path_segment` accepts a value only if it is **one** safe path
  segment: a non-empty string with no ``/``, ``\\``, ``..``, NUL or other
  control character, not ``.``, not absolute, at most :data:`MAX_SEGMENT_BYTES`
  bytes. It raises :class:`UnsafePathSegmentError` otherwise.
* :func:`safe_child` joins such a segment onto *base* and checks the result:
  the child may not be a symbolic link (it is checked with ``lstat``, never
  followed), and its real path must sit directly inside the real path of
  *base*. It raises :class:`PathEscapeError` otherwise. *base* itself is the
  caller's own directory and may be reached through a link.
* :func:`resolve_inside` resolves a path once (every link and ``..`` followed)
  and returns that real path only if it lies strictly inside the real path of
  *base*. A route resolves an untrusted path with it before handing it on, so
  everything downstream receives a path already confined to its root.

The writers never write *through* a link or a hard link planted at the target
name, because they write a fresh ``O_CREAT | O_EXCL | O_NOFOLLOW`` temporary
file beside it, ``fsync`` it and rename it into place:

* :func:`atomic_write_bytes` replaces the target (mode ``0o644`` by default;
  ``mode=None`` keeps the process umask's ``0o666 & ~umask``, for files that
  must never become wider than a plain ``open()`` would make them);
* :func:`write_private_file` does the same with mode ``0o600``, for signing
  keys and other secrets. With ``exclusive=True`` it refuses an existing target
  (:class:`FileExistsError`) instead of replacing it, so two concurrent creators
  cannot overwrite each other's key;
* :func:`replacing_file` is for content a library streams: it yields the open
  temporary file, whose name is random, and keeps the mode of the file it replaces;
* :func:`ensure_private_file` creates (or narrows) a ``0o600`` file that another
  library then opens itself — a SQLite database of key material, an append-only
  log — so it is never created at the umask mode.

The exporters do not replace their output, so that the file a user keeps stays
the same file (owner, group, ACL, mode, hard links). :func:`publish_bytes`, and
:func:`publishing_file` for content a library streams, build the whole output
first and only then write it into the target. Unlike the writers above, that is
not atomic: a failure while writing (a full disk) can leave a partial file.
:func:`publish_text` is the same for a command that used ``Path.write_text``.
:func:`open_unshared` only opens, for a writer that streams straight into its output.

* A path the user typed (``chosen=True``) is opened as ``open(path, "w")`` opens
  it: a link is followed, a read-only file is refused.
* A default or derived name (``chosen=False``) is written in place only when it
  is a regular file with no other name; anything else there is removed and a new
  file created, so nothing is written through a link or a hard link.

The mode is set on the open file descriptor before any byte is written, so a
secret is never readable by others, not even for an instant.

Durability: the temporary file is fsynced before the rename and the directory
after it (:func:`fsync_dir`), so after a crash the target holds either the old
bytes or the new ones — never an empty or missing file. A writer that streams
into its own temporary file uses :func:`fsync_file` and :func:`fsync_dir` around
its rename; ``tests/test_rename_sites_are_durable.py`` checks every rename site.

**Limit:** :func:`safe_child` checks the child when it is called. Someone who
can already create links *inside* *base* can swap one in between the check and
the use. No NovaFabric endpoint lets a request create a link, so this needs
local access to the machine; the writers above are immune to it.

No import-time IO, no module state.
"""

from __future__ import annotations

import errno
import io
import locale
import os
import shutil
import stat
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePath
from typing import IO, BinaryIO, Final

__all__ = [
    "MAX_SEGMENT_BYTES",
    "PathEscapeError",
    "UnsafePathSegmentError",
    "atomic_write_bytes",
    "capsule_ref_path",
    "ensure_private_file",
    "fsync_dir",
    "fsync_file",
    "fsync_tree",
    "is_safe_path_segment",
    "is_windows_path_syntax",
    "open_unshared",
    "publish_bytes",
    "publish_text",
    "publishing_file",
    "replacing_file",
    "require_path_segment",
    "resolve_inside",
    "safe_child",
    "write_private_file",
]

#: The longest name a POSIX filesystem accepts for one path component (NAME_MAX).
MAX_SEGMENT_BYTES: Final[int] = 255

_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
#: Opening a FIFO for reading blocks until a writer appears; with this flag the
#: open returns at once, so the "not a regular file" check can refuse it.
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
#: Without it Windows opens a descriptor in text mode and rewrites line ends.
_BINARY: Final[int] = getattr(os, "O_BINARY", 0)


class UnsafePathSegmentError(ValueError):
    """An id that must be one path segment is not (absolute, ``..``, a separator, NUL ...)."""

    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(
            f"invalid {field}: {reason}; it must be a single name without '/', '\\' or '..'"
        )


class PathEscapeError(ValueError):
    """A joined path is a symbolic link or does not resolve directly inside its base."""


def _segment_problem(value: object) -> str | None:
    """Why *value* is not one safe path segment, or ``None`` if it is."""
    if not isinstance(value, str):
        return "it is not a string"
    if not value:
        return "it is empty"
    # Before the scans below: they look at each character, and a value can come from a
    # request. A character takes at least one byte.
    if len(value) > MAX_SEGMENT_BYTES:
        return f"it is longer than {MAX_SEGMENT_BYTES} bytes"
    if "\x00" in value:
        return "it contains a NUL byte"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "it contains a control character"
    # Lone surrogates cannot be encoded as a file name, and format/control
    # characters (bidi overrides such as U+202E, zero-width joiners) can make a
    # name display as something it is not. Refuse both as unsafe.
    if any(unicodedata.category(ch) in ("Cs", "Cc", "Cf") for ch in value):
        return "it contains a surrogate, control or invisible formatting character"
    if "/" in value or "\\" in value:
        return "it contains a path separator"
    if value == "." or ".." in value:
        return "it contains '..' or is '.'"
    if os.path.isabs(value):
        return "it is an absolute path"
    if len(value.encode("utf-8")) > MAX_SEGMENT_BYTES:
        return f"it is longer than {MAX_SEGMENT_BYTES} bytes"
    return None


def is_safe_path_segment(value: object) -> bool:
    """True when *value* passes :func:`require_path_segment`."""
    return _segment_problem(value) is None


def _windows_host() -> bool:
    return os.name == "nt"


def is_windows_path_syntax(part: str) -> bool:
    """True when this host would read the file name *part* as more than a name.

    On Windows ``\\`` separates folders and ``:`` marks a drive or a stream. On
    Linux and macOS both are ordinary characters: a capsule can hold such a file,
    so an archive of it must unpack again.
    """
    return _windows_host() and ("\\" in part or ":" in part)


def named_directory(path: Path) -> Path:
    """*path* spelled so that ``.name`` and ``.parent`` are the directory's own.

    ``.`` has no name and is its own parent, and the parent of ``a/..`` is ``a``: a
    file named after such a path, or put beside it, lands inside the directory.
    """
    return path.resolve() if path.name in ("", "..") else path


def capsule_ref_path(ref: str, store: Path) -> Path:
    """Where *ref*, a capsule path or a run id as the user typed it, points. Nothing is opened.

    Only a plain name is looked up in *store*, and only when no directory of that name is
    here. Anything with a separator is a path: ``store / "./<id>"`` is the store's capsule
    ``<id>``, so joining what was typed read, signed or exported another copy than the
    directory that was named. Pass the raw string: a ``Path`` has lost the ``./``.
    """
    here = Path(ref)
    if here.is_dir() or not is_safe_path_segment(ref):
        return here
    return store / ref


#: A capsule store's own state directory, and where a delete that cannot use the
#: sibling ``.deleting`` keeps capsules: ``<store>/.novafabric/deleting``.
STORE_STATE_DIRNAME = ".novafabric"
STORE_TOMBSTONE_PARTS = (STORE_STATE_DIRNAME, "deleting")


def _folded(name: str) -> str:
    """*name* as a case- or trailing-dot-insensitive file system would match it."""
    return name.rstrip(" .").casefold()


def is_reserved_store_name(name: str) -> bool:
    """True for a name no capsule may be stored under: the store's own state
    directory (and, stored as a capsule, ``nova``'s project configuration) or the
    tombstone directory's name."""
    return _folded(name) in (STORE_STATE_DIRNAME, ".deleting")


def in_store_tombstones(rel: PurePath | str) -> bool:
    """True when *rel*, a path relative to a store's root, is in its tombstone area.

    What is there is being erased: no backup, scan or export may read it. Only the
    store's own area counts: the same names deeper down are a capsule's data.
    """
    return tuple(_folded(p) for p in PurePath(rel).parts[:2]) == STORE_TOMBSTONE_PARTS


def require_path_segment(value: object, field: str = "name") -> str:
    """Return *value* if it is one safe path segment, else raise :class:`UnsafePathSegmentError`.

    *field* names the value in the error (``run_id``, ``capsule_id``, ...).
    """
    problem = _segment_problem(value)
    if problem is not None:
        raise UnsafePathSegmentError(field, problem)
    assert isinstance(value, str)  # narrowed by _segment_problem
    return value


def safe_child(base: Path, name: object, *, field: str = "name", suffix: str = "") -> Path:
    """``base / (name + suffix)``, only if *name* is one safe segment and the child stays in *base*.

    *suffix* (for example ``".zip"``) is a fixed string from the caller; the
    combined name must still be one safe segment. The child need not exist.

    Raises:
        UnsafePathSegmentError: *name* (or *name* + *suffix*) is not one safe segment.
        PathEscapeError: the child is a symbolic link, or its real path is not
            directly inside the real path of *base*.
    """
    segment = require_path_segment(name, field)
    leaf = require_path_segment(f"{segment}{suffix}", field) if suffix else segment
    child = Path(base) / leaf
    if os.path.islink(child):
        raise PathEscapeError(f"{field} {segment!r} names a symbolic link; it is not followed")
    real_base = os.path.realpath(base)
    real_child = os.path.realpath(child)
    if os.path.dirname(real_child) != real_base:
        raise PathEscapeError(f"{field} {segment!r} does not resolve inside {base}")
    return child


def resolve_inside(base: Path, path: Path, *, field: str = "path") -> Path:
    """The real path of *path*, only if it lies strictly inside the real path of *base*.

    Every link and ``..`` in *path* is followed before the check, so a path that
    leaves *base* through either is refused, as is *base* itself. *path* need not
    exist. The returned path is the resolved one, so a caller that uses it reads
    exactly what was checked.

    Raises:
        PathEscapeError: the real path of *path* is not inside the real path of *base*.
    """
    real_base = os.path.realpath(base)
    prefix = real_base if real_base.endswith(os.sep) else real_base + os.sep
    real = os.path.realpath(path)
    if not real.startswith(prefix):
        raise PathEscapeError(f"{field} does not resolve inside {base}")
    return Path(real)


def fsync_dir(directory: Path) -> None:
    """fsync *directory*, so a rename or create inside it survives a crash.

    Best effort: a platform or filesystem that cannot open or fsync a directory
    is skipped (the rename itself already happened).
    """
    try:
        fd = os.open(directory, os.O_RDONLY | _CLOEXEC)
    except OSError:  # pragma: no cover - a platform without directory fds
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover - fsync of a directory is not supported everywhere
        pass
    finally:
        os.close(fd)



def fsync_file(path: Path) -> None:
    """fsync the bytes of an already written, closed file at *path* (not following a link).

    For a writer that streams into its own temporary file (a ZIP, an export) and
    cannot hand its bytes to :func:`atomic_write_bytes`: call it on the
    temporary file before renaming it into place, then :func:`fsync_dir`.
    """
    fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_tree(root: Path) -> None:
    """fsync every regular file and directory under *root*, deepest first; no link is followed.

    Before a whole directory (an uploaded or imported capsule, an imported
    session) is published with one rename, so that after a crash the published
    tree never holds empty or missing files. Call :func:`fsync_dir` on the
    destination's parent after the rename.
    """
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
        for name in filenames:
            path = Path(dirpath) / name
            if stat.S_ISREG(os.lstat(path).st_mode):
                fsync_file(path)
        fsync_dir(Path(dirpath))


def _write_temp(path: Path, data: bytes, mode: int | None) -> Path:
    """Write *data* to a new ``O_EXCL | O_NOFOLLOW`` temp file beside *path*; return its path.

    *mode* ``None``: ``0o666`` filtered by the umask, like a plain ``open()``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC
    for attempt in range(100):
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{attempt}.tmp")
        try:
            fd = os.open(tmp, flags, 0o666 if mode is None else mode)
        except FileExistsError:
            continue
        try:
            if mode is not None:
                os.fchmod(fd, mode)  # the open() mode is filtered by the umask
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            tmp.unlink(missing_ok=True)
            raise
        os.close(fd)
        return tmp
    raise FileExistsError(f"could not create a temporary file beside {path}")


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = 0o644) -> Path:
    """Write *data* to *path* atomically and durably, replacing it, without following a link.

    A link, FIFO or hard link already at *path* is replaced by the rename, never
    written through. *mode* ``None`` gives ``0o666 & ~umask``. Returns *path*.
    """
    path = Path(path)
    tmp = _write_temp(path, data, mode)
    try:
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_dir(path.parent)
    return path


@contextmanager
def replacing_file(path: Path) -> Iterator[BinaryIO]:
    """A new file to write, which replaces *path* when the block ends without an error.

    For content too large to hold in memory, or written by a library. The temporary file
    is beside *path*, with a random name, created ``O_EXCL | O_NOFOLLOW`` and mode ``0600``;
    a link already at *path* is replaced, never followed. The result has the mode of the
    file it replaces, else ``0600``. On an error *path* is unchanged.
    """
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=".nova-", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w+b") as out:
            yield out
            out.flush()
            with suppress(FileNotFoundError):
                old = path.lstat()
                if stat.S_ISREG(old.st_mode):
                    os.chmod(tmp, stat.S_IMODE(old.st_mode))
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_dir(path.parent)


def open_unshared(path: Path, new_mode: int = 0o666) -> int:
    """A descriptor to write the default or derived name *path*, never through a link.

    The regular file there, emptied, when this is its only name. Else the name is
    removed and a new file created, no wider than the umask, *new_mode* or what
    was there. A read-only file and a directory raise, as ``open()`` does.
    """
    mode = new_mode
    if not _NOFOLLOW and os.path.islink(path):  # Windows: no flag refuses one
        path.unlink()
    try:
        # O_NONBLOCK: a pipe nobody reads must not hang the export.
        # O_CREAT: without it Linux does not apply fs.protected_regular, which refuses
        # another user's file in a shared sticky folder. No O_TRUNC: the checks come first.
        flags = os.O_WRONLY | os.O_CREAT | _NOFOLLOW | _NONBLOCK | _CLOEXEC | _BINARY
        fd = os.open(os.fspath(path), flags, mode)
    except OSError as exc:
        if exc.errno not in (errno.ELOOP, errno.EMLINK, errno.ENXIO):
            raise
        path.unlink()
    else:
        try:
            old = os.fstat(fd)
            if stat.S_ISREG(old.st_mode) and old.st_nlink == 1:
                os.ftruncate(fd, 0)
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
        mode &= stat.S_IMODE(old.st_mode)
        path.unlink()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC | _BINARY
    return os.open(os.fspath(path), flags, mode)


def _scratch_file(path: Path) -> IO[bytes]:
    """A ``0600`` temporary file with no lasting name, to build the output for *path* in.

    Beside *path*, where there is room for the output itself; in the system's
    temporary folder when that folder takes no new file or *path* is a device.
    """
    if not path.exists() or path.is_file():
        with suppress(OSError):
            return tempfile.TemporaryFile(dir=path.parent)
    return tempfile.TemporaryFile()


def _publish(
    path: Path, source: IO[bytes], *, chosen: bool, follow_links: bool, new_mode: int
) -> None:
    """Write the complete output *source* into *path*: the only step that touches it."""
    if chosen:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _CLOEXEC | _BINARY
        # A str, so that an error names the file as open() does.
        fd = os.open(os.fspath(path), flags if follow_links else flags | _NOFOLLOW, new_mode)
    else:
        fd = open_unshared(path, new_mode)
    with open(fd, "wb") as target:
        shutil.copyfileobj(source, target)


@contextmanager
def publishing_file(path: Path, *, chosen: bool, parents: bool = True) -> Iterator[IO[bytes]]:
    """A file to build an export in; written into *path* when the block ends without an error.

    Until then *path* is not touched. *chosen* says the user typed *path* (see the
    module docstring). A new file has the mode ``open()`` would give it. With
    ``parents=False`` a missing folder is an error, as it is for ``open()``.
    """
    path = Path(path)
    if parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    with _scratch_file(path) as out:
        yield out
        out.seek(0)
        _publish(path, out, chosen=chosen, follow_links=True, new_mode=0o666)


def publish_bytes(
    path: Path,
    data: bytes,
    *,
    chosen: bool,
    follow_links: bool = True,
    new_mode: int = 0o666,
    parents: bool = True,
) -> Path:
    """:func:`publishing_file` for output already in memory. Returns *path*.

    ``follow_links=False`` refuses a link at a typed *path* too. *new_mode*,
    filtered by the umask, is the mode of a file that did not exist. With
    ``parents=False`` a missing folder is an error, as it is for ``open()``.
    """
    path = Path(path)
    if parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    _publish(path, io.BytesIO(data), chosen=chosen, follow_links=follow_links, new_mode=new_mode)
    return path


def publish_text(
    path: Path,
    text: str,
    *,
    chosen: bool,
    encoding: str | None = "utf-8",
    parents: bool = False,
) -> Path:
    """:func:`publish_bytes` for what ``path.write_text(text, encoding=...)`` writes.

    The same bytes: a newline becomes the platform's line end, and ``encoding=None``
    is the locale's. No folder is made unless *parents* says so. Returns *path*.
    """
    if os.linesep != "\n":
        text = text.replace("\n", os.linesep)
    data = text.encode(encoding or locale.getpreferredencoding(False))
    return publish_bytes(path, data, chosen=chosen, parents=parents)


def write_private_file(path: Path, data: bytes, *, exclusive: bool = False) -> Path:
    """Write a secret to *path* with mode ``0o600``, atomically and without following a link.

    With *exclusive*, an existing *path* (file or link) raises
    :class:`FileExistsError` and is left untouched; otherwise it is replaced.
    Returns *path*.
    """
    path = Path(path)
    if not exclusive:
        return atomic_write_bytes(path, data, mode=0o600)
    tmp = _write_temp(path, data, 0o600)
    try:
        os.link(tmp, path, follow_symlinks=False)  # EEXIST if anything is at *path*
    finally:
        tmp.unlink(missing_ok=True)
    fsync_dir(path.parent)
    return path


def ensure_private_file(path: Path) -> Path:
    """Make *path* a regular file with mode ``0o600``, creating it empty if absent; return it.

    For a secret that something else writes (SQLite opens ``dek.db`` itself; an
    audit log is appended to): call this first, so the file exists at ``0o600``
    before its first byte, instead of being created at the umask mode and
    narrowed afterwards. An existing file keeps its bytes and is narrowed to
    ``0o600``. SQLite creates ``-wal``/``-shm`` sidecars with the database's
    mode, so they follow.

    Raises:
        PathEscapeError: *path* is a symbolic link or not a regular file; a
            secret is never written through one. A FIFO planted at *path* is
            refused at once rather than blocking the open until a writer appears.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY | os.O_CREAT | _NOFOLLOW | _NONBLOCK | _CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        if os.path.islink(path):
            raise PathEscapeError(
                f"{path} is a symbolic link; a secret is never written through one"
            ) from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PathEscapeError(f"{path} is not a regular file")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    return path


def leads_through_broken_link(path: Path) -> bool:
    """Whether *path* or a directory above it is a link that does not resolve.

    What is behind such a link (storage not mounted) is unknown, not absent.
    """
    return any(os.path.islink(p) and not os.path.exists(p) for p in (path, *path.parents))


def file_is_there(path: Path) -> bool:
    """Whether a regular file is at *path*, for a reader that must not miss one.

    Not ``Path.exists`` or ``is_file``: for a directory that cannot be searched they raise
    on Python 3.12 and answer ``False`` on 3.14, and behind a link that does not resolve
    (storage not mounted) they answer ``False``. Read as "nothing there", that lets a
    restore bring a destroyed key back.

    Raises:
        OSError: it cannot be told, or what is there is not a regular file. It names *path*.
    """
    try:
        mode = os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        if leads_through_broken_link(path):
            raise
        return False
    if not stat.S_ISREG(mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return True
