"""FastAPI app factory for the NovaFabric multi-user REST API.

ADR-0017: REST over HTTP/1.1, /v0/ prefix, cursor pagination, error envelope.
ADR-0029: Config from YAML + env-var overrides, secrets never in YAML.

Usage:
    from novafabric.server.app import create_app
    from novafabric.server.config import load_config
    app = create_app(load_config())
"""

from __future__ import annotations

import asyncio
import importlib.metadata as importlib_metadata
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

from fastapi import Depends, FastAPI

from novafabric._paths import default_capsule_dir
from novafabric.retention.deferred_scrub import DeferredScrub
from novafabric.retention.holds import HoldLocations
from novafabric.serve.csp import NO_SCRIPT_POLICY
from novafabric.serve.off_loop import ManifestReadsBusy
from novafabric.serve.response_headers import install_security_headers
from novafabric.serve.routers.api_docs import build_api_docs_router
from novafabric.serve.stream_auth import recheck_seconds
from novafabric.serve.stream_guard import StreamGuard
from novafabric.serve.validation_errors import install_bounded_validation_errors
from novafabric.server.admission import install_server_admission
from novafabric.server.auth import (
    RegistryUnavailableError,
    _Unauthenticated,
    registry_unavailable_handler,
    unauthenticated_handler,
)
from novafabric.server.browser_guard import BrowserGuardMiddleware, listed_hosts
from novafabric.server.capsule_store import (
    CapsuleStoreBusyError,
    CapsuleStoreIntegrityError,
    CapsuleStoreUnavailableError,
    CapsuleUnreadableError,
)
from novafabric.server.config import (
    ServerConfig,
    check_capsule_store_compatibility,
    check_postgres_dsn,
)
from novafabric.server.deps import require_local_capsules
from novafabric.server.errors import (
    UnsupportedWithObjectStoreError,
    capsule_integrity_handler,
    capsule_store_busy_handler,
    capsule_store_unavailable_handler,
    capsule_unreadable_handler,
    register_handlers,
    unsupported_with_object_store_handler,
)
from novafabric.server.observability import install_server_observability
from novafabric.server.openapi_document import install_openapi_document
from novafabric.server.quotas import install_quota_enforcement
from novafabric.server.rate_limit import install_rate_limiting
from novafabric.server.rbac import _Forbidden, forbidden_handler
from novafabric.server.routes.admin import router as admin_router
from novafabric.server.routes.api_keys import router as api_keys_router
from novafabric.server.routes.assets import router as assets_router
from novafabric.server.routes.auth import router as auth_router
from novafabric.server.routes.capsules import router as capsules_router
from novafabric.server.routes.evidence import router as evidence_router
from novafabric.server.routes.lineage import router as lineage_router
from novafabric.server.routes.orgs import router as orgs_router
from novafabric.server.routes.replays import ReplaysBusyError
from novafabric.server.routes.replays import router as replays_router
from novafabric.server.routes.roles import router as roles_router
from novafabric.server.routes.saml import router as saml_router
from novafabric.server.routes.scim import (
    _ScimError,
    scim_error_handler,
)
from novafabric.server.routes.scim import (
    router as scim_router,
)
from novafabric.server.routes.seal import router as seal_router
from novafabric.server.routes.service_accounts import router as service_accounts_router
from novafabric.server.routes.suggestions import router as suggestions_router
from novafabric.server.routes.usage import router as usage_router
from novafabric.server.routes.webhooks import router as webhooks_router
from novafabric.server.routes.workspaces import router as workspaces_router
from novafabric.server.run_hold import install_run_holds
from novafabric.server.stream_recheck import recheck_streams_on_write

logger = logging.getLogger(__name__)


