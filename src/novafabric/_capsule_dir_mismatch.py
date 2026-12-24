"""Warn when capsules sit in a capsule store this process does not use.

The container deployments keep two capsule stores side by side under one data
root. Dashboard mode passes ``--capsule-dir /data/capsules`` to ``nova serve``
(``deploy/docker/entrypoint.sh``, the Helm chart's ``mode: dashboard``), while
server mode leaves ``NOVAFABRIC_CAPSULE_DIR`` unset and so writes to
``$NOVAFABRIC_HOME/capsules`` (``/data/nova/capsules``,
:func:`novafabric._paths.default_capsule_dir`). After the documented switch
from dashboard to server mode, the capsules recorded so far are still on disk
but the server neither lists nor serves them.

Nothing here moves or re-points data. :func:`find_capsule_dir_mismatch` only
reports that another store holds at least one capsule, naming both paths and the
variable to set. It is called at ``nova server start`` (a log warning) and by
``nova doctor --check-server`` (the ``capsule-store`` check).

The alternative locations are derived from ``NOVAFABRIC_HOME``, not written as
literals: ``<home>/capsules`` (the default store) and ``<home>/../capsules``
(the store beside the home, the layout the image and the chart use). The second
one is only considered when ``NOVAFABRIC_HOME`` is set explicitly, so a laptop
install with the default ``~/.novafabric`` never looks at ``~/capsules``.

The scan is read-only and bounded: at most :data:`SCAN_LIMIT` directory entries
of each candidate are looked at, one ``stat`` each, never a recursive walk. A
store that cannot be read is treated as holding nothing; this is advisory only
and never blocks start-up.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

#: The manifest that makes a directory a capsule
#: (``novafabric.capsule._manifest_write.MANIFEST_NAME``).
CAPSULE_MANIFEST = "capsule.yaml"

#: Most directory entries looked at per candidate store. A store whose first
#: capsule comes after this many other entries is not reported.
SCAN_LIMIT = 256

#: The variable an operator sets to choose the store.
CAPSULE_DIR_ENV = "NOVAFABRIC_CAPSULE_DIR"

_STORE_NAME = "capsules"


@dataclass(frozen=True)
class CapsuleDirMismatch:
    """Another capsule store holds capsules this process will not see."""

    resolved: Path
    other: Path
    example: Path

    def message(self) -> str:
        """One line naming both stores and the variable to set; no data is moved."""
        return (
            f"capsule store {self.other} holds capsules (for example {self.example.name}), "
            f"but this process uses {self.resolved}; those capsules are not listed or "
            f"served here. Set {CAPSULE_DIR_ENV} to the store that holds your capsules "
            f"(for example {CAPSULE_DIR_ENV}={self.other}). Nothing was moved."
        )


def candidate_capsule_dirs(resolved: Path, home: Path, *, home_is_explicit: bool) -> list[Path]:
    """The other stores a deployment rooted at *home* may have written to.

    ``<home>/capsules`` always; ``<home>/../capsules`` only when *home_is_explicit*.
    The resolved store itself, and duplicates, are left out.
    """
    candidates = [home / _STORE_NAME]
    if home_is_explicit:
        candidates.append(home.parent / _STORE_NAME)
    seen = {_same_key(resolved)}
    out: list[Path] = []
    for candidate in candidates:
        key = _same_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        out.append(candidate)
    return out


def first_capsule(root: Path, *, limit: int = SCAN_LIMIT) -> Path | None:
    """The first capsule directory directly under *root*, looking at ≤ *limit* entries.

    ``None`` when *root* is absent, unreadable, not a directory, or holds no
    capsule among its first *limit* entries. Symlinked entries are skipped. The first
    by name, so that the warning names the same one each time.
    """
    if limit <= 0:
        return None
    try:
        with os.scandir(root) as entries:
            looked_at = sorted(islice(entries, limit), key=lambda entry: entry.name)
        for entry in looked_at:
            try:
                if entry.is_dir(follow_symlinks=False) and os.path.isfile(
                    os.path.join(entry.path, CAPSULE_MANIFEST)
                ):
                    return Path(entry.path)
            except OSError:
                pass
    except OSError:
        return None
    return None


def find_capsule_dir_mismatch(
    resolved: Path, candidates: list[Path], *, limit: int = SCAN_LIMIT
) -> CapsuleDirMismatch | None:
    """The first of *candidates* that holds a capsule, or ``None``."""
    for candidate in candidates:
        example = first_capsule(candidate, limit=limit)
        if example is not None:
            return CapsuleDirMismatch(resolved=resolved, other=candidate, example=example)
    return None


def capsule_dir_mismatch_from_env(*, limit: int = SCAN_LIMIT) -> CapsuleDirMismatch | None:
    """:func:`find_capsule_dir_mismatch` for the store this process resolves."""
    from novafabric._paths import default_capsule_dir, nova_home

    resolved = default_capsule_dir()
    home = nova_home()
    explicit = bool(os.environ.get("NOVAFABRIC_HOME", "").strip())
    candidates = candidate_capsule_dirs(resolved, home, home_is_explicit=explicit)
    return find_capsule_dir_mismatch(resolved, candidates, limit=limit)


def warn_on_capsule_dir_mismatch(logger: logging.Logger) -> CapsuleDirMismatch | None:
    """Log a structured warning when another store holds capsules. Never raises."""
    try:
        mismatch = capsule_dir_mismatch_from_env()
    except Exception:  # noqa: BLE001 — an advisory check must never break start-up
        logger.debug("capsule store check failed", exc_info=True)
        return None
    if mismatch is not None:
        logger.warning(
            "%s",
            mismatch.message(),
            extra={
                "event": "capsule_dir_mismatch",
                "capsule_dir": str(mismatch.resolved),
                "other_capsule_dir": str(mismatch.other),
            },
        )
    return mismatch


def _same_key(path: Path) -> str:
    """A comparison key that treats ``a/../b`` and symlinked spellings as equal."""
    return os.path.realpath(os.path.expanduser(str(path)))
