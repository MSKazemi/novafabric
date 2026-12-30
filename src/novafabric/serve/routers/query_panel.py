"""Dashboard query panel — `POST /api/query` (ADR-0129 read surface, ADR-0183 pattern).

Wraps the Capsule Query DSL's own execution path
(:func:`novafabric.query.executor.run_query`) with **zero** new query
grammar: the request body's ``q`` is the same JSON/YAML query-object document
``nova query --query-file`` already accepts (``the private design/spec/capsule-query-dsl-v0.md``),
not a free-text SQL-like string — ADR-0129 defines no single unified query
string, only the closed ``select`` / ``where`` / ``group_by`` / time-window
clauses. Reusing :func:`novafabric.query.parser.validate_query_object` for
parsing means this panel is exactly as injection-safe and closed-allow-list
as the CLI: nothing here adds a new parsing surface.

Errors: a document that is not valid JSON/YAML, does not decode to an
object, or fails the allow-list (unknown clause/field/operator/function,
unknown engine) is a 422 with the parser's own message; any other ``ValueError``
is a 422 with a fixed text and an error reference. An index-build
failure (:class:`~novafabric.query.errors.QueryIndexError` — no readable
capsule directory) is a 500: it is an environment/data problem, not a bad
request. On a server with read limits, a query over more than one request may read is a
422 too, and one asked while the row index is still being filled a 503 with
``Retry-After`` and ``indexing: {done, total}``. A single
capsule that cannot be indexed is not a failure: it is left out and named in
``unusable_capsules``.

Read-only end to end (no writes, no subprocess); not audit-logged — running
a bounded local aggregate query is not a mutating or boundary-crossing
action (unlike, say, a compliance export).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel

from novafabric import _bounded_yaml
from novafabric._command_line import nova_command
from novafabric.query import (
    QueryExecutionError,
    QueryIndexError,
    QueryParseError,
    QueryPlan,
    UnknownQueryEngineError,
    run_query,
    validate_query_object,
)
from novafabric.query.model import Scope
from novafabric.serve import off_loop
from novafabric.serve.query_reads import QueryReads
from novafabric.serve.safe_errors import client_error_text

#: Router-level bound on returned rows, independent of the plan's own
#: ``limit`` (which a caller can raise up to ``MAX_LIMIT`` = 10_000). Keeps
#: the dashboard response bounded regardless of what the query asked for.
ROW_CAP = 5000


class QueryPanelRequest(BaseModel):
    """``{q, engine?}`` — ``q`` is a Capsule Query DSL document (JSON or YAML text)."""

    q: str
    engine: str | None = None


def _parse_query_document(text: str) -> dict[str, Any]:
    """Decode ``text`` as a JSON or YAML query-object document.

    Raises :class:`QueryParseError` uniformly (blank text, invalid syntax,
    or a non-object document) so the caller only needs one except clause.
    """
    stripped = text.strip()
    if not stripped:
        raise QueryParseError("query body 'q' must not be empty")
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        try:
            obj = _bounded_yaml.safe_load(stripped)
        except yaml.YAMLError as exc:
            raise QueryParseError("'q' is not valid JSON/YAML") from exc
    if not isinstance(obj, dict):
        raise QueryParseError("'q' must decode to a single JSON/YAML object")
    return obj


def _planned(text: str) -> tuple[QueryPlan, str]:
    """The plan of the query document ``text``, and its `nova query` command.

    Everything here grows with the document, so the route runs it off the event loop.
    """
    plan = validate_query_object(_parse_query_document(text))
    return plan, _cli_equivalent(plan)


def _cli_equivalent(plan: QueryPlan) -> str:
    """Reconstruct the `nova query` invocation that would produce this plan."""
    where = " AND ".join(p.normalized() for p in plan.where)
    order = f"{plan.order_by.by} {plan.order_by.direction}" if plan.order_by.by else None
    return nova_command(
        "nova query",
        options=[
            ("--select", ", ".join(a.normalized() for a in plan.selects)),
            ("--where", where) if where else None,
            ("--group-by", ",".join(plan.group_by)) if plan.group_by else None,
            ("--scope", plan.scope.value) if plan.scope is not Scope.NODE else None,
            ("--since", plan.since) if plan.since is not None else None,
            ("--until", plan.until) if plan.until is not None else None,
            ("--limit", str(plan.limit)),
            ("--order-by", order) if order else None,
        ],
    )


def capped_answer(result: dict[str, Any], limit: int) -> dict[str, Any]:
    """*result* with at most :data:`ROW_CAP` rows, and why it is not whole when it is not.

    *limit* is the row limit of the query itself.
    """
    rows = result["rows"]
    reasons = []
    if result["truncated"] and len(rows) >= limit:
        reasons.append(
            f"the query returns at most {limit:,} rows (its `limit`) and more groups match: "
            "raise `limit`, or add a filter"
        )
    if (result.get("tree_scope") or {}).get("expansion_truncated"):
        reasons.append(
            "the scope takes in more runs than one query follows: add a filter, or use the "
            "scope `node`"
        )
    if len(rows) > ROW_CAP:
        reasons.append(
            f"the dashboard shows at most {ROW_CAP:,} rows: add a filter, or run the query with "
            "`nova query`"
        )
    capped = rows[:ROW_CAP]
    return {
        **result,
        "rows": capped,
        "row_count": len(capped),
        "truncated": bool(result["truncated"]) or len(rows) > ROW_CAP,
        **({"truncated_reasons": reasons} if reasons else {}),
    }


def build_query_panel_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    reads: QueryReads,
) -> APIRouter:
    """Build the query-panel router.

    ``capsule_dir`` anchors the local scan :func:`run_query` performs — the
    same directory every other ``serve`` read endpoint uses.
    """
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["query"])

    @router.post("/api/query")
    async def run_query_endpoint(
        request: Request, body: QueryPanelRequest = Body(...)
    ) -> dict[str, Any]:
        try:
            async with off_loop.QUERY_DOCUMENTS:
                plan, cli_equivalent = await off_loop.in_thread(_planned, body.q)
        except QueryParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            result = await reads.run(
                request,
                lambda limits: run_query(
                    plan, capsule_dir, engine=body.engine, limits=limits, note_scores=True
                ),
            )
        except (QueryParseError, QueryExecutionError, UnknownQueryEngineError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            # Not a sentence written for the caller: it can come from Python or a library
            # and name a file of the server.
            raise HTTPException(
                status_code=422,
                detail=client_error_text(
                    exc, where="POST /api/query", message="the query could not be run"
                ),
            ) from exc
        except QueryIndexError as exc:
            # The index error names capsule paths and OSError text: logged
            # under a reference, never returned.
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="indexing the capsule store"),
            ) from exc

        return {**capped_answer(result, plan.limit), "cli_equivalent": cli_equivalent}

    return router
