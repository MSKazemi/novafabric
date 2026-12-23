"""Stateless federation coordinator — fan-out across shard sites (C-4)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from typing import Any, AsyncIterator, Callable, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from novafabric.lineage.federation.shard_query import MAX_QUERY_DEPTH
from novafabric.lineage.federation.summary import (
    SiteSummaryEntry,
    SummaryCache,
    build_summary_router,
)
from novafabric.proxy._url import redacted_url

log = logging.getLogger(__name__)

_SHARD_TIMEOUT = 5.0  # seconds per site

#: Upper bound on the configured site list and on a request's subset of it.
MAX_SITES = 64


class FederationRequest(BaseModel):
    query_type: Literal["provenance", "blast_radius", "replay_chain"]
    root_run_id: str
    #: Same bound as the shard and ``/api/lineage``: a traversal walks paths, not
    #: nodes, so an unbounded depth is an unbounded query on every site.
    max_depth: int = Field(default=5, ge=1, le=MAX_QUERY_DEPTH)
    #: Optional subset of the CONFIGURED sites to query (default: all of them). A URL
    #: the operator did not configure is refused: the request never names a host the
    #: coordinator will POST to (review replay-lineage-registry-19).
    sites: list[str] | None = Field(default=None, max_length=MAX_SITES)


class FederationResponse(BaseModel):
    rows: list[dict[str, Any]]
    partial: bool = False
    site_count: int
    dedup_count: int


def _normalise_site(url: str) -> str:
    return url.rstrip("/")


def _validated_sites(sites: Sequence[str]) -> list[str]:
    if len(sites) > MAX_SITES:
        raise ValueError(
            f"at most {MAX_SITES} federation sites may be configured, got {len(sites)}"
        )
    out: list[str] = []
    for url in sites:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            shown = redacted_url(url)
            raise ValueError(f"federation site must be an absolute http(s) URL, got {shown!r}")
        normalised = _normalise_site(url)
        if normalised not in out:
            out.append(normalised)
    return out


def create_coordinator_app(
    site_id: str,
    summary_fetch_fn: Callable[[], list[SiteSummaryEntry]] | None = None,
    summary_refresh_interval: float = 60.0,
    sites: Sequence[str] = (),
) -> FastAPI:
    """Return a FastAPI app hosting the federation coordinator.

    ``sites`` are the shard sites the coordinator may fan out to: operator
    configuration, never request input. A request may only narrow them.
    """
    configured = _validated_sites(sites)
    fetch_fn = summary_fetch_fn or (lambda: [])
    cache = SummaryCache(fetch_fn=fetch_fn, refresh_interval=summary_refresh_interval)

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        cache.start()
        try:
            yield
        finally:
            cache.stop()

    app = FastAPI(title="NovaFabric Federation Coordinator", lifespan=_lifespan)
    app.include_router(_build_coordinator_router(site_id=site_id, sites=configured))
    app.include_router(build_summary_router(cache))
    return app


def _build_coordinator_router(site_id: str, sites: list[str]) -> APIRouter:
    router = APIRouter()

    @router.post("/federation/query", response_model=FederationResponse)
    async def federation_query(req: FederationRequest) -> FederationResponse:
        """Fan out to the configured shard sites and return merged, deduplicated NodeRows."""
        if req.sites is None:
            targets = list(sites)
        else:
            targets = [_normalise_site(u) for u in req.sites]
            unknown = [u for u in targets if u not in sites]
            if unknown:
                raise HTTPException(
                    status_code=422,
                    detail=f"not configured federation site(s): {sorted(set(unknown))}",
                )
        all_rows, partial = await _fan_out(req, targets)
        pre_dedup = len(all_rows)
        deduped = _dedup_rows(all_rows)
        return FederationResponse(
            rows=deduped,
            partial=partial,
            site_count=len(targets),
            dedup_count=pre_dedup - len(deduped),
        )

    return router


async def _fan_out(
    req: FederationRequest,
    targets: list[str],
) -> tuple[list[dict[str, Any]], bool]:
    """POST to each shard and collect NodeRow lists; mark partial on any failure."""
    shard_payload: dict[str, Any] = {
        "query_type": req.query_type,
        "root_run_id": req.root_run_id,
        "max_depth": req.max_depth,
        "site_id": "coordinator",
    }

    async def _query_one(
        site_url: str,
    ) -> tuple[list[dict[str, Any]], bool]:
        shown = redacted_url(site_url)  # a site URL may hold a password
        try:
            url = f"{site_url.rstrip('/')}/lineage/shard-local-query"
            async with httpx.AsyncClient(timeout=_SHARD_TIMEOUT) as client:
                _trace_site(shown)
                resp = await client.post(url, json=shard_payload)
                if not resp.is_success:
                    # A 4xx (auth, missing route, refused body) or an unfollowed
                    # redirect is a site that did not answer, not one with no rows.
                    log.warning("Site %s returned %d", shown, resp.status_code)
                    return [], True
                return _shard_answer(shown, resp.json())
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Site %s unreachable or returned error: %s", shown, type(exc).__name__
            )
            return [], True

    results = await asyncio.gather(*[_query_one(s) for s in targets])

    all_rows: list[dict[str, Any]] = []
    partial = False
    for rows, site_partial in results:
        all_rows.extend(rows)
        if site_partial:
            partial = True

    return all_rows, partial


def _shard_answer(site_url: str, data: Any) -> tuple[list[dict[str, Any]], bool]:
    """``(rows, partial)`` from a shard's 2xx body; anything malformed is partial.

    A body with no ``rows`` list, a row that is not an object with a ``node_id``
    (the key rows are merged on), or no boolean
    ``partial`` is not a shard answer, so the site's rows are unknown. Reading it
    as an empty answer would report "no impact" for a site never heard from.
    """
    if not isinstance(data, dict):
        log.warning("Site %s answered with a non-object body", site_url)
        return [], True
    rows = data.get("rows")
    site_partial = data.get("partial")
    if (
        not isinstance(rows, list)
        or not all(
            isinstance(row, dict)
            and isinstance(row.get("node_id"), str)
            and row["node_id"]
            for row in rows
        )
        or not isinstance(site_partial, bool)
    ):
        log.warning("Site %s answered without a well-formed rows/partial body", site_url)
        return [], True
    return rows, site_partial


def _dedup_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dedup rows on node_id; first occurrence wins."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = str(row.get("node_id", ""))
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


def _trace_site(site_url: str) -> None:
    """Add an OTel span for the site query if opentelemetry is available."""
    try:
        from opentelemetry import trace  # noqa: PLC0415

        tracer = trace.get_tracer("novafabric.lineage.federation")
        span = tracer.start_span(f"federation.query_site:{site_url}")
        span.end()
    except Exception:  # noqa: BLE001
        pass
