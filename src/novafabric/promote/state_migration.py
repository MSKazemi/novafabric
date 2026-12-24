"""Copy promote bundles from the older state locations into the one that is written.

``nova seal migrate-bundles`` is the caller. Nothing here moves, deletes or overwrites a
file, and no symbolic link under a source ``promote/`` directory is followed. What cannot be
copied is reported, and the store keeps reading it where it is.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from novafabric._safe_path import fsync_dir

#: The subdirectories of ``<base>/promote/<capsule_id>/`` that hold bundle files
#: (:class:`~novafabric.promote.bundle_store.PromoteBundleStore`).
BUNDLE_KINDS = ("proposal", "approval", "approval-replaced", "bypass")

Status = Literal["copy", "conflict", "link", "error"]


@dataclass(frozen=True)
class Item:
    """One source entry: what will happen, or happened, to it.

    ``copy`` is copied (with ``apply``) or would be; ``conflict`` has a different file at
    ``target``; ``link`` is a symbolic link, left alone; ``error`` could not be read or
    written, and ``reason`` names why. A file already at ``target`` with the same bytes is
    not listed.
    """

    status: Status
    source: Path
    target: Path
    reason: str = ""


@dataclass(frozen=True)
class _Found:
    """A bundle file, a link standing where one or its directory would be, or a
    directory that could not be listed (``error`` names why)."""

    capsule_id: str
    relative: Path  # under the store's base directory
    link: bool = False
    error: str = ""


def _entries(folder: Path) -> list[os.DirEntry[str]]:
    """The entries of *folder* sorted by name; ``[]`` when it does not exist."""
    try:
        with os.scandir(folder) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _bundles_of(base: Path, relative: Path) -> Iterator[_Found]:
    """The bundle files under one ``promote/<capsule_id>/<kind>`` directory."""
    capsule_id = relative.parent.name
    try:
        if (base / relative).is_symlink():
            yield _Found(capsule_id, relative, link=True)
            return
        for entry in _entries(base / relative):
            if not entry.name.endswith(".json"):
                continue
            if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                yield _Found(capsule_id, relative / entry.name, link=entry.is_symlink())
    except OSError as exc:
        yield _Found(capsule_id, relative, error=type(exc).__name__)


def _bundles(base: Path) -> Iterator[_Found]:
    """Every bundle file under ``<base>/promote``, by name only."""
    try:
        capsules = _entries(base / "promote")
    except OSError as exc:
        yield _Found("", Path("promote"), error=type(exc).__name__)
        return
    for capsule in capsules:
        relative = Path("promote") / capsule.name
        if capsule.is_symlink():
            yield _Found(capsule.name, relative, link=True)
        elif capsule.is_dir(follow_symlinks=False):
            for kind in BUNDLE_KINDS:
                yield from _bundles_of(base, relative / kind)


def uncopied_capsules(target: Path, source: Path) -> list[str]:
    """Capsule ids with a bundle file under *source* that *target* lacks, sorted.

    Names only: reads no file, follows no link, creates nothing, and leaves out what it
    cannot list.
    """
    return sorted(
        {
            found.capsule_id
            for found in _bundles(source)
            if not (found.link or found.error or os.path.lexists(target / found.relative))
        }
    )


def copy_new(data: bytes, mode: int, target: Path) -> None:
    """Create *target* holding *data*; raise :class:`FileExistsError` if it is there.

    Written to a staging file the store never lists, then linked into place: a link,
    unlike a rename, never replaces an existing file.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{target.name}.{os.getpid()}.staged")
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    fsync_dir(target.parent)


def migrate(target: Path, sources: Sequence[Path], *, apply: bool) -> list[Item]:
    """Copy into *target* the bundles *sources* hold and it lacks; only list them unless *apply*.

    Of two sources holding the same file, the first is the one copied (the one the store
    reads) and a different second one is a ``conflict``.

    Raises:
        SealedCapsuleError: *target* is in a sealed capsule.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(target)
    items: list[Item] = []
    planned: dict[Path, bytes] = {}
    for base in sources:
        for found in _bundles(base):
            source, destination = base / found.relative, target / found.relative
            if found.error:
                items.append(Item("error", source, destination, found.error))
                continue
            if found.link:
                items.append(Item("link", source, destination))
                continue
            try:
                data = source.read_bytes()
                present = planned.get(destination)
                if present is None and os.path.lexists(destination):
                    present = destination.read_bytes()
                if present is not None:
                    if present != data:
                        items.append(Item("conflict", source, destination))
                    continue
                if apply:
                    copy_new(data, stat.S_IMODE(source.stat().st_mode), destination)
            except OSError as exc:
                items.append(Item("error", source, destination, type(exc).__name__))
                continue
            planned[destination] = data
            items.append(Item("copy", source, destination))
    return items