def _get_version() -> str:
    try:
        return importlib_metadata.version("novafabric")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def _install_usage_metering(app: FastAPI, config: ServerConfig) -> None:
    """Install the ADR-0208 ``api_requests`` accumulator middleware.

    Inert (no middleware object exists at all) unless
    ``server.rate_limits.enabled`` AND ``server.usage.metering_enabled`` —
    with the feature off, upgrading changes zero behavior (ADR-0179
    discipline). The hot path never writes the database: requests bump a
    bounded in-process map; a flush writes at most one ledger row per
    workspace per ``usage.flush_interval_s`` (spec §api_requests). Workspace
    attribution per request rides a small bounded TTL cache so the map feed
    is O(1) between membership changes (deliberate coarseness, documented).
    """
    import time
    from collections import OrderedDict
    from pathlib import Path

    from fastapi import Request

    from novafabric.server.usage import (
        ApiRequestAccumulator,
        metering_active,
        resolve_attribution,
    )

    if not metering_active(config):
        return

    db_path = Path(config.db_path) if config.db_path else None
    accumulator = ApiRequestAccumulator(
        max_entries=config.usage.accumulator_max_entries,
        flush_interval_s=config.usage.flush_interval_s,
        rollup_retention_months=config.usage.rollup_retention_months,
        ledger_retention_months=config.usage.ledger_retention_months,
    )
    app.state.usage_accumulator = accumulator

    attribution_cache: OrderedDict[tuple[str, str | None], tuple[float, str]] = (
        OrderedDict()
    )
    cache_ttl = 30.0
    cache_max = 10_000

    def _workspace_for(auth: object) -> str:
        key = (
            str(getattr(auth, "subject", "")),
            getattr(auth, "workspace", None),
        )
        now = time.monotonic()
        hit = attribution_cache.get(key)
        if hit is not None and now < hit[0]:
            return hit[1]
        workspace = resolve_attribution(auth, db_path).workspace  # type: ignore[arg-type]
        attribution_cache[key] = (now + cache_ttl, workspace)
        attribution_cache.move_to_end(key)
        while len(attribution_cache) > cache_max:
            attribution_cache.popitem(last=False)
        return workspace

    @app.middleware("http")
    async def _usage_accounting_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        try:
            auth = getattr(request.state, "auth", None)
            if auth is not None:
                accumulator.add(_workspace_for(auth))
                if accumulator.due():
                    accumulator.flush(db_path)
        except Exception:  # noqa: BLE001 — metering never breaks a request
            logger.warning("usage api_requests accounting failed", exc_info=True)
        return response


