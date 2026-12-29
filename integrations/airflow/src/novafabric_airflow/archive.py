"""Whether a capsule may be called archived: ``ARCHIVED`` or ``UNKNOWN``.

No Airflow import and no NovaFabric import.

``ARCHIVED`` needs all of these: the caller declared the capsule root durable, it
is not on storage known to be lost with the machine, container or pod, it is on a
listed file system if the DAG gives a list, every file and directory of the capsule
was flushed without an error, and the bytes read back give the recorded digest.
Before each read-back the kernel is asked to drop its cached copy, so that the
bytes come from storage and not from memory. That is advice it may not follow.
Anything else is ``UNKNOWN``: it is not known whether the evidence is kept.

The declaration is needed because a disk that is deleted with its machine looks
like any other disk from inside it. It is believed, not proven.

It is not a replica or a backup, and a read may still be answered from a cache.
A checking worker on another machine is the stronger read.

Nothing here raises: the archive state never changes the workload's result.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path

from novafabric_airflow.receipts import capsule_digest

log = logging.getLogger(__name__)

ARCHIVED = "ARCHIVED"
UNKNOWN = "UNKNOWN"

#: Memory, and a container's own writable layer.
_VOLATILE_FILE_SYSTEMS = frozenset({"tmpfs", "ramfs", "overlay"})
#: In the source directory of a mount: a volume that Kubernetes deletes with the pod. On
#: disk it has the file system type of the node, so the type alone does not show it.
_EMPTY_DIR = "kubernetes.io~empty-dir"
_MOUNTS = Path("/proc/self/mountinfo")


def persist(
    capsule_dir: str,
    capsule_root: str,
    file_systems: Collection[str] | None = None,
    *,
    durable_root: bool = False,
) -> tuple[str, str | None]:
    """Flush the capsule and read it back: ``(state, digest)``.

    *durable_root* says that the storage under *capsule_root* outlives the worker;
    only ``True`` does. With *file_systems*, only a capsule on one of these file
    system types can be ``ARCHIVED``. The digest is ``None`` whenever the state is
    ``UNKNOWN``.
    """
    try:
        root, capsule = _inside(capsule_dir, capsule_root)
        kind, source = _mount(capsule)
        reason = None
        if kind in _VOLATILE_FILE_SYSTEMS:
            reason = f"the capsule root is on {kind}"
        elif _EMPTY_DIR in source.split("/"):
            reason = "the capsule root is on a Kubernetes emptyDir"
        elif file_systems is not None and kind not in file_systems:
            reason = f"the file system of the capsule root ({kind or 'unknown'}) is not listed"
        if reason:
            log.warning("capsule persistence not confirmed: %s", reason)
            return UNKNOWN, None
        _flush(capsule)
        # The directory entries that lead to the capsule, up to the root.
        for parent in capsule.parents:
            _fsync(parent)
            if parent == root:
                break
        # Flushed all the same: only the claim needs the declaration.
        if durable_root is not True:
            log.warning("capsule persistence not confirmed: capsule root not declared durable")
            return UNKNOWN, None
        return ARCHIVED, capsule_digest(capsule)
    except (OSError, ValueError) as exc:
        # The type only: the message can hold paths.
        log.warning("capsule persistence not confirmed: %s", type(exc).__name__)
        return UNKNOWN, None


def confirm(reference: Mapping[str, object] | None, capsule_root: str) -> str:
    """``ARCHIVED`` only if the capture said so and the capsule still matches."""
    if not isinstance(reference, Mapping) or reference.get("archive") != ARCHIVED:
        return UNKNOWN
    capsule_dir = reference.get("capsule_dir")
    if not isinstance(capsule_dir, str):
        return UNKNOWN
    try:
        _, capsule = _inside(capsule_dir, capsule_root)
        for _, files in _walk(capsule):
            for path in files:
                _drop_cache(path)
        actual = capsule_digest(capsule)
    except (OSError, ValueError):
        return UNKNOWN
    return ARCHIVED if actual == reference.get("capsule_digest") else UNKNOWN


def _inside(capsule_dir: str, capsule_root: str) -> tuple[Path, Path]:
    """Both paths resolved; the capsule must exist below the root."""
    if not capsule_dir or not capsule_root:
        raise ValueError("no capsule or no capsule root")
    try:
        root = Path(capsule_root).resolve(strict=True)
        capsule = Path(capsule_dir).resolve(strict=True)
    except RuntimeError as exc:  # a loop of links, on Python 3.12
        raise ValueError("the path is a loop of links") from exc
    if root not in capsule.parents or not capsule.is_dir():
        raise ValueError("the capsule is not a directory below the capsule root")
    return root, capsule


def _mount(path: Path) -> tuple[str | None, str]:
    """The mount that holds the resolved *path*: file system type and source directory.

    ``(None, "")`` if it cannot be told.
    """
    try:
        lines = os.fsdecode(_MOUNTS.read_bytes()).splitlines()
    except OSError:
        return None, ""  # not Linux
    best, kind, directory = -1, None, ""
    for line in lines:
        mount, _, source = line.partition(" - ")
        fields = mount.split(" ")
        if len(fields) < 5 or not source:
            continue
        point = Path(_unescape(fields[4]))
        # A later mount on the same directory hides the earlier one.
        if (point == path or point in path.parents) and len(point.parts) >= best:
            best, kind = len(point.parts), source.split(" ")[0]
            directory = _unescape(fields[3])
    return kind, directory


def _unescape(field: str) -> str:
    """The kernel writes space, tab, newline and backslash as octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)


def _walk(capsule: Path) -> Iterator[tuple[Path, list[Path]]]:
    """Each directory of the capsule with its regular files. Unreadable: ``OSError``."""

    def fail(error: OSError) -> None:
        raise error

    for parent, _dirs, names in os.walk(capsule, onerror=fail):
        paths = [Path(parent) / name for name in names]
        # Links and special files are never opened; the digest refuses links.
        yield Path(parent), [p for p in paths if stat.S_ISREG(p.lstat().st_mode)]


def _flush(capsule: Path) -> None:
    for directory, files in _walk(capsule):
        for path in files:
            _fsync(path)
            _drop_cache(path)  # only clean pages can be dropped, so after the flush
        _fsync(directory)


def _fsync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _drop_cache(path: Path) -> None:
    """Ask the kernel to forget its cached copy of the file, so a read goes to storage.

    Best effort: a system without the call, or one that refuses it, reads as before.
    """
    advise = getattr(os, "posix_fadvise", None)
    if advise is None:  # not Linux
        return
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            advise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(descriptor)
    except OSError as exc:
        log.debug("the cached copy of a capsule file was not dropped: %s", type(exc).__name__)
