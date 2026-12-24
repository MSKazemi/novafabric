"""FastAPI cluster collector app for Evidence Fabric (cap-002, ADR-0066).

Provides:
  POST /capsule  — ingest capsule events via the accumulator backend
  GET  /health   — liveness probe (unauthenticated)

Auth
----
``NOVA_COLLECTOR_TOKEN`` set
    Every ``POST /capsule`` must carry the header ``X-Nova-Token: <value>``, from any
    address, loopback included. The comparison is constant-time.

``NOVA_COLLECTOR_TOKEN`` unset — **local mode**
    The collector serves only a caller that looks local: a loopback peer address, a
    ``localhost``/``127.0.0.1``/``[::1]`` ``Host`` header (DNS-rebinding defence), and
    no proxy header -- ``Forwarded``, ``X-Forwarded-*``, ``X-Real-IP`` or ``Via`` (a
    reverse proxy on this host would otherwise make every remote caller look like
    loopback). Anyone else gets ``403``. A warning is logged at startup.

    **Residual -- a header-less proxy.** A same-host reverse proxy that adds none of
    those headers is indistinguishable from a local caller: nginx's
    ``proxy_pass http://127.0.0.1:<port>`` connects from loopback, sends
    ``Host: 127.0.0.1:<port>`` and no ``X-Forwarded-*`` by default. No check the app
    can make sees the remote client behind it. So the rule is operational, and the
    startup warning says it: set ``NOVA_COLLECTOR_TOKEN`` whenever anything proxies
    to the collector. There is deliberately no "allow unauthenticated local" switch:
    defaulting it on is today's behaviour, defaulting it off would break the zero-setup
    local mode, and an operator who knows a proxy is there already has the stronger
    control -- a token, which turns local mode off entirely.

    Why not refuse to start instead: this module is an ASGI *factory*; whatever
    launches it (``uvicorn --factory``, gunicorn, a test client) owns the socket, so
    the factory cannot see the bind address. Checking each connection holds however
    the app is launched, and keeps the local, no-setup mode the project is built on
    (ADR-0184 draws the same line for ``nova server``: loopback may be convenient,
    anything reachable from the network must authenticate).

Tenant
------
The tenant is a property of the **authenticated principal**, never of the request.
A token authenticates one tenant: ``NOVA_COLLECTOR_TENANT`` (default ``"default"``).
Local mode is the same principal. A request body
``tenant_id``, or an event's ``tenant`` or ``tenant_id`` (an Event Envelope v1 has the
latter), that names a different tenant is refused with
``403`` rather than silently rewritten, so a misconfigured client fails loudly.
Serving several tenants means one collector (and one token) per tenant.

Request body
------------
``POST /capsule`` authenticates **before** it reads the body: a caller that fails the
check gets its ``401``/``403`` without the collector buffering or parsing what it
sent. The body is then read bounded, ``413`` past :data:`MAX_BODY_BYTES` (16 MiB, the
bound ``nova serve`` applies to OTLP ingest), and must be ``application/json`` (or
``application/*+json``): any other ``Content-Type`` is refused with ``422``, which is
what keeps a browser's cross-origin "simple" ``text/plain`` POST out of local mode.

Accumulator selection
---------------------
If ``NOVA_CLICKHOUSE_URL`` is set, a :class:`ClickHouseAccumulator` is used. When
``clickhouse-connect`` is not installed, the factory refuses to start with
:class:`ClickHouseNotInstalledError` (install hint included): it used to fall back to
an in-memory DuckDB and answer ``200``, so every event the operator meant for
ClickHouse was lost on restart. Only when no URL is configured is a
:class:`DuckDBAccumulator` backed by ``:memory:`` used.

Both write synchronously (a ClickHouse insert is a network round trip), so the route
runs the write in a worker thread, never on the event loop: a slow or unreachable
backend then delays that request, not ``GET /health`` and every other caller. The
writes still go one at a time, as they did on the loop, under one lock: an
accumulator is not assumed to be thread-safe (the ClickHouse one creates its client
and tables lazily, unlocked).
"""

from __future__ import annotations

import asyncio
import email.message
import ipaddress
import json
import logging
import os
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Final

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, FailFast, Field, ValidationError, field_validator

from novafabric._decode_error import without_document
from novafabric._token_env import read_token_env
from novafabric.evidence_fabric._event_fields import invalid_fields
from novafabric.evidence_fabric._ingest_tenant import deployment_tenant
from novafabric.serve.auth import PROXY_HEADERS, is_localhost_host, token_matches
from novafabric.serve.body_limits import read_body_capped
from novafabric.serve.validation_errors import install_bounded_validation_errors
from novafabric.server.schemas import request_body