def create_app(config: ServerConfig) -> FastAPI:
    """Build and return the FastAPI application.

    Pure factory: no side effects beyond constructing the app object.
    The config is attached to ``app.state.config`` so dependency providers
    can retrieve it via ``request.app.state.config``.

    Raises :class:`~novafabric.server.config.MissingPostgresDsnError` for the
    postgres backend without a DSN.
    """
    check_postgres_dsn(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        # Startup: initialise SQLite schema eagerly so the first request is fast.
        from pathlib import Path

        from novafabric.registry.hold import registry_held_open
        from novafabric.registry.store import (
            get_connection,
            get_db_path,
            init_schema,
        )

        db_path = Path(config.db_path) if config.db_path else get_db_path()

        # ADR-0211 D3 (experimental): fail-closed schema-skew guard — BEFORE
        # init_schema() and the org bootstrap, so a refused server mutates
        # nothing. `behind`/`ahead_or_foreign` raise SchemaSkewError unless
        # NOVAFABRIC_ALLOW_SCHEMA_SKEW=1 downgrades to a structured warning;
        # `unstamped`/`unknown` warn and start (honesty rule, never refuse
        # on ignorance).
        from novafabric.server.schema_skew import enforce_schema_skew_guard

        enforce_schema_skew_guard(
            backend=config.backend,
            target=config.postgres_dsn if config.backend == "postgres" else db_path,
        )

        conn = get_connection(db_path)
        try:
            init_schema(conn)
        finally:
            conn.close()

        # Users an older server deleted over SCIM left no tombstone: write the missing ones
        # from the audit trail, so their offline tokens and API keys stop working. Idempotent;
        # a store error stops the start rather than leave the gap open.
        from novafabric.server import scim_store

        _backfilled = scim_store.backfill_tombstones(db_path=db_path)
        if _backfilled:
            logger.warning(
                "blocked %d SCIM user(s) deleted before tombstones existed", _backfilled
            )

        # B9: reclaim ingest spool files stranded by a crash. A spool is owned
        # by its request and removed on every exit path, but a kill between
        # creation and cleanup left it forever — one was measured surviving 52
        # minutes and a full restart on a busy hub. Anything older than this
        # process cannot have a live owner. Fail-open: never blocks startup.
        import time as _time

        from novafabric.server.ingest import SPOOL_DIR_NAME, reap_orphaned_spools

        try:
            _reaped = reap_orphaned_spools(
                default_capsule_dir() / SPOOL_DIR_NAME, started_at=_time.time()
            )
            if _reaped:
                logger.info("reclaimed %d orphaned ingest temporaries", _reaped)
        except Exception:  # noqa: BLE001 — reclamation must never break startup
            logger.warning("ingest spool reclamation failed", exc_info=True)
        # Capsules left in the other mode's store (the dashboard's /data/capsules
        # beside NOVAFABRIC_HOME) are not served here: say so, move nothing.
        from novafabric._capsule_dir_mismatch import warn_on_capsule_dir_mismatch

        warn_on_capsule_dir_mismatch(logger)
        # ADR-0178 (experimental): idempotent default org/workspace bootstrap —
        # existing single-team deployments land in a default hierarchy with no
        # operator action. Registry-tier scoping only; no tenant_id/RLS change.
        from novafabric.server import workspace_store

        workspace_store.ensure_default(db_path=db_path)

        # ADR-0208 (experimental): a quota.workspaces block naming a
        # workspace that does not exist is refused at startup with a clear
        # error (spec §Quota enforcement) — only checked when the feature is
        # active, so disabled deployments see zero behavior change. Runs
        # AFTER ensure_default so budgets on the default workspace validate.
        rl = config.rate_limits
        if rl.enabled and rl.quota is not None and rl.quota.workspaces:
            known = {
                w["slug"] for w in workspace_store.list_workspaces(db_path=db_path)
            }
            unknown = sorted(set(rl.quota.workspaces) - known)
            if unknown:
                raise ValueError(
                    f"quota.workspaces names unknown workspace(s) {unknown}; "
                    f"create them first (POST /v0/workspaces) or fix the "
                    f"config (ADR-0208)."
                )
        # ADR-0294 D1: same rule for per-org budgets.
        if rl.enabled and rl.quota is not None and rl.quota.orgs:
            known_orgs = {o["slug"] for o in workspace_store.list_orgs(db_path=db_path)}
            unknown_orgs = sorted(set(rl.quota.orgs) - known_orgs)
            if unknown_orgs:
                raise ValueError(
                    f"quota.orgs names unknown organization(s) {unknown_orgs}; "
                    f"create them first (POST /v0/orgs) or fix the config (ADR-0294)."
                )

        # ADR-0178 (2026-07-18): the capsule store is shared across orgs, so
        # a genuinely multi-org deployment has no capsule isolation. Refuse
        # unless the operator has acknowledged it. Checked AFTER the default
        # bootstrap so a fresh single-org install is never blocked.
        from novafabric.server.config import check_multi_org_shared_store

        check_multi_org_shared_store(
            config, len(workspace_store.list_orgs(db_path=db_path))
        )

        # ADR-0184 D3: anonymous-admin mode leaves a hash-chained audit entry,
        # not only the warning logged by create_app. Written after every
        # start-refusing guard (so a refused start records nothing) and before
        # any worker thread starts. Fails closed: no audit entry, no start.
        from novafabric.server.insecure_audit import record_insecure_start

        record_insecure_start(config)

        # ADR-0205 (experimental): webhook delivery dispatcher — started ONLY
        # when server.webhooks.enabled; otherwise no worker thread exists and
        # behavior is byte-identical (spec: master switch off ⇒ inert).
        dispatcher = None
        if config.webhooks.enabled:
            from novafabric.server.webhook_dispatch import (
                DispatchConfig,
                WebhookDispatcher,
            )
            from novafabric.server.webhooks import resolve_wrapping_backend

            dispatcher = WebhookDispatcher(
                db_path=db_path,
                config=DispatchConfig(
                    queue_max=config.webhooks.queue_max,
                    max_attempts=config.webhooks.max_attempts,
                    timeout_s=config.webhooks.timeout_s,
                    retention_days=config.webhooks.delivery_retention_days,
                    retention_rows=config.webhooks.delivery_retention_rows,
                    allow_insecure_url=config.webhooks.allow_insecure_url,
                    allow_internal_targets=config.webhooks.allow_internal_targets,
                ),
                wrapping_backend=resolve_wrapping_backend(),
            )
            dispatcher.start()
            app.state.webhook_dispatcher = dispatcher
        app.state.deferred_scrub.request_if_pending(db_path)  # left by an earlier process
        # Reads must go on when the volume fills up.
        with registry_held_open(db_path):
            yield
        await asyncio.to_thread(app.state.deferred_scrub.drain, 30.0)
        # Shutdown: stop the webhook dispatcher (if any); nothing for SQLite.
        if dispatcher is not None:
            dispatcher.stop()
        # ADR-0208: drain the api_requests accumulator at graceful shutdown
        # (spec: flushed on interval AND at shutdown; crash loss is bounded
        # by one interval).
        accumulator = getattr(app.state, "usage_accumulator", None)
        if accumulator is not None:
            accumulator.flush(db_path, force=True)
            from novafabric.server.usage import close_anchors

            close_anchors()

    app = FastAPI(
        title="NovaFabric REST API",
        version=_get_version(),
        description=(
            "Multi-user REST API for the NovaFabric AI Asset Registry. "
            "ADR-0017 / ADR-0029. URL prefix /v0/."
        ),
        docs_url=None,  # Swagger UI loads a CDN script; see the /docs router below
        redoc_url=None,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # Attach config so dependency providers can reach it
    app.state.config = config

    # One per app, for every route that checks holds before it deletes: storage
    # that was there at the start or at an earlier request and is gone refuses.
    app.state.hold_locations = HoldLocations(default_capsule_dir())

    # Rewrites the databases after deletes, off the request and once for many.
    app.state.deferred_scrub = DeferredScrub()

    # ADR-0184: insecure opt-out must be loud — anonymous admin on every request.
    if config.insecure_no_auth and not config.oidc.enabled:
        logger.warning(
            "INSECURE: insecure_no_auth is enabled — every request is treated "
            "as anonymous admin. Do not expose this server beyond loopback "
            "(bind host: %s). See ADR-0184.",
            config.host,
        )

    # Register custom exception handlers (error envelope)
    register_handlers(app)
    install_bounded_validation_errors(app)

    app.add_exception_handler(
        UnsupportedWithObjectStoreError,
        unsupported_with_object_store_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(CapsuleStoreUnavailableError, capsule_store_unavailable_handler)
    app.add_exception_handler(CapsuleStoreIntegrityError, capsule_integrity_handler)
    app.add_exception_handler(CapsuleStoreBusyError, capsule_store_busy_handler)
    # Too many reads wait for a turn: the same answer as for the download slots.
    app.add_exception_handler(ManifestReadsBusy, capsule_store_busy_handler)
    app.add_exception_handler(ReplaysBusyError, capsule_store_busy_handler)
    app.add_exception_handler(
        CapsuleUnreadableError,
        capsule_unreadable_handler,  # type: ignore[arg-type]
    )

    # Object capsule store (experimental, opt-in): built and checked now, so a
    # missing bucket or a store that would overwrite stops the start.
    if config.capsule_store.backend == "s3":
        check_capsule_store_compatibility(config)
        from novafabric.server.ingest import SPOOL_DIR_NAME
        from novafabric.server.s3_capsule_store import build_s3_capsule_store

        app.state.capsule_store = build_s3_capsule_store(
            config.capsule_store, default_capsule_dir() / SPOOL_DIR_NAME
        )

    # Auth exception handlers
    app.add_exception_handler(_Unauthenticated, unauthenticated_handler)  # type: ignore[arg-type]
    app.add_exception_handler(_Forbidden, forbidden_handler)  # type: ignore[arg-type]
    app.add_exception_handler(
        RegistryUnavailableError,
        registry_unavailable_handler,  # type: ignore[arg-type]
    )
    from novafabric.server.key_binding import (
        WorkspaceBindingError,
        workspace_binding_handler,
    )

    app.add_exception_handler(WorkspaceBindingError, workspace_binding_handler)  # type: ignore[arg-type]
    # SCIM error envelope (RFC 7644 §3.12) — ADR-0139
    app.add_exception_handler(_ScimError, scim_error_handler)  # type: ignore[arg-type]

    # Health check — unauthenticated. Kept byte-for-byte as the compatibility
    # alias for existing probes (ADR-0182 D2); new probes use /livez + /readyz.
    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "nova-server",
            "version": _get_version(),
            "backend": config.backend,
        }

    # SEP-1649 MCP Server Card (NF-039 R7) — UNAUTHENTICATED by design: a
    # discovery document exists so a registry or client can learn an
    # endpoint's protocol version, capabilities and auth *before* connecting.
    # Gating it behind the auth it describes would make it undiscoverable.
    # It advertises only non-secret facts, and reports the auth actually in
    # force rather than implying there is none.
    @app.get("/.well-known/mcp.json")
    async def mcp_server_card() -> dict[str, Any]:
        from novafabric.mcp.servercard import build_server_card

        return build_server_card(config).model_dump(mode="json", exclude_none=True)

    # A run directory a request reads is held until it is answered. Installed first,
    # so innermost: its 409 is counted and carries the headers of any other answer.
    install_run_holds(app)

    # API rate limiting (ADR-0179, experimental) — inert unless
    # server.rate_limits.enabled. Registered BEFORE the observability install:
    # Starlette wraps the last-added middleware outermost, so adding the
    # limiter first keeps the ADR-0182 metrics middleware outside it and 429
    # rejections are counted in nova_http_requests_total.
    install_rate_limiting(app, config)

    # Storage quotas (ADR-0179 second slice, experimental) — warn-then-reject
    # at the capsule-ingest routes. Inert unless rate_limits.enabled AND a
    # quota block with a non-zero limit is configured.
    install_quota_enforcement(app, config)

    # Usage metering (ADR-0208, experimental) — api_requests accumulator
    # middleware. Inert (no middleware installed at all) unless
    # rate_limits.enabled AND usage.metering_enabled — zero behavior change.
    _install_usage_metering(app, config)

    # Self-observability surface (ADR-0182, experimental):
    # /livez, /readyz, /v0/version, /metrics + HTTP request metrics middleware.
    install_server_observability(app, config)

    # Request-ID correlation (P1 operability). Added last so it is the OUTERMOST
    # middleware: the id is set before any inner middleware/handler and echoed on
    # the response. Every log record then carries it via RequestIdFilter.
    from novafabric.server.request_id import install_request_id_middleware

    # Anonymous admin: a web page in the user's browser must not reach it.
    if config.insecure_no_auth and not config.oidc.enabled:
        app.add_middleware(
            BrowserGuardMiddleware, bind_host=config.host, listed=listed_hosts()
        )

    # Outside the rate limiter and the metrics middleware, so that their answers carry
    # the headers too. No route of this server serves a page that runs a script.
    install_security_headers(app, content_security_policy=NO_SCRIPT_POLICY)

    install_request_id_middleware(app)

    # Long-lived streams re-check their credential; a write on a router that
    # changes credentials, roles or memberships makes them do it at once.
    app.state.stream_guard = StreamGuard(recheck_s=recheck_seconds())
    authority = [Depends(recheck_streams_on_write)]

    # Routes that work on a capsule directory path refuse another capsule store.
    local_capsules = [Depends(require_local_capsules)]

    app.include_router(build_api_docs_router("/docs"))

    # Mount resource routers under /v0
    app.include_router(assets_router, prefix="/v0")
    app.include_router(capsules_router, prefix="/v0")
    app.include_router(lineage_router, prefix="/v0")
    app.include_router(replays_router, prefix="/v0", dependencies=local_capsules)
    app.include_router(evidence_router, prefix="/v0")
    app.include_router(admin_router, prefix="/v0", dependencies=authority)
    app.include_router(roles_router, prefix="/v0", dependencies=authority)
    # The RFC 8628 device-grant demo flow is unauthenticated scaffolding whose
    # HS256 tokens the real verifier never honours; only mount it when the
    # operator explicitly opts in (config.demo_device_grant, default False) so
    # production never exposes /v0/auth/approve. See ServerConfig.demo_device_grant.
    if config.demo_device_grant:
        app.include_router(auth_router, prefix="/v0")
    app.include_router(saml_router, prefix="/v0")
    app.include_router(suggestions_router, prefix="/v0", dependencies=local_capsules)
    app.include_router(seal_router, prefix="/v0")
    # ADR-0178 (experimental): workspace/org model + service accounts —
    # additive registry-tier scoping; tenant_id remains the sole RLS key.
    app.include_router(orgs_router, prefix="/v0", dependencies=authority)
    app.include_router(workspaces_router, prefix="/v0", dependencies=authority)
    app.include_router(service_accounts_router, prefix="/v0", dependencies=authority)
    # ADR-0193 (experimental): first-class API keys REST resource — admin-gated
    # create/list/revoke/rotate over the hash-only key store.
    app.include_router(api_keys_router, prefix="/v0", dependencies=authority)
    # ADR-0205 (experimental): webhook subscription registry — CRUD + ping +
    # delivery log + redeliver. Dispatch is gated on server.webhooks.enabled.
    app.include_router(webhooks_router, prefix="/v0")
    # ADR-0208 (experimental): usage reporting — always mounted (registry
    # reads, ADR-0205 precedent); accounting itself is master-switch gated.
    app.include_router(usage_router, prefix="/v0", dependencies=local_capsules)

    # SCIM provisioning (ADR-0139, experimental) — own /scim/v2 prefix per
    # RFC 7644, NOT under /v0. Inert (404) unless server.scim.enabled AND
    # NOVAFABRIC_SCIM_TOKEN are both configured.
    app.include_router(scim_router, dependencies=authority)

    # Outside every route: caller first, then the body, bounded.
    install_server_admission(app, config)
    install_openapi_document(app)

    return app
