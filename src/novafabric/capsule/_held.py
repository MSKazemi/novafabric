"""What a legal hold or WORM lock keeps in a stored capsule: every file that is there.

A hold preserves what was recorded. A command that only adds a file, or appends a record,
takes nothing away and is not stopped. One that would replace a file asks here first.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric._capsule_manifest import MANIFEST_NAMES

if TYPE_CHECKING:
    from novafabric.retention.holds import HoldLocations
    from novafabric.server.capsule_delete import DeleteBlockedError

#: As many links as the operating system follows before it gives up.
_MAX_LINKS = 40


class HeldOutputError(Exception):
    """A write would change a file or a link of a capsule under a hold or WORM lock."""


def replace_blocked(
    path: Path,
    *,
    capsule: Path | None = None,
    stores: tuple[Path, ...] = (),
    locations: HoldLocations | None = None,
) -> DeleteBlockedError | None:
    """Why *path* must not be replaced, or None when it may be written.

    None when nothing is at *path* (a link there counts as something), and when *path* is
    in no capsule. *capsule* is given by a caller that knows which one it writes to; it
    then need not hold a manifest. Holds are looked for beside the configured store, the
    capsule, each of *stores* and the capsule *path* as spelled, whose links are not
    followed, or through *locations* instead of the configured store.
    """
    if not os.path.lexists(path):
        return None
    if capsule is None:
        capsule = _capsule_above(os.path.realpath(path))
        if capsule is None:
            return None
        stores = (*stores, *stores_as_spelled(path))
    elif capsule.name in ("", ".."):  # ``.``: a lock is looked up by the directory's name
        capsule = Path(os.path.realpath(capsule))

    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        check_rewritable,
    )

    if locations is None:
        from novafabric._paths import default_capsule_dir  # noqa: PLC0415
        from novafabric.retention.holds import HoldLocations  # noqa: PLC0415

        locations = HoldLocations(default_capsule_dir(), *stores)
    try:
        check_rewritable(capsule, locations=locations)
    except DeleteBlockedError as exc:
        return exc
    return None


def output_blocked(path: Path) -> tuple[str, DeleteBlockedError] | None:
    """Why writing to *path*, a path a user named, would change a held capsule, or None.

    A link a held capsule has in it counts wherever it leads, whether *path* is that link
    or goes through it. So does the existing file *path* ends at. A file that is only added
    to a held capsule does not. Returns the name that is kept, and the refusal.
    """
    try:
        path = path if path.is_absolute() else Path.cwd() / path
    except OSError:  # the working directory is gone: nothing can be written there
        return None
    spelled = stores_as_spelled(path)
    for link in _links_followed(path):
        capsule = _capsule_above(str(link))
        if capsule is None:
            continue
        blocked = replace_blocked(link, capsule=capsule, stores=(*spelled, capsule.parent))
        if blocked is not None:
            return link.name, blocked
    try:
        real = Path(os.path.realpath(path))
        if not real.is_file():
            return None
    except (OSError, ValueError):  # not a usable name: the writer says so
        return None
    blocked = replace_blocked(real, stores=spelled)
    return None if blocked is None else (real.name, blocked)


def kept_message(name: str, blocked: DeleteBlockedError, instead: str) -> str:
    """The refusal to write over *name*, which *blocked* keeps in its capsule."""
    return f"{blocked} {name} is already in the capsule. Nothing was written. {instead}"


def check_held_output(*paths: Path) -> None:
    """For a writer that chooses names in a directory it is given, before it writes any.

    Raises:
        HeldOutputError: one of *paths* is a file a hold keeps, or goes through a link of
            a held capsule.
    """
    for path in paths:
        found = output_blocked(path)
        if found is not None:
            raise HeldOutputError(kept_message(*found, "Use a path outside the capsule."))


def _links_followed(path: Path) -> Iterator[Path]:
    """Each link met on the way to the absolute *path*, itself included, in its real folder.

    Stops after as many as the operating system follows.
    """
    pending = list(reversed(path.parts))
    real = Path(pending.pop())  # the root
    followed = 0
    while pending and followed < _MAX_LINKS:
        part = pending.pop()
        if part == "..":
            real = real.parent
            continue
        name = real / part
        try:
            target = Path(os.readlink(name))
        except (OSError, ValueError):  # not a link, or nothing there
            real = name
            continue
        yield name
        followed += 1
        if target.is_absolute():
            real = Path(target.anchor)
            pending.extend(reversed(target.parts[1:]))
        else:
            pending.extend(reversed(target.parts))


def stores_as_spelled(path: Path) -> tuple[Path, ...]:
    """The store of the capsule *path* is in, before any link on the way is followed."""
    capsule = _capsule_above(os.path.abspath(path))
    return () if capsule is None else (capsule.parent,)


def _capsule_above(path: str) -> Path | None:
    for folder in Path(path).parents:
        if any(os.path.lexists(folder / name) for name in MANIFEST_NAMES):
            return folder
    return None
