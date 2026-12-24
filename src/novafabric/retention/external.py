"""Remove a purged run from two configured stores outside the local SQLite files.

Experimental. Covers the PostgreSQL metadata store, for the tenant named in
:data:`TENANT_ENV`, and the KuzuDB lineage file of ``nova lineage consume``.

The capsule is going whatever these stores do, so nothing here raises: a store
that is busy, unreachable or refuses is simply not reported as cleared, and
:func:`novafabric.retention.derived.not_erased` then names it. Waits are short, and
a store that keeps failing is left alone for the rest of the pass.

**Several capsule stores can share these two.** No list of the other capsule stores
exists, and neither store says which one a row came from: a copy of the run kept in
another capsule store is not seen, and its rows go too. What is checked: another
capsule of the same store with the run id, and every legal hold and WORM lock in the
registries this process can see. Give each capsule store its own metadata tenant and
lineage file.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from novafabric.kg.isolated import IsolatedGraphQuery
from novafabric.retention.holds import HoldLocations, active_hold_ids
from novafabric.retention.worm_state import read_worm_locks, worm_db_paths

log = logging.getLogger(__name__)

POSTGRES_METADATA = "postgresql-metadata-store"
KUZU_LINEAGE = "kuzudb-lineage"

#: The tenant whose metadata rows a delete without a signed-in tenant may remove.
TENANT_ENV = "NOVAFABRIC_METADATA_TENANT_ID"

#: Bounds for one run. A lock held by another transaction counts as a statement.
_CONNECT_TIMEOUT_S = 5
_STATEMENT_TIMEOUT_MS = 5_000
_KUZU_TIMEOUT_S = 30.0
#: Failures in a row after which a store is not tried again in this pass.
_MAX_FAILURES = 3
#: Deletes after which a batch purges. One KuzuDB worker, about two seconds, serves
#: them all. Small, because a process killed during the purge loses the audit entries
#: of the group.
_GROUP = 20


def kuzu_lineage_paths() -> list[Path]:
    """The lineage files the settings name, existing or not.

    ``nova lineage consume`` writes the first; its default is relative to its
    directory. Only the deployment profiles set ``NOVA_KUZU_DB_PATH``.
    """
    paths = [Path(os.environ.get("NOVA_KUZU_PATH") or ".nova/kg/lineage.kuzu")]
    profile = os.environ.get("NOVA_KUZU_DB_PATH")
    if profile and Path(profile).resolve() != paths[0].resolve():
        paths.append(Path(profile))
    return paths


def _bounded_dsn(dsn: str) -> str:
    """*dsn* with bounds on connecting and on a peer that stops answering."""
    from psycopg.conninfo import conninfo_to_dict, make_conninfo  # noqa: PLC0415

    given: dict[str, Any] = conninfo_to_dict(dsn)
    asked = int(given.get("connect_timeout") or 0)
    bounds: dict[str, Any] = {
        "connect_timeout": min(asked, _CONNECT_TIMEOUT_S) if asked > 0 else _CONNECT_TIMEOUT_S
    }
    if "tcp_user_timeout" not in given:
        bounds["tcp_user_timeout"] = _STATEMENT_TIMEOUT_MS * 2
    return make_conninfo(dsn, **bounds)


def _delete_metadata_rows(dsn: str, tenant_id: UUID, run_id: UUID) -> int:
    """Delete the tenant's rows of the run in one transaction; return runs rows removed."""
    from novafabric.metadata_store.postgres import PostgresMetadataStore  # noqa: PLC0415

    # Not get_metadata_store(): it may open a pool, whose waits are longer.
    store = PostgresMetadataStore(_bounded_dsn(dsn), statement_timeout_ms=_STATEMENT_TIMEOUT_MS)
    with store.begin_tenant_context(tenant_id) as ctx:
        return int(ctx.delete_run(run_id, tenant_id))


@dataclass(frozen=True)
class _Queued:
    """A run whose local rows are gone and that the stores may still hold."""

    #: Where the capsule was.
    capsule_path: Path
    #: False when the manifest did not say which run it has.
    run_id_known: bool


