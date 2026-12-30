"""The SHA-256 of a file or directory tree, read without following a link.

Used by the Ray adapters for checkpoints, datasets and model files. The digest says what was on
disk when it was read, not that the bytes were used.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

_MAX_DEPTH = 32
_CHUNK = 1 << 20


class NotVerifiable(Exception):
    """Why a path could not be hashed; the message is a fixed reason code."""


def hash_tree(path: Path, max_bytes: int, max_entries: int) -> tuple[str, int, int]:
    """``(digest, file count, byte count)`` of a file or directory tree.

    A file's digest is the SHA-256 of its bytes. A directory's is the SHA-256 of
    ``novafabric-tree-v1`` followed by one ``[relative path, size, sha256]`` JSON line per
    file, sorted by path. Anything that is a link or not a regular file or directory
    refuses the whole tree: a digest over part of the tree would mislead.
    """
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None or os.scandir not in os.supports_fd:
        raise NotVerifiable("unsupported_platform")
    # O_NONBLOCK: opening a FIFO must not stall the workload.
    flags = os.O_RDONLY | nofollow | os.O_NONBLOCK | os.O_CLOEXEC
    files: list[tuple[str, int, str]] = []
    seen = total = 0

    def hash_file(fd: int, before: os.stat_result) -> tuple[int, str]:
        nonlocal total
        sha = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, _CHUNK):
            size += len(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise NotVerifiable("too_large")
            sha.update(chunk)
        after = os.fstat(fd)
        if (size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ):
            raise NotVerifiable("changed_while_reading")
        return size, sha.hexdigest()

    def walk(fd: int, prefix: str, depth: int) -> None:
        nonlocal seen
        if depth > _MAX_DEPTH:
            raise NotVerifiable("too_deep")
        names: list[str] = []
        with os.scandir(fd) as listing:
            for item in listing:
                seen += 1
                if seen > max_entries:
                    raise NotVerifiable("too_many_entries")
                names.append(item.name)
        for child_name in sorted(names):
            if stat.S_ISLNK(os.stat(child_name, dir_fd=fd, follow_symlinks=False).st_mode):
                raise NotVerifiable("link")
            child = os.open(child_name, flags, dir_fd=fd)
            try:
                info = os.fstat(child)
                relative = prefix + child_name
                if stat.S_ISDIR(info.st_mode):
                    walk(child, relative + "/", depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    size, hexdigest = hash_file(child, info)
                    files.append((relative, size, hexdigest))
                else:
                    raise NotVerifiable("special_file")
            finally:
                os.close(child)

    if stat.S_ISLNK(os.lstat(path).st_mode):
        raise NotVerifiable("link")
    root = os.open(path, flags)
    try:
        info = os.fstat(root)
        if stat.S_ISREG(info.st_mode):
            size, hexdigest = hash_file(root, info)
            return f"sha256:{hexdigest}", 1, size
        if not stat.S_ISDIR(info.st_mode):
            raise NotVerifiable("special_file")
        walk(root, "", 0)
    finally:
        os.close(root)
    if not files:
        raise NotVerifiable("empty")
    tree = hashlib.sha256(b"novafabric-tree-v1\n")
    for row in sorted(files):
        tree.update(json.dumps(row).encode("ascii") + b"\n")
    return f"sha256:{tree.hexdigest()}", len(files), total