logger = logging.getLogger(__name__)

TOKEN_ENV: Final[str] = "NOVA_COLLECTOR_TOKEN"
TOKEN_HEADER: Final[str] = "X-Nova-Token"

#: Largest ``POST /capsule`` body read, in bytes; ``413`` past it. The same 16 MiB
#: bound ``nova serve`` puts on OTLP ingest (``genai_ingest.MAX_OTLP_TRACES_BYTES``).
MAX_BODY_BYTES: Final[int] = 16 * 1024 * 1024


# ---------------------------------------------------------------------------
# Pydantic request model
# ---------------------------------------------------------------------------


#: The accumulators' token columns: DuckDB ``INTEGER`` (int32), ClickHouse ``Int64``.
_INT32_MAX: Final[int] = 2**31 - 1
_INT64_MAX: Final[int] = 2**63 - 1


class CapsuleEvent(BaseModel):
    """One event in a ``POST /capsule`` batch.

    Only the fields an accumulator writes into a typed column are declared, so a
    malformed one is refused with ``422`` here instead of raising inside the
    accumulator (a ``500``). Any other key is kept and passed through unchanged.
    ``model``/``tokens_in``/``tokens_out`` are the DuckDB columns, ``model_id``/
    ``tokens_total`` the ClickHouse ones; both accumulators read either spelling
    (:mod:`novafabric.evidence_fabric._event_fields`). An event may also be an Event
    Envelope v1, whose fields the route checks with the accumulators' own rules.
    ``tenant`` and ``tenant_id`` are checked against the principal by the route, not here.
    """

    model_config = ConfigDict(extra="allow")

    event_type: str = Field(min_length=1)
    run_id: str | None = None
    model: str | None = None
    model_id: str | None = None
    tool_name: str | None = None
    tokens_in: int = Field(default=0, ge=0, le=_INT32_MAX)
    tokens_out: int = Field(default=0, ge=0, le=_INT32_MAX)
    tokens_total: int | None = Field(default=None, ge=0, le=_INT64_MAX)

    @field_validator("run_id")
    @classmethod
    def _run_id_not_null(cls, value: str | None) -> str:
        # Absent means "use capsule_id"; an explicit null would reach a NOT NULL column.
        if value is None:
            raise ValueError("run_id must be a string when present")
        return value


class CapsuleIngestionRequest(BaseModel):
    """Request body for ``POST /capsule``.

    ``tenant_id`` is optional and, when present, only an assertion: it must equal
    the authenticated principal's tenant, which is what is stored. Each event is a
    :class:`CapsuleEvent`; one malformed event fails the whole batch with ``422``,
    which reports the first one.
    """

    capsule_id: str
    tenant_id: str | None = None
    events: Annotated[list[CapsuleEvent], FailFast()]


def _is_json_content_type(value: str | None) -> bool:
    """``application/json`` or ``application/*+json``, parameters ignored (FastAPI's rule)."""
    if not value:
        return False
    message = email.message.Message()
    message["content-type"] = value
    if message.get_content_maintype() != "application":
        return False
    subtype = message.get_content_subtype()
    return subtype == "json" or subtype.endswith("+json")


def _parse_ingestion_body(raw: bytes, content_type: str | None) -> CapsuleIngestionRequest:
    """Validate a ``POST /capsule`` body the way a bound FastAPI body parameter would.

    The route reads its body by hand, after authentication, so it cannot bind the
    model as a parameter (FastAPI reads and parses a bound body before it runs any
    dependency). The answers are FastAPI's own: ``422`` with ``loc`` under ``"body"``
    for a malformed body or a non-JSON ``Content-Type``, ``400`` for bytes that are
    not text.
    """
    if not raw:
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body",), "msg": "Field required", "input": None}]
        )
    data: Any = raw
    try:
        # Without a JSON Content-Type the bytes are not parsed, so they fail the
        # model below as "not an object" -- FastAPI's rule, and what keeps a
        # browser's cross-origin text/plain POST (no CORS preflight) out.
        if _is_json_content_type(content_type):
            data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RequestValidationError(
            [
                {
                    "type": "json_invalid",
                    "loc": ("body", exc.pos),
                    "msg": "JSON decode error",
                    "input": {},
                    "ctx": {"error": exc.msg},
                }
            ],
            body=exc.doc,
        ) from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="There was an error parsing the body",
        ) from without_document(exc)
    try:
        return CapsuleIngestionRequest.model_validate(data)
    except ValidationError as exc:
        errors = [
            {**err, "loc": ("body", *err["loc"])} for err in exc.errors(include_url=False)
        ]
        raise RequestValidationError(errors, body=data) from exc


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CollectorPrincipal:
    """Who a request was authenticated as, and therefore which tenant it writes to."""

    tenant: str
    #: ``"token"`` for a verified ``X-Nova-Token``; ``"local"`` for local mode.
    method: str


