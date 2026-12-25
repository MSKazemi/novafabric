"""Dashboard filter bar over HTTP — ADR-0232 D1/D3, ADR-0233 scope, ADR-0234 D2.

Three read-only routes give the dashboard's Runs view the filter grammar that
already ships in :mod:`novafabric.query.filterbar`:

- ``GET /api/filter/parse``   — compile a bar string; 422 names the vocabulary.
- ``GET /api/filter/suggest`` — observed values for one dimension (D3), bounded,
  with ``truncated`` so a partial list never reads as the whole one.
- ``GET /api/filter/runs``    — the runs a bar string selects, widened to an
  ADR-0233 scope, newest first, bounded.

**No new grammar and no new query surface.** Parsing is
:func:`~novafabric.query.filterbar.parse_filter_bar`, which delegates every
predicate to the DSL's own parser; selection is
:func:`~novafabric.query.executor.select_run_ids`, which uses the same index,
predicates and scope expansion as ``nova query``. Every response carries the
``nova query`` invocation that reproduces it, so the bar is a typing convenience
the CLI can always check — never a second, unreviewed query language.

Honest degradation (ADR-0234 D2): a truncated selection, a scope expansion that
hit its bound, a tree that is still filling, or a capsule that could not be
indexed (``unusable_capsules``) is **reported**, never silently rendered as the
complete answer.

A capsule store the index cannot read is a 500 whose detail names the operation
and a log reference only (:func:`novafabric.serve.safe_errors.client_error_text`):
the index error's own text carries absolute capsule paths and ``OSError`` text,
which go to the ``nova serve`` log, never into a response.

Read-only end to end (no writes, no subprocess); guarded by the router-level
auth dependency and classified ``read`` in :data:`novafabric.serve.authz.ROUTE_SCOPES`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from pydantic.json_schema import SkipJsonSchema

from novafabric._command_line import nova_command
from novafabric.query import (
    MAX_SUGGESTIONS,
    QueryExecutionError,
    QueryIndexError,
    QueryParseError,
    observed_values,
    parse_filter_bar,
    select_run_ids,
)
from novafabric.query.cache import CapsuleScan, ScanLimits
from novafabric.query.executor import resolve_time_window
from novafabric.query.indexer import CallRow, ScoreRow, unusable_field
from novafabric.query.model import DIMENSIONS, Predicate, Scope
from novafabric.serve.capsule_loader import run_summaries_for
from novafabric.serve.query_reads import QueryReads
from novafabric.serve.safe_errors import client_error_text
from novafabric.serve.seal_listing import SealListing
from novafabric.serve.shown_paths import full_paths, shown_fields

#: Hard cap on runs returned by one ``/api/filter/runs`` call (ADR-0199 bound).
MAX_FILTER_RUNS = 200

#: ADR-0232 D3 requires a time window on suggestions; this is the default one.
DEFAULT_SUGGEST_WINDOW = "30d"

#: Upper bound on the raw filter text — a filter bar, not a document.
MAX_FILTER_CHARS = 2000


class FilterParseResponse(BaseModel):
    filter: str
    predicates: list[str]
    where: str
    cli_equivalent: str


class UnusableCapsules(BaseModel):
    """Capsules that could not be indexed, from :func:`unusable_field`."""

    total: int
    #: The first ones only.
    capsule_ids: list[str]


# These models are declared, not bound, so they cannot filter an answer. The
# dashboard's types are generated from them (``scripts/gen_dashboard_types.py``).
# An optional field is left out when it does not apply, never sent as null.
class FilterSuggestResponse(BaseModel):
    dimension: str
    values: list[str]
    truncated: bool
    since: str
    until: str
    #: Why whole runs were left out. Sent only then.
    incomplete_reasons: list[str] | SkipJsonSchema[None] = None
    unusable_capsules: UnusableCapsules | SkipJsonSchema[None] = None


class FilterRunsResponse(BaseModel):
    filter: str
    scope: Scope
    where: str
    cli_equivalent: str
    matched: int
    truncated: bool
    complete: bool
    incomplete_reasons: list[str]
    since: str
    until: str
    #: Run summaries, as ``GET /api/runs`` lists them.
    items: list[dict[str, Any]]
    unusable_capsules: UnusableCapsules | SkipJsonSchema[None] = None


def _where(predicates: tuple[Predicate, ...]) -> str:
    return " AND ".join(p.normalized() for p in predicates)


def cli_equivalent(
    predicates: tuple[Predicate, ...],
    *,
    scope: Scope = Scope.NODE,
    since: str | None = None,
    until: str | None = None,
) -> str:
    """The ``nova query`` invocation over the same predicates, scope and window.

    It counts matching *rows* (model calls, or one synthetic row per call-less
    capsule) rather than listing runs — the DSL has no run projection — so it
    is the check that the bar's predicates mean what the CLI's mean.
    """
    return nova_command(
        "nova query",
        options=[
            ("--select", "count()"),
            ("--where", _where(predicates)) if predicates else None,
            ("--scope", scope.value) if scope is not Scope.NODE else None,
            ("--since", since) if since else None,
            ("--until", until) if until else None,
        ],
    )


def _parse_or_422(text: str) -> tuple[Predicate, ...]:
    if len(text) > MAX_FILTER_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"filter is longer than {MAX_FILTER_CHARS} characters",
        )
    try:
        return parse_filter_bar(text)
    except QueryParseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _scope_or_422(value: str) -> Scope:
    try:
        return Scope(value)
    except ValueError as exc:
        allowed = ", ".join(s.value for s in Scope)
        raise HTTPException(
            status_code=422, detail=f"unknown scope {value!r}; allowed: {allowed}"
        ) from exc


def build_filter_bar_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    seal_listing: SealListing,
    reads: QueryReads,
) -> APIRouter:
    """Build the filter-bar router; ``capsule_dir`` is the store every read uses."""
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["filter"])

    @router.get(
        "/api/filter/parse",
        operation_id="dashboardParseFilter",
        responses={200: {"model": FilterParseResponse}},
        response_model=None,
    )
    async def parse_filter(
        f: str = Query(default="", description="Filter-bar text, e.g. status:error -model:gpt-4"),
    ) -> dict[str, Any]:
        predicates = _parse_or_422(f)
        return {
            "filter": f,
            "predicates": [p.normalized() for p in predicates],
            "where": _where(predicates),
            "cli_equivalent": cli_equivalent(predicates),
        }

    @router.get(
        "/api/filter/suggest",
        operation_id="dashboardSuggestFilterValues",
        responses={200: {"model": FilterSuggestResponse}},
        response_model=None,
    )
    async def suggest_values(
        request: Request,
        dimension: str = Query(description="One of the DSL's filterable dimensions"),
        since: str = Query(default=DEFAULT_SUGGEST_WINDOW),
        until: str | None = Query(default=None),
        limit: int = Query(default=MAX_SUGGESTIONS, ge=1, le=MAX_SUGGESTIONS),
    ) -> dict[str, Any]:
        if dimension not in DIMENSIONS:
            raise HTTPException(
                status_code=422,
                detail=f"unknown dimension {dimension!r}; allowed: {', '.join(DIMENSIONS)}",
            )
        try:
            since_epoch, until_epoch, since_iso, until_iso = resolve_time_window(
                since, until, datetime.now(timezone.utc)
            )
        except QueryParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        def _scan(limits: ScanLimits | None) -> dict[str, Any]:
            if not capsule_dir.is_dir():
                return {"dimension": dimension, "values": [], "truncated": False}
            scan = CapsuleScan(
                capsule_dir, limits=limits, since_epoch=since_epoch, newest_first=True
            )
            capsules = iter(scan)
            in_window = (
                r
                for calls, scores in capsules
                for r in cast(tuple[CallRow | ScoreRow, ...], (*calls, *scores))
                if (since_epoch is None or r.created_at >= since_epoch)
                and r.created_at <= until_epoch
            )
            found = observed_values(dimension, in_window, limit=limit).as_dict()
            for _ in capsules:  # to the end, for the unusable ones after the last value
                pass
            return {
                **found,
                "truncated": found["truncated"] or bool(scan.left_out),
                **({"incomplete_reasons": scan.left_out} if scan.left_out else {}),
                **unusable_field([u.capsule_id for u in scan.unusable]),
            }

        try:
            result = await reads.run(request, _scan)
        except QueryIndexError as exc:
            # The index error names absolute capsule paths and OSError text:
            # logged under a reference, never returned.
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="indexing the capsule store"),
            ) from exc
        return {**result, "since": since_iso, "until": until_iso}

    @router.get(
        "/api/filter/runs",
        operation_id="dashboardFilterRuns",
        responses={200: {"model": FilterRunsResponse}},
        response_model=None,
    )
    async def filter_runs(
        request: Request,
        f: str = Query(default="", description="Filter-bar text"),
        scope: str = Query(default="node", description="ADR-0233 scope: node | root | tree"),
        since: str | None = Query(default=None),
        until: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=MAX_FILTER_RUNS),
    ) -> dict[str, Any]:
        predicates = _parse_or_422(f)
        scope_value = _scope_or_422(scope)

        def _select(limits: ScanLimits | None) -> dict[str, Any]:
            base = {
                "filter": f,
                "scope": scope_value.value,
                "where": _where(predicates),
                "cli_equivalent": cli_equivalent(
                    predicates, scope=scope_value, since=since, until=until
                ),
            }
            if not capsule_dir.is_dir():
                _, _, since_iso, until_iso = resolve_time_window(
                    since, until, datetime.now(timezone.utc)
                )
                return {
                    **base, "matched": 0, "truncated": False, "complete": True,
                    "incomplete_reasons": [], "since": since_iso, "until": until_iso,
                    "items": [],
                }
            selection = select_run_ids(
                predicates, capsule_dir, scope=scope_value,
                since=since, until=until, limit=limit, limits=limits,
            )
            items = seal_listing.flag(
                run_summaries_for(capsule_dir, list(selection.run_ids))
            )
            reasons = list(selection.incomplete_reasons)
            if len(items) < len(selection.run_ids):
                reasons.append(
                    f"{len(selection.run_ids) - len(items)} selected run(s) have no "
                    "readable capsule manifest and are not listed"
                )
            return {
                **base,
                "matched": selection.matched,
                "truncated": selection.truncated,
                "complete": not (reasons or selection.truncated or selection.unusable),
                "incomplete_reasons": reasons,
                "since": selection.since_iso,
                "until": selection.until_iso,
                "items": items,
                **unusable_field(selection.unusable),
            }

        try:
            found = await reads.run(request, _select)
        except (QueryParseError, QueryExecutionError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except QueryIndexError as exc:
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="indexing the capsule store"),
            ) from exc
        full = full_paths(request)
        rows = [shown_fields(row, "capsule_path", full=full) for row in found["items"]]
        return {**found, "items": rows}

    return router
