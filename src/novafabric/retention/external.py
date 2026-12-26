"""Remove a purged run from the configured stores outside the local SQLite files.

Experimental. Covers the PostgreSQL metadata store, for the tenant named in
:data:`TENANT_ENV`; the KuzuDB lineage file of ``nova lineage consume``; and, only when
:data:`SHARED_LINEAGE_ENV` is ``1``, the lineage tables of a PostgreSQL registry and a
JanusGraph lineage graph. A metadata database that no lineage setting names is also
read for lineage of the run, which is then reported and not removed.

The capsule is going whatever these stores do, so nothing here raises: a store
that is busy, unreachable or refuses is simply not reported as cleared, and
:func:`novafabric.retention.derived.not_erased` then names it. Waits are short, and
a store that keeps failing is left alone for the rest of the pass.

**Several capsule stores can share these stores.** No list of the other capsule stores
exists, and none of them says which one a row came from: a copy of the run kept in
another capsule store is not seen, and its rows go too. What is checked: another
capsule of the same store with the run id, and every legal hold and WORM lock in the
registries this process can see. Give each capsule store its own metadata tenant and
lineage store.
"""

from __future__ import annotations

import getpass
import logging
import os
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from novafabric.kg.isolated import IsolatedGraphQuery
from novafabric.retention.holds import HoldLocations, active_hold_ids
from novafabric.retention.worm_state import read_worm_locks, worm_db_paths

if TYPE_CHECKING:
    from novafabric.retention.models import SweepItem

log = logging.getLogger(__name__)

POSTGRES_METADATA = "postgresql-metadata-store"
KUZU_LINEAGE = "kuzudb-lineage"
POSTGRES_LINEAGE = "postgresql-lineage"
JANUSGRAPH_LINEAGE = "janusgraph-lineage"

#: The tenant whose metadata rows a delete without a signed-in tenant may remove.
TENANT_ENV = "NOVAFABRIC_METADATA_TENANT_ID"
#: ``1`` lets a delete remove the run from the PostgreSQL and JanusGraph lineage stores.
#: Their rows name no tenant and no capsule store, so an address alone is not enough.
SHARED_LINEAGE_ENV = "NOVAFABRIC_PURGE_SHARED_LINEAGE"

#: Bounds for one run. A lock held by another transaction counts as a statement.
_CONNECT_TIMEOUT_S = 5
_STATEMENT_TIMEOUT_MS = 5_000
_KUZU_TIMEOUT_S = 30.0
#: Longer than for metadata: not every column these look in has an index.
_LINEAGE_STATEMENT_TIMEOUT_MS = 15_000
_JANUSGRAPH_TIMEOUT_S = 30.0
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


def postgres_lineage_dsns() -> list[str]:
    """The databases that may have the registry's lineage tables: its own, or a copy."""
    named = (os.environ.get(n, "").strip() for n in ("NOVAFABRIC_POSTGRES_DSN", "NOVA_DSN"))
    return list(dict.fromkeys(dsn for dsn in named if dsn))


def postgres_registry_selected() -> bool:
    """Whether a setting selects the PostgreSQL registry backend."""
    names = ("NOVAFABRIC_BACKEND", "NOVAFABRIC_SERVER_BACKEND")
    return any(os.environ.get(name, "").strip().lower() == "postgres" for name in names)


def _purges_shared_lineage() -> bool:
    return os.environ.get(SHARED_LINEAGE_ENV, "").strip() == "1"


def _is_metadata_database(dsn: str) -> bool:
    """Whether *dsn* names the configured metadata store, which is reported by itself."""
    from psycopg.conninfo import conninfo_to_dict  # noqa: PLC0415

    metadata = os.environ.get("NOVAFABRIC_METADATA_DSN", "")
    if os.environ.get("NOVAFABRIC_METADATA_BACKEND", "").lower() != "postgres" or not metadata:
        return False
    one, other = conninfo_to_dict(dsn), conninfo_to_dict(metadata)
    keys = ("host", "hostaddr", "port", "service")
    same_server = all(one.get(k) == other.get(k) for k in keys)
    return same_server and _database_name(one) == _database_name(other)


def _database_name(given: Any) -> str:
    """The database libpq connects to: without a name, the one of the user."""
    env = os.environ.get
    name = given.get("dbname") or env("PGDATABASE") or given.get("user") or env("PGUSER")
    return str(name or getpass.getuser())