def _is_loopback_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_local_request(request: Request) -> bool:
    """True only for a caller provably on this machine (see the module docstring).

    Fails closed: no peer address, a non-loopback peer, a foreign ``Host`` header or
    any proxy header each make it ``False``.
    """
    client = request.client
    if client is None or not _is_loopback_address(client.host):
        return False
    if not is_localhost_host(request.headers.get("host")):
        return False
    return not any(h in request.headers for h in PROXY_HEADERS)


def _make_auth_dependency(
    token: str | None, tenant: str
) -> Callable[[Request], Awaitable[CollectorPrincipal]]:
    """Return the FastAPI dependency that authenticates a ``POST /capsule``."""

    async def _authenticate(request: Request) -> CollectorPrincipal:
        if token is None:
            if _is_local_request(request):
                return CollectorPrincipal(tenant=tenant, method="local")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"{TOKEN_ENV} is not set, so this collector serves loopback "
                    "callers only; set it to accept remote or proxied requests"
                ),
            )
        provided = request.headers.get(TOKEN_HEADER) or ""
        # Constant time (hmac.compare_digest over fixed-length digests): a plain
        # `!=` returns sooner the earlier the first wrong byte, which leaks the token.
        if not token_matches(provided, token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid or missing {TOKEN_HEADER}",
            )
        return CollectorPrincipal(tenant=tenant, method="token")

    return _authenticate


def _tenant_mismatch(principal: CollectorPrincipal, claimed: object) -> HTTPException:
    logger.warning(
        "collector_app: refused a request claiming tenant %r for principal tenant %r",
        claimed, principal.tenant,
    )
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="the request names a tenant other than the authenticated one",
    )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


class ClickHouseNotInstalledError(RuntimeError):
    """``NOVA_CLICKHOUSE_URL`` is set but ``clickhouse-connect`` cannot be imported."""


def _default_accumulator() -> Any:
    """Create the default accumulator based on environment.

    Raises:
        ClickHouseNotInstalledError: ``NOVA_CLICKHOUSE_URL`` is set but the
            ``clickhouse`` extra is not installed. The configured sink is an explicit
            operator choice, so the collector refuses to start rather than accept
            events into an in-memory store that loses them on restart.
    """
    clickhouse_url = os.environ.get("NOVA_CLICKHOUSE_URL")
    if clickhouse_url:
        try:
            from novafabric.evidence_fabric.clickhouse_accumulator import (
                ClickHouseAccumulator,
            )

            accumulator = ClickHouseAccumulator()
        except ImportError as exc:
            raise ClickHouseNotInstalledError(
                "NOVA_CLICKHOUSE_URL is set but clickhouse-connect is not installed, "
                "so the collector cannot write to ClickHouse. Install it with: "
                "pip install 'novafabric[clickhouse]' (or unset NOVA_CLICKHOUSE_URL "
                "to run with an in-memory DuckDB store that is lost on restart)."
            ) from exc
        logger.info("collector_app: using ClickHouseAccumulator (%s)", clickhouse_url)
        return accumulator

    from pathlib import Path

    from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator

    logger.info("collector_app: using DuckDBAccumulator (:memory:)")
    return DuckDBAccumulator(Path(":memory:"))


