"""Maintenance safe-mutation routes (ADR-0201 P8, ADR-0183 router pattern).

Confirm-gated, **idempotent, lossless** recompute actions for the dashboard's
safe-mutations surface. Lands as an APIRouter module (not an inline serve/app
route) per the ADR-0183 route freeze.

- ``POST /api/admin/reindex-runs`` — rebuild the ``runs_cache`` index from the
  capsule filesystem. The cache is always regenerable from capsules, so this is
  a full INSERT-OR-REPLACE rebuild that never deletes a capsule or a row that
  still has a capsule; re-running is a no-op on the data.
  Optional ``prune: true`` additionally drops rows whose capsule directory no
  longer exists — dangling index entries the additive rebuild cannot clear,
  which otherwise list in the dashboard and 404 on every drill-in. A capsule
  is never touched; only the derived index row is removed.

Topology re-seed and KG rebuild (the other two P8-P10 actions) already have
their own idempotent endpoints; only the runs reindex was missing one.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from novafabric.serve import off_loop
from novafabric.serve.body_types import require_types
from novafabric.serve.mutation_audit import mutation_recorder, named


def build_maintenance_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    db_path: Path | None,
) -> APIRouter:
    """Build the maintenance safe-mutation router."""
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["maintenance"])

    record_call = mutation_recorder(verify_token)

    @router.post("/api/admin/reindex-runs")
    @record_call(
        "reindex_runs",
        lambda call: (named(call.get("body"), "prune"), ["nova", "ingest-capsule", "--all"]),
        confirmed=True,
        keep=("reindexed", "pruned"),
    )
    @off_loop.writes_registry
    async def reindex_runs(body: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        if body.get("confirmed") is not True:
            raise HTTPException(status_code=400, detail="reindex requires confirmed=true")
        require_types(body, booleans=("prune",))
        if db_path is None:
            return {"ok": False, "error": "no database configured"}
        from novafabric.registry.runs_cache import (
            count_cached_runs,
            ensure_runs_cache,
            index_runs,
            prune_orphaned_runs,
        )
        from novafabric.registry.store import get_connection, init_schema

        # Opt-in orphan pruning: a rebuild is additive, so rows whose capsule
        # directory has disappeared survive forever and 404 on every drill-in.
        # Off by default — deleting index rows is the caller's decision.
        prune = bool(body.get("prune"))

        def rebuild() -> tuple[Any, int, int]:
            conn = get_connection(db_path)
            try:
                init_schema(conn)
                ensure_runs_cache(conn)
                result = index_runs(capsule_dir, conn, incremental=False)
                pruned = prune_orphaned_runs(conn) if prune else 0
                return result, pruned, count_cached_runs(conn)
            finally:
                conn.close()

        # In a thread: indexing parses every capsule manifest.
        result, pruned, total = await off_loop.in_thread(rebuild)
        # conflicts: capsules skipped because another capsule holds their
        # run_id (named in the server log, never in this response).
        return {
            "ok": True,
            "reindexed": result.inserted,
            "conflicts": result.conflicts,
            "pruned": pruned,
            "total": total,
        }

    return router