def metadata_database_beside_lineage() -> str:
    """The configured metadata database when no lineage setting names it; else empty.

    It can hold lineage tables too, and no lineage removal then looks into it.
    """
    env = os.environ
    dsn = env.get("NOVAFABRIC_METADATA_DSN", "")
    if env.get("NOVAFABRIC_METADATA_BACKEND", "").lower() != "postgres" or not dsn:
        return ""
    try:
        named = any(_is_metadata_database(other) for other in postgres_lineage_dsns())
    except Exception:  # noqa: BLE001 — a DSN that cannot be read names no database
        named = False
    return "" if named else dsn


def janusgraph_url() -> str:
    """The Gremlin endpoint in the settings; empty when there is none."""
    return os.environ.get("NOVA_JANUSGRAPH_URL", "").strip()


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
    #: The capsule as a retention binding matches it; None when that was not read.
    facts: SweepItem | None


class ExternalStores:
    """The stores outside the local databases, for one pass of deletes.

    Two steps, because these rows cannot be put back: a delete calls :meth:`add`
    while it can still be undone, and the caller calls :meth:`purge` with the runs
    whose delete stands. Purge a batch together, every :meth:`group_size` deletes.

    *actor* goes into the audit entries of removals from the metadata and shared
    lineage stores. Set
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
        #: The run ids to look for beside the metadata store, for each deleted run.
        self._lookups: dict[str, set[str]] = {}
        self._cleared: dict[str, list[str]] = {}
        self._found: dict[str, list[str]] = {}
        #: The shared lineage stores that the running purge asked to remove.
        self._asked: list[str] = []

    def present(self) -> bool:
        """Whether there is a store to purge. Opens nothing."""
        return (
            self._metadata_target() is not None
            or bool(metadata_database_beside_lineage())
            or (_purges_shared_lineage() and bool(postgres_lineage_dsns() or janusgraph_url()))
            or any(path.exists() for path in kuzu_lineage_paths())
        )

    def group_size(self) -> int:
        """How many deletes of a batch to purge together: 1 when there is no store."""
        return _GROUP if self.present() else 1

    def cleared(self, run_id: str) -> list[str]:
        """The stores :meth:`purge` cleared of *run_id*, for ``not_erased``."""
        return self._cleared.get(run_id, [])

    def found(self, run_id: str) -> list[str]:
        """Stores that :meth:`purge` found may hold *run_id* and did not clear.

        For ``not_erased``: no setting names them as a place to remove it from.
        """
        return self._found.get(run_id, [])

    def add(
        self,
        run_id: str,
        capsule_path: Path,
        *,
        run_id_known: bool = True,
        facts: SweepItem | None = None,
    ) -> None:
        """Queue *run_id*, the directory name of the capsule at *capsule_path*.

        *run_id_known* is False when the run may have another id, because its manifest
        does not say: no store then counts as cleared. *facts* is the capsule as read
        before it left; without it, any binding hold keeps the rows.
        """
        if self._locations is None:
            self._locations = HoldLocations()
        self._locations.add_store(capsule_path.parent)
        self._queued[run_id] = _Queued(capsule_path, run_id_known, facts)

    def look_up(self, run_id: str, run_ids: Iterable[str]) -> None:
        """Have :meth:`purge` look for *run_ids* when *run_id* is deleted; remove nothing.

        Also for a run that is not queued with :meth:`add`: :meth:`found` then tells
        what may still hold one of *run_ids*.
        """
        self._lookups[run_id] = set(run_ids)

    def purge(self, deleted: Iterable[str], *, held: Iterable[str] = ()) -> None:
        """Remove the queued runs that are in *deleted*, and forget the other queued ones.

        Call it when their capsules are gone for good, outside anything that would
        restore one. Runs that a legal hold (of a registry or of a retention binding) or
        WORM lock covers now, or whose capsule is back, keep their rows. :meth:`cleared`
        then tells the result for each run.
        *held* are deleted runs that the caller knows a hold covers: nothing of them
        is removed, they are only looked for.

        Raises nothing but an interrupt (Ctrl-C), which ends the wait: the runs it
        reached are cleared, and the others are not.
        """
        queued, self._queued = self._queued, {}
        lookups, self._lookups = self._lookups, {}
        ids = list(deleted)
        wanted = {i: queued[i] for i in ids if i in queued}
        looked = {i: lookups[i] for i in (*ids, *held) if i in lookups}
        for run_id in {*wanted, *looked}:
            self._cleared.pop(run_id, None)  # an earlier delete of the same id
            self._found.pop(run_id, None)
        if not (wanted or looked) or not self.present():
            return
        try:
            runs = self._free(wanted) if wanted else {}
            if runs:
                self._clear(runs)
        finally:  # an interrupt ends the clearing, not the naming of what may stay
            self._look_beside_metadata(looked)

    def _clear(self, runs: dict[str, _Queued]) -> None:
        """Remove *runs*, which nothing protects, from each store."""
        self._purge_lineage(KUZU_LINEAGE, self._purge_kuzu, runs)
        self._asked = []
        try:
            self._purge_lineage(POSTGRES_LINEAGE, self._purge_postgres_lineage, runs)
            self._purge_lineage(JANUSGRAPH_LINEAGE, self._purge_janusgraph, runs)
        finally:  # an interrupt can end the wait after rows are already gone
            self._audit_shared_lineage(runs)
        for run_id in runs:
            if self._try(POSTGRES_METADATA, lambda i=run_id: self._purge_metadata(i)):  # type: ignore[misc]
                self._mark(POSTGRES_METADATA, [run_id], runs)

    def _look_beside_metadata(self, looked: dict[str, set[str]]) -> None:
        """Report PostgreSQL lineage for the runs the metadata database may hold it for.

        *looked* has the run ids to look for, for each deleted run. One that cannot be
        looked for counts as held, also when an interrupt ends the look.
        """
        dsn = metadata_database_beside_lineage()
        if not dsn or not looked:
            return
        run_ids = sorted(set().union(*looked.values()))
        may = set(run_ids)

        def _look() -> bool:
            from novafabric.lineage import _postgres_erase  # noqa: PLC0415

            may.intersection_update(
                _postgres_erase.may_hold_runs(
                    _bounded_dsn(dsn), run_ids, statement_timeout_ms=_STATEMENT_TIMEOUT_MS
                )
            )
            return True

        try:
            self._try("postgresql-metadata-lineage", _look)
        finally:
            for run_id, named in looked.items():
                if named & may:
                    self._found.setdefault(run_id, []).append(POSTGRES_LINEAGE)

    def _purge_lineage(
        self, store: str, purge: Callable[[list[str]], set[str]], runs: dict[str, _Queued]
    ) -> None:
        """Remove all *runs* from one lineage *store*; *purge* returns those it cleared."""
        cleared: set[str] = set()

        def _all() -> bool:
            cleared.update(purge(sorted(runs)))
            return True

        self._try(store, _all)
        self._mark(store, cleared, runs)

    def _mark(self, store: str, cleared: Iterable[str], runs: dict[str, _Queued]) -> None:
        for run_id in cleared:
            if runs[run_id].run_id_known:
                self._cleared.setdefault(run_id, []).append(store)

    def _audit_shared_lineage(self, runs: Iterable[str]) -> None:
        """One audit entry for each run that a shared lineage store was asked to remove.

        A store under ``may_remain`` can have lost part of the run's rows all the same.
        """
        if not self._asked:
            return
        from novafabric.server.capsule_delete import audit_index_event  # noqa: PLC0415

        for run_id in runs:
            cleared = self._cleared.get(run_id, [])
            audit_index_event(
                False,
                self._actor,
                run_id,
                {
                    "scope": "shared_lineage",
                    "cleared": [s for s in self._asked if s in cleared],
                    "may_remain": [s for s in self._asked if s not in cleared],
                    "via": "capsule_delete",
                },
            )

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
        bound: set[str] = set() if held else self._bound(runs, locations)
        free = {
            run_id: run
            for run_id, run in runs.items()
            if not held
            and run_id not in bound
            # With an unclear manifest, any lock may be on this run.
            and not (run_id in active if run.run_id_known else active)
            and not os.path.lexists(run.capsule_path)
        }
        if len(free) < len(runs):
            log.warning(
                "%d deleted run(s) keep their rows in the configured metadata and lineage "
                "stores: a legal hold or WORM lock may cover them, or the capsule is back",
                len(runs) - len(free),
            )
        return free

    @staticmethod
    def _bound(runs: dict[str, _Queued], locations: HoldLocations) -> set[str]:
        """The *runs* whose rows a retention binding keeps, asked as a delete asks, now.

        Those a binding holds, and those for which that cannot be told. Logs which and why.
        """
        from novafabric.retention.binding_holds import (  # noqa: PLC0415
            holds_on_removed_capsule,
        )
        from novafabric.server.capsule_delete import DeleteBlockedError  # noqa: PLC0415

        held: dict[str, list[str]] = {}
        unknown: dict[str, list[str]] = {}
        for run_id, run in runs.items():
            try:
                holds = holds_on_removed_capsule(
                    run.facts, run.capsule_path.parent, extra_roots=locations
                )
            except DeleteBlockedError as exc:  # it names the file and binding to repair
                unknown.setdefault(str(exc), []).append(run_id)
            except Exception as exc:  # noqa: BLE001 — unknown is not "free"
                unknown.setdefault(type(exc).__name__, []).append(run_id)
            else:
                if holds:
                    held.setdefault(", ".join(holds[:3]), []).append(run_id)
        for holds_named, ids in held.items():
            log.warning(
                "legal hold of retention binding(s) %s: run(s) %s keep their rows",
                holds_named,
                ", ".join(sorted(ids)),
            )
        for why, ids in unknown.items():
            log.warning(
                "retention bindings cannot be read, so run(s) %s keep their rows: %s",
                ", ".join(sorted(ids)),
                why,
            )
        return {run_id for ids in (*held.values(), *unknown.values()) for run_id in ids}

    def _try(self, store: str, purge: Callable[[], bool]) -> bool:
        if self._failures.get(store, 0) >= _MAX_FAILURES:
            return False
        try:
            cleared = purge()
        except Exception as exc:  # noqa: BLE001 — not_erased names the store instead
            self._failures[store] = self._failures.get(store, 0) + 1
            # The type only: a driver's message can carry the DSN or the statement.
            log.warning("%s: the run may still be there (%s)", store, type(exc).__name__)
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
        # Only the built-in default, which no setting names, may be absent.
        default = None if os.environ.get("NOVA_KUZU_PATH") else paths[0]
        if not found or any(path not in found and path != default for path in paths):
            return set()
        return set(run_ids) - refused

    def _purge_postgres_lineage(self, run_ids: list[str]) -> set[str]:
        """Remove the runs from each database; return those that none may still hold."""
        dsns = postgres_lineage_dsns()
        if not dsns or not _purges_shared_lineage():
            return set()
        from novafabric.lineage import _postgres_erase  # noqa: PLC0415

        self._asked.append(POSTGRES_LINEAGE)
        in_doubt: set[str] = set()
        for dsn in dsns:
            erased = _postgres_erase.forget_runs(
                _bounded_dsn(dsn),
                run_ids,
                statement_timeout_ms=_LINEAGE_STATEMENT_TIMEOUT_MS,
                lock_timeout_ms=_STATEMENT_TIMEOUT_MS,
            )
            in_doubt |= erased.in_doubt
            if erased.has_metadata and not _is_metadata_database(dsn):
                self._found.update((run_id, [POSTGRES_METADATA]) for run_id in run_ids)
        # A copy was cleared, but where the registry itself is, no setting says.
        if postgres_registry_selected() and not os.environ.get(
            "NOVAFABRIC_POSTGRES_DSN", ""
        ).strip():
            return set()
        return self._certain(POSTGRES_LINEAGE, run_ids, in_doubt)

    def _purge_janusgraph(self, run_ids: list[str]) -> set[str]:
        """Remove the runs from the graph; return those that it cannot still hold."""
        url = janusgraph_url()
        if not url or not _purges_shared_lineage():
            return set()
        from novafabric.lineage import _janusgraph_erase  # noqa: PLC0415

        self._asked.append(JANUSGRAPH_LINEAGE)
        in_doubt = _janusgraph_erase.forget_runs(url, run_ids, timeout_s=_JANUSGRAPH_TIMEOUT_S)
        return self._certain(JANUSGRAPH_LINEAGE, run_ids, in_doubt)

    @staticmethod
    def _certain(store: str, run_ids: list[str], in_doubt: set[str]) -> set[str]:
        if in_doubt:
            log.warning("%s: %d run(s) may still have lineage there", store, len(in_doubt))
        return set(run_ids) - in_doubt
