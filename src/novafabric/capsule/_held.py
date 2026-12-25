"""What a legal hold or WORM lock keeps in a stored capsule: every file that is there.

A hold preserves what was recorded. A command that only adds a file, or appends a record,
takes nothing away and is not stopped. One that would replace a file asks here first.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric._capsule_manifest import MANIFEST_NAMES

if TYPE_CHECKING:
    from novafabric.retention.holds import HoldLocations
    from novafabric.server.capsule_delete import DeleteBlockedError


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


def stores_as_spelled(path: Path) -> tuple[Path, ...]:
    """The store of the capsule *path* is in, before any link on the way is followed."""
    capsule = _capsule_above(os.path.abspath(path))
    return () if capsule is None else (capsule.parent,)


def capsule_naming(path: Path) -> Path | None:
    """The capsule that has the name *path* in it, whatever a link at that name points to."""
    return _capsule_above(os.path.join(os.path.realpath(path.parent), path.name))


def _capsule_above(path: str) -> Path | None:
    for folder in Path(path).parents:
        if any(os.path.lexists(folder / name) for name in MANIFEST_NAMES):
            return folder
    return None
