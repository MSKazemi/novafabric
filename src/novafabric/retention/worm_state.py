# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Local WORM locks for deletion gates, read fail-closed (ADR-0031 §4, PR #158).

Every path that deletes capsule data reads WORM locks through this module:
``nova capsule delete``, ``DELETE /v0/capsules/{id}``, ``POST
/v0/capsules/bulk-delete``, serve's ``DELETE /api/runs/{id}``, metadata-index
deletion (all via :mod:`novafabric.server.capsule_delete`), and ``nova retention
plan|apply|status|explain`` including the apply-time re-check.

**Configured.** Local WORM state is configured when a ``worm.db`` entry exists in
any registry location the hold store uses (:func:`novafabric.retention.holds.hold_roots`:
``$NOVAFABRIC_HOME/registries/<r>/``, the legacy ``./.novafabric/registries/<r>/`` and
the capsule base's ``<capsule_dir>/../registries/<r>/``), or when the operator names
one with ``nova retention --worm-db``. No such entry anywhere means no local WORM is
configured, and deletion is not blocked by WORM.

**Fail closed.** A configured database that cannot be read -- missing (when named
explicitly), not a regular file, empty, not SQLite, without its table, with a row
that does not parse, permission denied, or locked -- raises
:class:`WormStateUnavailableError`. "We could not read it" never reads as "there
is no lock". There is no override: the operator repairs or restores the database.

**Which capsule a lock protects.** A lock is recorded under the id its writer gave,
the run id. A capsule directory can have another name, so :func:`worm_hold` also
looks for the ``run_id`` of its manifest. When the manifest does not say, any active
lock may be the capsule's and holds it.

The local adapter is dev/test-only (ADR-0031): this check protects against a
damaged or misplaced file, not against an administrator who edits it.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from novafabric.retention.holds import (
    UNRESOLVED_LINK_REASON,
    WORM_DB_FILENAME,
    RegistryStateUnreadableError,
    entry_present,
    hold_roots,
    link_does_not_resolve,
    location_problem,
    refuse_lost_location,
    registry_file_entries,
)
from novafabric.storage._local_worm import WormDatabaseUnreadableError, read_worm_entries

logger = logging.getLogger(__name__)

#: Refusal code every deletion surface reports (HTTP 409 on the server routes).
WORM_STATE_UNAVAILABLE = "worm_state_unavailable"
#: Refusal code for a capsule that an active lock holds, or may hold.
WORM_HOLD = "worm_hold"


class WormStateUnavailableError(Exception):
    """Configured local WORM state cannot be read, so no deletion may proceed."""

    code = WORM_STATE_UNAVAILABLE

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(
            f"{WORM_STATE_UNAVAILABLE}: WORM database {path} is configured but cannot "
            f"be read ({reason}); nothing was deleted. Repair or restore it, then retry."
        )
        self.path = path
        self.reason = reason


def worm_db_paths(
    registry: str | None = None, *, extra_roots: Iterable[Path] = ()
) -> list[Path]:
    """Every configured ``worm.db`` entry, canonical root first.

    *registry* ``None`` means every registry directory under every root (the
    delete core: holds and WORM are consulted across registries).

    Raises:
        WormStateUnavailableError: a root or registry directory exists but cannot
            be listed or searched, or was there earlier and is gone
            (:class:`~novafabric.retention.holds.HoldLocations`), so a ``worm.db``
            in it cannot be ruled out.
    """
    try:
        if registry is not None:
            return registry_file_entries(registry, WORM_DB_FILENAME, extra_roots=extra_roots)
        found: list[Path] = []
        for root in hold_roots(extra_roots):
            problem = location_problem(root)
            if problem is not None:
                raise RegistryStateUnreadableError(*problem)
            try:
                names = sorted(os.listdir(root))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                raise RegistryStateUnreadableError(root, f"cannot be listed: {exc}") from exc
            # A non-directory entry yields NotADirectoryError, i.e. "absent".
            for name in names:
                if link_does_not_resolve(root / name):
                    raise RegistryStateUnreadableError(root / name, UNRESOLVED_LINK_REASON)
                if entry_present(candidate := root / name / WORM_DB_FILENAME):
                    found.append(candidate)
        refuse_lost_location(extra_roots)
        return found
    except RegistryStateUnreadableError as exc:
        raise WormStateUnavailableError(exc.path, exc.reason) from exc


def _unchecked() -> None:
    return None


def read_worm_locks(
    paths: Iterable[Path],
    *,
    required: Iterable[Path] = (),
    check: Callable[[], None] = _unchecked,
) -> dict[str, datetime]:
    """Every lock in *paths* and *required*; the latest ``locked_until`` wins per capsule.

    *paths* are discovered entries (:func:`worm_db_paths`); one that has vanished
    since discovery is skipped. *required* are databases the operator named
    explicitly, which must exist.

    Raises:
        WormStateUnavailableError: a database cannot be read (see module docstring).
    """
    locks: dict[str, datetime] = {}
    must_exist = list(dict.fromkeys(required))
    for path in dict.fromkeys([*must_exist, *paths]):
        try:
            if path not in must_exist and not entry_present(path):
                continue
            entries = read_worm_entries(path, check=check)
        except (RegistryStateUnreadableError, WormDatabaseUnreadableError) as exc:
            logger.error(
                "WORM database %s unreadable (%s): refusing deletion (fail closed)",
                path,
                exc.reason,
            )
            raise WormStateUnavailableError(path, exc.reason) from exc
        for entry in entries:
            until = entry.locked_until
            if until is None:
                # A local row always carries a date. One that does not cannot be
                # shown to have passed: refuse, never read it as "unlocked".
                raise WormStateUnavailableError(
                    path, f"lock on {entry.capsule_id!r} has no retention date"
                )
            current = locks.get(entry.capsule_id)
            if current is None or until > current:
                locks[entry.capsule_id] = until
    return locks


@dataclass(frozen=True)
class WormHold:
    """An active lock that holds a capsule, or may hold it."""

    #: When *run_id* is ``None``, the end of the last active lock.
    locked_until: datetime
    #: The id the lock is recorded under; ``None`` when the capsule's manifest does not
    #: say which run it has, or names another than the directory, so that the lock may
    #: be another run's.
    run_id: str | None
    #: The run the manifest names, when that is not the directory's: the second case.
    manifest_run_id: str | None = None

    def reason(self, item_id: str) -> str:
        """The reason a retention record gives: the bare code, or the code and what to do."""
        if self.run_id is not None:
            return WORM_HOLD
        return f"{WORM_HOLD}: {run_unclear(item_id, self.manifest_run_id)}"


def names_another_run(run_id: object, dir_name: str) -> bool:
    """Whether a manifest's *run_id* names a run other than the directory *dir_name*.

    Locks are recorded by run id and deletes remove a directory: every check of whether
    the two agree uses this. A manifest without a ``run_id`` names none.
    """
    return run_id is not None and str(run_id) != dir_name


def run_unclear(item_id: str, manifest_run_id: str | None = None) -> str:
    """Why a lock that names another id holds the capsule *item_id*, and what to do."""
    if manifest_run_id is not None:
        return (
            f"the manifest of '{item_id}' names run {manifest_run_id[:120]!r}, which is "
            "not the directory name, so an unexpired WORM lock may be on the run it was "
            "captured as. Make the directory name and the manifest run_id both state that "
            "run, then retry"
        )
    return (
        f"the manifest of '{item_id}' does not say which run it has, so an unexpired WORM "
        "lock may be on it. Repair the manifest so that it states the run_id, then retry"
    )


def worm_hold(
    locks: Mapping[str, datetime], item_id: str, capsule_path: Path | None, *, now: datetime
) -> WormHold | None:
    """The lock of *locks* that is active at *now* and holds the capsule, or ``None``.

    A lock counts when it names *item_id* (the directory name) or the ``run_id`` of the
    manifest in *capsule_path*, as :func:`~novafabric.retention.derived.graph_entry`
    reads it for the purge. When the manifest does not say which run it has, or names a
    run other than *item_id* (:func:`names_another_run`), every active lock holds the
    capsule: an edited manifest must not release it. A seal is no exception, because
    reading the signed run id does not verify it. The manifest is read only when some
    lock is active and none names *item_id*; without a capsule at *capsule_path* only
    *item_id* counts.
    """
    active = {i: until for i, until in locks.items() if until > now}
    if item_id in active:
        return WormHold(active[item_id], item_id)
    if not active or capsule_path is None or not os.path.lexists(capsule_path):
        return None
    from novafabric.retention.derived import graph_entry  # noqa: PLC0415 - heavy, rarely needed

    entry = graph_entry(capsule_path)
    if not entry.run_id_known:
        return WormHold(max(active.values()), None)
    until = active.get(entry.run_id)
    if until is not None:
        return WormHold(until, entry.run_id)
    if names_another_run(entry.run_id, item_id):
        return WormHold(max(active.values()), None, entry.run_id)
    return None
