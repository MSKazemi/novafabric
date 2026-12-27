"""Read a file a user or a directory named, only if it is a regular file of sane size.

``Path.read_text`` waits for ever on a FIFO, and reads a link to ``/dev/zero`` until
memory runs out. The reader here follows links, opens without blocking, asks the open
descriptor what it got, and counts the bytes it reads (``stat`` reports 0 for ``/proc``
files, and a file can grow after it was checked).

The errors are ``OSError`` subclasses, so a caller that already reports an unreadable
file reports these the same way.

No import-time IO, no module state.
"""

from __future__ import annotations

import errno
import io
import os
import stat
from typing import Final

#: The most a config, token, key or certificate file may hold (4 MiB).
MAX_CONFIG_BYTES: Final[int] = 4 * 1024 * 1024
#: The most a dataset file may hold (256 MiB); it is held in memory whole.
MAX_DATASET_BYTES: Final[int] = 256 * 1024 * 1024

_CHUNK: Final[int] = 1024 * 1024
_NOT_A_FILE_ERRNOS: Final[frozenset[int]] = frozenset(
    {errno.ENXIO, errno.ENODEV, errno.EOPNOTSUPP}
)


class NotRegularFileError(OSError):
    """The path leads to a FIFO, device or socket."""


class FileTooLargeError(OSError):
    """The file holds more bytes than its reader accepts."""


def read_regular_bytes(path: str | os.PathLike[str], max_bytes: int | None = None) -> bytes:
    """The bytes of the regular file at *path*, links followed.

    *max_bytes* defaults to :data:`MAX_CONFIG_BYTES`.

    Raises:
        IsADirectoryError: *path* is a directory.
        NotRegularFileError: it is a FIFO, device or socket; nothing is read from it.
        FileTooLargeError: it holds more than *max_bytes*.
        OSError: it cannot be opened or read.
    """
    limit = MAX_CONFIG_BYTES if max_bytes is None else max_bytes
    name = os.fspath(path)
    flags = os.O_RDONLY
    for optional in ("O_NONBLOCK", "O_CLOEXEC", "O_NOCTTY", "O_BINARY"):
        flags |= getattr(os, optional, 0)
    try:
        fd = os.open(name, flags)
    except OSError as exc:
        if exc.errno in _NOT_A_FILE_ERRNOS:  # a socket (EOPNOTSUPP on BSD), a device
            raise NotRegularFileError(errno.EINVAL, "not a regular file", name) from exc
        raise
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISDIR(mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), name)
        if not stat.S_ISREG(mode):
            raise NotRegularFileError(errno.EINVAL, "not a regular file", name)
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, min(_CHUNK, limit + 1 - total)):
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise FileTooLargeError(errno.EFBIG, f"over the {limit} byte limit", name)
    finally:
        os.close(fd)
    return b"".join(chunks)


def read_regular_text(path: str | os.PathLike[str], encoding: str | None = None) -> str:
    """:func:`read_regular_bytes`, decoded as ``Path.read_text`` would (universal newlines)."""
    with io.TextIOWrapper(io.BytesIO(read_regular_bytes(path)), encoding=encoding) as text:
        return text.read()
