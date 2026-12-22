"""The promote bundle store's directory for the REST server and the dashboard.

Both read and write the store ``nova seal`` uses, so a proposal made on the command line is
the one they show: :func:`novafabric._paths.seal_data_dir`. Before that was one rule, they
used ``nova_home()``. With ``NOVAFABRIC_HOME`` unset that is ``~/.novafabric``, which
``nova seal`` never wrote to, so bundles an operator keeps there are no longer found. The
first call that resolves such a directory logs one warning naming both places.

Nothing under the old directory is read or moved: only directory and file names are listed.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from novafabric import _paths

logger = logging.getLogger(__name__)

#: Most capsule directories looked at; a store with more is still reported if one of the
#: first holds a bundle.
_SCAN_LIMIT = 10_000

#: The subdirectories of ``<base>/promote/<capsule_id>/`` that hold bundle files
#: (:class:`~novafabric.promote.bundle_store.PromoteBundleStore`).
_BUNDLE_KINDS = ("proposal", "approval", "bypass")

_warned = False


def capsules_with_proposal(base_dir: Path) -> list[str]:
    """Capsule ids under ``<base_dir>/promote`` that hold a proposal file, sorted.

    Names only: never reads a file, never follows a link, never creates a directory, and
    returns ``[]`` when the store is missing or unreadable.
    """
    found: list[str] = []
    try:
        with os.scandir(base_dir / "promote") as capsules:
            for n, capsule in enumerate(capsules):
                if n >= _SCAN_LIMIT:
                    break
                if not capsule.is_dir(follow_symlinks=False):
                    continue
                try:
                    with os.scandir(os.path.join(capsule.path, "proposal")) as files:
                        if any(
                            f.name.endswith(".json") and f.is_file(follow_symlinks=False)
                            for f in files
                        ):
                            found.append(capsule.name)
                except OSError:
                    continue
    except OSError:
        return []
    return sorted(found)


def store_holds_bundles(base_dir: Path) -> bool:
    """True when ``<base_dir>/promote`` holds a proposal, approval or bypass file.

    Lists names only, never follows a link, never reads a file, never raises.
    """
    try:
        with os.scandir(base_dir / "promote") as capsules:
            for n, capsule in enumerate(capsules):
                if n >= _SCAN_LIMIT:
                    return False
                if not capsule.is_dir(follow_symlinks=False):
                    continue
                for kind in _BUNDLE_KINDS:
                    try:
                        with os.scandir(os.path.join(capsule.path, kind)) as files:
                            if any(
                                f.name.endswith(".json") and f.is_file(follow_symlinks=False)
                                for f in files
                            ):
                                return True
                    except OSError:
                        continue
    except OSError:
        return False
    return False


def service_seal_data_dir() -> Path:
    """The store directory for the server and the dashboard: ``seal_data_dir()``.

    Logs one warning per process when ``NOVAFABRIC_HOME`` is unset and the directory the
    server and the dashboard used before (``nova_home()``) holds bundles this one does not.
    """
    global _warned  # noqa: PLW0603 — once per process, not per request
    chosen = _paths.seal_data_dir()
    if _warned or os.environ.get("NOVAFABRIC_HOME"):
        return chosen
    old = _paths.nova_home()
    if old == chosen or not store_holds_bundles(old):
        return chosen
    _warned = True
    logger.warning(
        "seal bundles found under %s are not read: the server and the dashboard now use the "
        "directory `nova seal` uses, %s. Move them there, or set NOVAFABRIC_HOME=%s to keep "
        "using the old directory (it then applies to the command line too).",
        old,
        chosen,
        old,
    )
    return chosen
