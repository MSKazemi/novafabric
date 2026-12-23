"""The private copy of the working directory that ``--hermetic`` runs in (ADR-0322 D4).

A copy, not overlayfs: ``bwrap`` 0.9 has no overlay option, an unprivileged overlay
needs a user namespace (restricted on stock Ubuntu), and Landlock cannot mount. A copy
serves both backends. Every file is a new inode, so nothing written in the copy -- not
even through a hard link -- reaches the source. Links are copied as links and never
followed.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Most entries and bytes copied; a larger directory is refused, never partly copied.
MAX_ENTRIES = 100_000
MAX_BYTES = 2 * 1024**3

_CHUNK = 1024 * 1024


class WorkspaceError(Exception):
    """The working directory cannot be copied; raised before anything runs."""


_Signature = tuple[int, int, int, int]


def _signature(st: os.stat_result) -> _Signature:
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _walk(root: str) -> Iterator[tuple[str, os.stat_result | None]]:
    """``(relative path, lstat)`` of everything under *root*, a directory before its
    content, never through a link. ``None`` marks what cannot be read."""
    pending = [""]
    seen = 0
    while pending:
        parent = pending.pop()
        try:
            with os.scandir(os.path.join(root, parent)) as entries:
                names = sorted(entry.name for entry in entries)
        except PermissionError:
            yield parent, None
            continue
        for name in names:
            seen += 1
            if seen > MAX_ENTRIES:
                raise WorkspaceError(f"it holds more than {MAX_ENTRIES} files and directories")
            rel = os.path.join(parent, name)
            st = os.lstat(os.path.join(root, rel))
            if stat.S_ISDIR(st.st_mode):
                pending.append(rel)
            yield rel, st


def _copy_file(source: str, dest: str, st: os.stat_result, budget: int) -> int:
    """Copy one regular file with its mode and modification time; return its size."""
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as reader:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise WorkspaceError(f"{source} changed while it was copied")
        size = 0
        with open(dest, "xb") as writer:
            while chunk := reader.read(_CHUNK):
                size += len(chunk)
                if size > budget:
                    raise WorkspaceError(f"it holds more than {MAX_BYTES} bytes")
                writer.write(chunk)
    os.chmod(dest, stat.S_IMODE(st.st_mode) & 0o777)
    os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
    return size


@dataclass(frozen=True)
class Workspace:
    root: Path
    #: Files and links as copied, by relative path.
    before: dict[str, _Signature]
    #: Sockets, pipes, devices and unreadable entries left out of the copy.
    skipped: int

    def changes(self) -> tuple[int | None, int | None]:
        """``(files written or created, files removed)`` since the copy was made;
        ``None`` twice when the copy grew past what is walked."""
        try:
            after = {
                rel: _signature(st) for rel, st in _walk(str(self.root))
                if st is not None and not stat.S_ISDIR(st.st_mode)
            }
        except (OSError, WorkspaceError):
            return None, None
        written = sum(1 for rel, sig in after.items() if self.before.get(rel) != sig)
        return written, len(self.before.keys() - after.keys())


def copy_workspace(source: Path, dest: Path) -> Workspace:
    """Copy *source* to *dest* (which must not exist).

    Raises:
        WorkspaceError: *dest* is inside *source*, the bounds are exceeded, or the
            copy fails.
    """
    src, out = os.path.realpath(source), os.path.realpath(dest)
    if out == src or out.startswith(src.rstrip(os.sep) + os.sep):
        raise WorkspaceError(f"the temporary directory {dest.parent} is inside it")
    before: dict[str, _Signature] = {}
    skipped = 0
    budget = MAX_BYTES
    try:
        os.mkdir(out, 0o700)
        for rel, st in _walk(src):
            origin, target = os.path.join(src, rel), os.path.join(out, rel)
            if st is None:
                skipped += 1
                continue
            if stat.S_ISDIR(st.st_mode):
                os.mkdir(target)
                # Owner bits are kept so that the copy can be filled and removed.
                os.chmod(target, (stat.S_IMODE(st.st_mode) & 0o777) | 0o700)
                continue
            if stat.S_ISLNK(st.st_mode):
                os.symlink(os.readlink(origin), target)
            elif stat.S_ISREG(st.st_mode) and os.access(origin, os.R_OK):
                budget -= _copy_file(origin, target, st, budget)
            else:
                skipped += 1
                continue
            before[rel] = _signature(os.lstat(target))
    except OSError as exc:
        raise WorkspaceError(str(exc)) from exc
    return Workspace(root=Path(out), before=before, skipped=skipped)


def relocate_events(
    events: list[dict[str, Any]], source: Path, copy: Path
) -> list[dict[str, Any]]:
    """*events* with every path under *source* named under *copy* (new objects).

    Under bwrap the command sees the copy at the source's own path, so its file
    events name *source*; the file checks must read the copy."""
    old, new = str(source), str(copy)

    def move(value: Any) -> Any:
        if isinstance(value, str):
            inside = value == old or value.startswith(old.rstrip(os.sep) + os.sep)
            return new + value[len(old):] if inside else value
        if isinstance(value, list):
            return [move(item) for item in value]
        if isinstance(value, dict):
            return {key: move(item) for key, item in value.items()}
        return value

    return [move(event) for event in events]