def create_collector_app(accumulator: Any = None) -> FastAPI:
    """Create and return the cluster collector FastAPI application.

    Reads ``NOVA_COLLECTOR_TOKEN`` and ``NOVA_COLLECTOR_TENANT`` once, here. Without a
    token the app runs in local mode (loopback callers only) and logs a warning.

    Args:
        accumulator: An accumulator instance with ``ingest_events`` /
                     ``ingest_capsule_events`` methods.  If ``None``, the
                     default accumulator is selected based on environment.

    Returns:
        A configured :class:`fastapi.FastAPI` instance.

    Raises:
        ClickHouseNotInstalledError: no ``accumulator`` was given,
            ``NOVA_CLICKHOUSE_URL`` is set, and ``clickhouse-connect`` is not installed.
    """
    if accumulator is None:
        accumulator = _default_accumulator()

    # Resolve the method name: prefer ingest_events (ClickHouse); fall back
    # to ingest_capsule_events (DuckDB).
    if hasattr(accumulator, "ingest_events"):
        _ingest = accumulator.ingest_events
    else:
        _ingest = accumulator.ingest_capsule_events

    # The write is blocking IO; it runs in a worker thread (see the module docstring),
    # one at a time, because an accumulator is not assumed to be thread-safe.
    ingest_lock = threading.Lock()

    def _ingest_one_at_a_time(events: list[dict[str, Any]]) -> Any:
        with ingest_lock:
            return _ingest(events)

    collector_token: str | None = read_token_env(TOKEN_ENV) or None
    tenant = deployment_tenant()
    if collector_token is None:
        logger.warning(
            "collector_app: %s is not set — running UNAUTHENTICATED in local mode. "
            "Only loopback callers (no proxy headers, localhost Host) are served; "
            "every other request gets 403. Set %s before exposing the collector "
            "on a network, and set %s whenever anything proxies to the collector: "
            "a reverse proxy on this host that adds no X-Forwarded-*/Via header "
            "(nginx proxy_pass defaults) makes every remote caller look local.",
            TOKEN_ENV, TOKEN_ENV, TOKEN_ENV,
            extra={"nova_event": "collector.unauthenticated_local_mode"},
        )
    auth_dep = _make_auth_dependency(collector_token, tenant)

    app = FastAPI(
        title="NovaFabric Cluster Collector",
        description=(
            "Evidence Fabric ingestion endpoint (cap-002, ADR-0066). "
            "Accepts capsule events and routes them to the configured accumulator."
        ),
        version="1.0.0",
    )
    install_bounded_validation_errors(app)

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok"}

    @app.post(
        "/capsule",
        openapi_extra=request_body(
            CapsuleIngestionRequest,
            description=f"A batch of capsule events, at most {MAX_BODY_BYTES} bytes.",
        ),
    )
    async def ingest_capsule(
        request: Request,
        principal: CollectorPrincipal = Depends(auth_dep),  # noqa: B008 — FastAPI idiom
    ) -> dict[str, Any]:
        """Ingest a batch of capsule events.

        The caller is authenticated first; only then is the body read, bounded by
        :data:`MAX_BODY_BYTES` (``413`` past it). Binding the body as a parameter
        would make FastAPI read and parse all of it before the auth dependency runs,
        so an unauthenticated caller could make the collector buffer any size.

        Each event is stamped with the authenticated principal's tenant, and with
        ``run_id = capsule_id`` unless it carries its own. A body ``tenant_id``, or an
        event ``tenant`` or ``tenant_id``, naming another tenant fails the whole batch
        with ``403``; nothing is ingested. A malformed event (no ``event_type``, a field of the
        wrong type, a token count out of range) fails it with ``422`` before any
        event is handled, so nothing is ingested then either.

        Returns:
            ``{"ok": True, "ingested": N}``
        """
        raw = await read_body_capped(request, MAX_BODY_BYTES)
        body = _parse_ingestion_body(raw, request.headers.get("content-type"))
        if body.tenant_id is not None and body.tenant_id != principal.tenant:
            raise _tenant_mismatch(principal, body.tenant_id)
        enriched = []
        for index, event in enumerate(body.events):
            # exclude_unset: an absent optional field stays absent, as the client sent it.
            enriched_ev = event.model_dump(exclude_unset=True)
            claimed = enriched_ev.get("tenant", principal.tenant)
            if claimed != principal.tenant:
                raise _tenant_mismatch(principal, claimed)
            # null is how an envelope says "no tenant"; "" says as little.
            claimed = enriched_ev.get("tenant_id") or principal.tenant
            if claimed != principal.tenant:
                raise _tenant_mismatch(principal, claimed)
            enriched_ev.setdefault("run_id", body.capsule_id)
            enriched_ev["tenant"] = principal.tenant
            if bad := invalid_fields(enriched_ev):
                raise RequestValidationError(
                    [
                        {
                            "type": "value_error",
                            "loc": ("body", "events", index, *name.split(".")),
                            "msg": "Value error, not a value this field can store",
                            "input": None,
                        }
                        for name in bad
                    ]
                )
            enriched.append(enriched_ev)

        # Off the event loop: a blocking insert here stalled every request, /health too.
        count = await asyncio.to_thread(_ingest_one_at_a_time, enriched)
        return {"ok": True, "ingested": count}

    return app
