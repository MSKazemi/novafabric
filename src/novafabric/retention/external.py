"""Remove a purged run from two configured stores outside the local SQLite files.

Experimental. Covers the PostgreSQL metadata store, for the tenant named in
:data:`TENANT_ENV`, and the KuzuDB lineage file of ``nova lineage consume``.

The capsule is going whatever these stores do, so nothing here raises: a store
that is busy, unreachable or refuses is simply not reported as cleared, and
:func:`novafabric.retention.derived.not_erased` then names it. Waits are short, and
a store that keeps failing is left alone for the rest of the pass.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any
from uuid import UUID

from novafabric.kg.isolated import IsolatedGraphQuery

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


def _delete_metadata_rows(dsn: str, tenant_id: UUID, run_ids: Collection[UUID]) -> int:
    """Delete the tenant's rows of the runs in one transaction; return runs rows removed."""
    from novafabric.metadata_store.postgres import PostgresMetadataStore  # noqa: PLC0415

    # Not get_metadata_store(): it may open a pool, whose waits are longer.
    store = PostgresMetadataStore(_bounded_dsn(dsn), statement_timeout_ms=_STATEMENT_TIMEOUT_MS)
    with store.begin_tenant_context(tenant_id) as ctx:
        return sum(ctx.delete_run(run_id, tenant_id) for run_id in run_ids)


def _uuids(run_ids: Collection[str]) -> set[UUID]:
    """The ids the metadata store can hold: it registers a run under a UUID only."""
    found = set()
    for run_id in run_ids:
        try:
            found.add(UUID(run_id))
        except ValueError:
            continue
    return found


class ExternalStores:
    """The stores outside the local databases, for one pass of deletes.

    Use one for a whole batch, so that a store that is down is not waited for once
    per capsule. *actor* goes into the audit entry of removed metadata rows. Set
    *caller_deletes_metadata* when the caller removes its own tenant's rows: this
    must then not wait for the rows that the caller's open transaction has locked.
    """

    def __init__(self, *, actor: str = "system", caller_deletes_metadata: bool = False) -> None:
        self._actor = actor
        self._skip_metadata = caller_deletes_metadata
        self._failures: dict[str, int] = {}
        self._cleared: dict[str, list[str]] = {}

    def present(self) -> bool:
        """Whether there is a store to purge. Opens nothing."""
        return self._metadata_target() is not None or any(
            path.exists() for path in kuzu_lineage_paths()
        )

    def cleared(self, run_id: str) -> list[str]:
        """The stores :meth:`purge` cleared of *run_id*, for ``not_erased``."""
        return self._cleared.get(run_id, [])

    def purge(self, run_id: str, run_ids: Collection[str], *, all_ids: bool = True) -> None:
        """Remove the rows of *run_ids*, the ids the deleted *run_id* is known by.

        *all_ids* is False when the run may have another id, because its manifest does
        not say: no store then counts as cleared.

        Never raises. A store is cleared when it took the delete, and for the
        metadata store when it also had a row of the run: a wrong tenant, or a run
        registered under another id, looks the same as no row.
        """
        done = {
            KUZU_LINEAGE: self._try(KUZU_LINEAGE, lambda: self._purge_kuzu(run_ids)),
            POSTGRES_METADATA: self._try(
                POSTGRES_METADATA, lambda: self._purge_metadata(run_id, run_ids)
            ),
        }
        self._cleared[run_id] = [name for name, cleared in done.items() if cleared and all_ids]

    def _try(self, store: str, purge: Callable[[], bool]) -> bool:
        if self._failures.get(store, 0) >= _MAX_FAILURES:
            return False
        try:
            cleared = purge()
        except Exception as exc:  # noqa: BLE001 — not_erased names the store instead
            self._failures[store] = self._failures.get(store, 0) + 1
            # The type only: a driver's message can carry the DSN or the statement.
            log.warning("%s: the run was not removed (%s)", store, type(exc).__name__)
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

    def _purge_metadata(self, run_id: str, run_ids: Collection[str]) -> bool:
        target, ids = self._metadata_target(), _uuids(run_ids)
        if target is None or not ids:
            return False
        dsn, tenant_id = target
        if not _delete_metadata_rows(dsn, tenant_id, ids):
            return False
        from novafabric.server.capsule_delete import audit_index_event  # noqa: PLC0415

        audit_index_event(
            False,
            self._actor,
            run_id,
            {"tenant_id": str(tenant_id), "scope": "metadata_index", "via": "capsule_delete"},
        )
        return True

    def _purge_kuzu(self, run_ids: Collection[str]) -> bool:
        paths = kuzu_lineage_paths()
        found = [path for path in paths if path.exists()]
        for path in found:
            # In a worker process: a damaged native store must not end this one.
            IsolatedGraphQuery(idle_timeout=_KUZU_TIMEOUT_S).call(
                path.resolve(), "forget_lineage_runs", {"run_ids": sorted(run_ids)}
            )
        # A file that a setting names and that is not here may be on another host.
        return bool(found) and all(path in found for path in paths[1:])