class ExternalStores:
    """The stores outside the local databases, for one pass of deletes.

    Two steps, because these rows cannot be put back: a delete calls :meth:`add`
    while it can still be undone, and the caller calls :meth:`purge` with the runs
    whose delete stands. Purge a batch together, every :meth:`group_size` deletes.

    *actor* goes into the audit entry of removed metadata rows. Set
    *caller_deletes_metadata* when the caller removes its own tenant's rows: those of
    the tenant in the settings are then not touched. *locations* is where the caller
    looks for legal holds and WORM locks; what lies beside the capsule stores is
    always searched.
    """

    def __init__(
        self,
        *,
        actor: str = "system",
        caller_deletes_metadata: bool = False,
        locations: HoldLocations | None = None,
    ) -> None:
        self._actor = actor
        self._skip_metadata = caller_deletes_metadata
        self._locations = locations
        self._failures: dict[str, int] = {}
        self._queued: dict[str, _Queued] = {}
        self._cleared: dict[str, list[str]] = {}

    def present(self) -> bool:
        """Whether there is a store to purge. Opens nothing."""
        return self._metadata_target() is not None or any(
            path.exists() for path in kuzu_lineage_paths()
        )

    def group_size(self) -> int:
        """How many deletes of a batch to purge together: 1 when there is no store."""
        return _GROUP if self.present() else 1

    def cleared(self, run_id: str) -> list[str]:
        """The stores :meth:`purge` cleared of *run_id*, for ``not_erased``."""
        return self._cleared.get(run_id, [])

    def add(self, run_id: str, capsule_path: Path, *, run_id_known: bool = True) -> None:
        """Queue *run_id*, the directory name of the capsule at *capsule_path*.

        *run_id_known* is False when the run may have another id, because its manifest
        does not say: no store then counts as cleared.
        """
        if self._locations is None:
            self._locations = HoldLocations()
        self._locations.add_store(capsule_path.parent)
        self._queued[run_id] = _Queued(capsule_path, run_id_known)

    def purge(self, deleted: Iterable[str]) -> None:
        """Remove the queued runs that are in *deleted*, and forget the other queued ones.

        Call it when their capsules are gone for good, outside anything that would
        restore one. Runs that a legal hold or WORM lock covers now, or whose capsule
        is back, keep their rows. :meth:`cleared` then tells the result for each run.

        Raises nothing but an interrupt (Ctrl-C), which ends the wait: the runs it
        reached are cleared, and the others are not.
        """
        queued, self._queued = self._queued, {}
        wanted = {i: queued[i] for i in deleted if i in queued}
        for run_id in wanted:
            self._cleared.pop(run_id, None)  # an earlier delete of the same id
        runs = self._free(wanted) if wanted and self.present() else {}
        if not runs:
            return
        lineage: set[str] = set()

        def _lineage() -> bool:
            lineage.update(self._purge_kuzu(sorted(runs)))
            return True

        self._try(KUZU_LINEAGE, _lineage)
        self._mark(KUZU_LINEAGE, lineage, runs)
        for run_id in runs:
            if self._try(POSTGRES_METADATA, lambda i=run_id: self._purge_metadata(i)):  # type: ignore[misc]
                self._mark(POSTGRES_METADATA, [run_id], runs)

    def _mark(self, store: str, cleared: Iterable[str], runs: dict[str, _Queued]) -> None:
        for run_id in cleared:
            if runs[run_id].run_id_known:
                self._cleared.setdefault(run_id, []).append(store)

    def _free(self, runs: dict[str, _Queued]) -> dict[str, _Queued]:
        """The *runs* that nothing protects now. None when that cannot be told."""
        locations = self._locations or HoldLocations()
        try:
            # A legal hold names no run: any active one covers them all.
            held = bool(active_hold_ids(extra_roots=locations))
            locks = read_worm_locks(worm_db_paths(extra_roots=locations))
            now = datetime.now(timezone.utc)
            active = {run_id for run_id, until in locks.items() if until > now}
        except Exception as exc:  # noqa: BLE001 — unknown is not "free"
            log.warning("holds and locks cannot be read (%s)", type(exc).__name__)
            held, active = True, set()
        free = {
            run_id: run
            for run_id, run in runs.items()
            if not held
            # With an unclear manifest, any lock may be on this run.
            and not (run_id in active if run.run_id_known else active)
            and not os.path.lexists(run.capsule_path)
        }
        if len(free) < len(runs):
            log.warning(
                "%d deleted run(s) keep their rows in %s and %s: a legal hold or WORM lock "
                "may cover them, or the capsule is back",
                len(runs) - len(free),
                POSTGRES_METADATA,
                KUZU_LINEAGE,
            )
        return free

    def _try(self, store: str, purge: Callable[[], bool]) -> bool:
        if self._failures.get(store, 0) >= _MAX_FAILURES:
            return False
        try:
            cleared = purge()
        except Exception as exc:  # noqa: BLE001 — not_erased names the store instead
            self._failures[store] = self._failures.get(store, 0) + 1
            # The type only: a driver's message can carry the DSN or the statement.
            log.warning("%s: nothing was removed (%s)", store, type(exc).__name__)
            return False
        self._failures[store] = 0
        return cleared

    def _metadata_target(self) -> tuple[str, UUID] | None:
        """The DSN and tenant to delete for, or None when there is none to delete for."""
        env = os.environ
        if self._skip_metadata or env.get("NOVAFABRIC_METADATA_BACKEND", "").lower() != "postgres":
            return None
        dsn, tenant = env.get("NOVAFABRIC_METADATA_DSN", ""), env.get(TENANT_ENV, "").strip()
        if not dsn or not tenant:
            return None
        try:
            return dsn, UUID(tenant)
        except ValueError:
            log.warning("%s is not a UUID: no metadata rows are removed", TENANT_ENV)
            return None

    def _purge_metadata(self, run_id: str) -> bool:
        """Whether the store had the run and removed it.

        A wrong tenant, or a run registered under another id, looks the same as no
        row, so no row does not count as cleared.
        """
        target = self._metadata_target()
        if target is None:
            return False
        try:
            run = UUID(run_id)  # the store registers a run under a UUID only
        except ValueError:
            return False
        dsn, tenant_id = target
        if not _delete_metadata_rows(dsn, tenant_id, run):
            return False
        from novafabric.server.capsule_delete import audit_index_event  # noqa: PLC0415

        audit_index_event(
            False,
            self._actor,
            run_id,
            {"tenant_id": str(tenant_id), "scope": "metadata_index", "via": "capsule_delete"},
        )
        return True

    def _purge_kuzu(self, run_ids: Collection[str]) -> set[str]:
        """Remove the runs from each lineage file; return those that none still holds."""
        paths = kuzu_lineage_paths()
        found = [path for path in paths if path.exists()]
        refused: set[str] = set()
        for path in found:
            # In a worker process: a damaged native store must not end this one.
            refused.update(
                IsolatedGraphQuery(idle_timeout=_KUZU_TIMEOUT_S).call(
                    path.resolve(), "forget_lineage_runs", {"run_ids": list(run_ids)}
                )
            )
        if refused:
            log.warning("%s: %d run(s) have unknown edges and stay", KUZU_LINEAGE, len(refused))
        # A file that a setting names and that is not here may be on another host.
        if not found or any(path not in found for path in paths[1:]):
            return set()
        return set(run_ids) - refused
