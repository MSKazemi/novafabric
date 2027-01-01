"""FastAPI app factory for `nova serve --experimental`.

Layer A (read-only) — see ADR-0027 for governance and Layer B/C scope.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import errno
import functools
import importlib.metadata as importlib_metadata
import importlib.util
import inspect
import json
import logging
import os
import re
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from collections.abc import AsyncGenerator, Callable, Iterable, Iterator, Mapping, Sequence, Sized
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, BinaryIO, Final
from urllib.parse import unquote_to_bytes

import yaml
from fastapi import (
    APIRouter,
    Body,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, FailFast, Field, field_validator

from novafabric import _paths as _nf_paths
from novafabric import _route_params  # noqa: F401 — registers {…:name}
from novafabric._bounded_read import read_regular_bytes
from novafabric._bounded_yaml import YamlLimitError
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    CapsuleLinkError,
    CapsuleRequiredFileError,
    CapsuleRootChangedError,
    capsule_dirs_with_entry,
    is_capsule_regular_file,
    iter_capsule_dirs,
    list_capsule_dir_files,
    list_capsule_dir_names,
    open_capsule_file,
    read_capsule_text,
    read_required_capsule_text,
)
from novafabric._capture_gaps import (
    CAPTURE_GAPS_FIELD,
    CaptureGapCounter,
    capsule_dirs_written_since,
    mark_capture_gaps,
)
from novafabric._command_line import Option, gap, nova_argv, nova_command, or_gap, quote
from novafabric._decode_error import without_document
from novafabric._lines import split_lines
from novafabric._names import checked_name
from novafabric._numbers import finite_number
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    is_safe_path_segment,
    safe_child,
)
from novafabric._skipped_lines import count_skipped_lines
from novafabric._sqlite_util import read_database
from novafabric._stored_record import (
    StoredRecordError,
    reading_stored_text,
    stored_json,
)
from novafabric._time_bounds import lower_bound, upper_bound
from novafabric._utf8 import encodable, encodable_answer
from novafabric.capsule._manifest_write import (
    SEALED_DIRECTORY_REFUSAL,
    SealedCapsuleError,
    sealed_capsule_containing,
)
from novafabric.capture._redaction_limit import resolve_time_limit
from novafabric.proxy._url import redacted_url
from novafabric.query.cache import RunDateStore
from novafabric.registry.runs_cache import (
    count_cached_runs,
    has_cached_runs,
    run_id_of,
    widen_page_cache,
)
from novafabric.registry.runs_cache import (
    query_runs as _query_runs_cache,
)
from novafabric.serve import aibom_check, audit, off_loop, token_store
from novafabric.serve import csp as _csp
from novafabric.serve import paths as _serve_paths
from novafabric.serve import refusal_descriptions as about_refusal
from novafabric.serve import reports as _reports
from novafabric.serve.admission import install_serve_admission
from novafabric.serve.aggregates import AggregateCondition, computable, refuse
from novafabric.serve.aibom_check import coverage_state
from novafabric.serve.allowed_hosts import (
    is_allowed_host,
    is_own_origin,
    resolve_allowed_hosts,
)
from novafabric.serve.anonymous import OpenAPIGuard, may_read, may_see_paths
from novafabric.serve.auth import (
    extract_bearer,
    oidc_configured,
    token_fingerprint,
    token_matches,
)
from novafabric.serve.authz import build_authz_dependency, record_scope
from novafabric.serve.body_limits import BodyLimitMiddleware, max_body_bytes
from novafabric.serve.body_types import require_types, require_utf8
from novafabric.serve.browser_session import (
    SESSION_SCOPE_KEY,
    BrowserSessions,
    SessionCookieMiddleware,
)
from novafabric.serve.capsule_access import (
    RUN_CHANGED,
    ContextThreadPoolExecutor,
    TopLevelEntryRefusal,
    held_identity,
    held_while_written,
    hold_capsule,
    holding_capsules,
)
from novafabric.serve.capsule_access import (
    confine_capsule_root as _confine_capsule_root,
)
from novafabric.serve.capsule_access import (
    manifest_run_ids as _manifest_run_ids,
)
from novafabric.serve.capsule_access import (
    refuse_top_level_links as _refuse_top_level_links,
)
from novafabric.serve.capsule_access import (
    request_bounds as _request_bounds,
)
from novafabric.serve.capsule_access import (
    resolve_capsule as _resolve_capsule,
)
from novafabric.serve.capsule_loader import (
    CAPTURE_INCOMPLETE_FIELD,
    IncompleteRunCounter,
    TooManyCapsulesError,
    Truncation,
    discover_capsule_dirs,
    discover_ingestable_dirs,
    ended_before,
    fallback_capsules_since,
    fallback_truncation,
    list_run_summaries,
    list_run_summaries_bounded,
    load_full_capsule,
    mark_capture_incomplete,
    mark_sealed,
)
from novafabric.serve.dev_cors import dev_cors_origins
from novafabric.serve.diff_limits import (
    DIFF_RETRY_AFTER_S,
    audit_bundle_too_large_detail,
    busy_detail,
    concurrency_bound,
    is_shared_server,
    read_bounds,
    rocrate_too_large_detail,
    too_large_detail,
    whole_file_detail,
    whole_run_detail,
)
from novafabric.serve.diff_limits import max_diff_bytes as resolve_max_diff_bytes
from novafabric.serve.diff_limits import max_diff_calls as resolve_max_diff_calls
from novafabric.serve.diff_limits import (
    max_diff_concurrency as resolve_max_diff_concurrency,
)
from novafabric.serve.diff_limits import max_diff_depth as resolve_max_diff_depth
from novafabric.serve.diff_limits import (
    max_diff_manifest_bytes as resolve_max_diff_manifest_bytes,
)
from novafabric.serve.diff_limits import max_diff_values as resolve_max_diff_values
from novafabric.serve.diff_slots import DiffSlots
from novafabric.serve.documented_refusals import documented_refusals
from novafabric.serve.download_tickets import (
    DownloadTicketStore,
    TicketBundleMismatchError,
    TicketInvalidError,
)
from novafabric.serve.event_ids import next_event_index
from novafabric.serve.evidence_download import detail_below_admin, refusal_below_admin
from novafabric.serve.hidden_names import (
    HiddenNames,
    assurance_below_admin,
    bundle_verify_below_admin,
    cut_line,
    run_detail_below_admin,
    run_verify_below_admin,
    seal_finding_below_admin,
    unseal_state_below_admin,
)
from novafabric.serve.http_cache import conditional_json
from novafabric.serve.inflight_bodies import install_body_budget
from novafabric.serve.inflight_bodies import (
    max_inflight_body_bytes as resolve_max_inflight_body_bytes,
)
from novafabric.serve.json_stream import (
    chunked_json_response,
    json_chunks,
    streamed_json_response,
)
from novafabric.serve.lineage_scan import (
    MAX_VALIDATE_LINEAGE_BYTES,
    LineageAnswerTooLargeError,
    LineageScan,
)
from novafabric.serve.link_files import RESERVED_LABELS
from novafabric.serve.log_redaction import install_token_redaction
from novafabric.serve.mutation_audit import (
    UNWRITABLE,
    Call,
    Describe,
    counted,
    hold_room,
    mutation_recorder,
    named,
    of_command,
    of_field,
    refusal_recorder,
    sent,
    unrecorded,
    withdraw_unrecorded,
    write_record,
)
from novafabric.serve.object_store_view import (
    MAX_CHAIN_READS,
    answer_manifest_chain,
    read_storage_stats,
)
from novafabric.serve.pagination import (
    MAX_PAGE_ITEMS,
    clamp_limit,
    decode_keyset,
    decode_run_cursor,
    encode_keyset,
    page_items,
    page_runs,
)
from novafabric.serve.query_reads import (
    QueryIndexingError,
    QueryReads,
    query_indexing_response,
)
from novafabric.serve.refusal_text import (
    change_refusal,
    delete_refusal,
    path_refusal,
    score_refusal,
    spec_refusal,
)
from novafabric.serve.response_headers import (
    SECURITY_HEADERS as SECURITY_HEADERS,  # re-exported: the tests read it here
)
from novafabric.serve.response_headers import install_security_headers
from novafabric.serve.routers.admin_keys import build_admin_keys_router
from novafabric.serve.routers.alerts import build_alerts_router
from novafabric.serve.routers.analytics import build_analytics_router
from novafabric.serve.routers.api_docs import build_api_docs_router
from novafabric.serve.routers.backup_status import build_backup_status_router
from novafabric.serve.routers.browser_session import build_browser_session_router
from novafabric.serve.routers.compliance_exports import build_compliance_exports_router
from novafabric.serve.routers.cost_trio import build_cost_trio_router
from novafabric.serve.routers.dashboards import build_dashboards_router
from novafabric.serve.routers.download_tickets import build_download_tickets_router
from novafabric.serve.routers.evidence_cart import build_evidence_cart_router
from novafabric.serve.routers.filter_bar import build_filter_bar_router
from novafabric.serve.routers.forensics import build_forensics_router
from novafabric.serve.routers.holds import build_holds_router
from novafabric.serve.routers.maintenance import build_maintenance_router
from novafabric.serve.routers.query_panel import build_query_panel_router
from novafabric.serve.routers.replay_workspace import (
    build_replay_workspace_router,
    replay_capsule,
    replay_path,
)
from novafabric.serve.routers.report_export import build_report_export_router
from novafabric.serve.routers.saved_views import build_saved_views_router
from novafabric.serve.routers.stream_tickets import build_stream_tickets_router
from novafabric.serve.routers.topology_credential import (
    build_topology_credential_router,
)
from novafabric.serve.routers.trust_surfaces import build_trust_surfaces_router
from novafabric.serve.routers.version_contract import build_version_contract_router
from novafabric.serve.safe_errors import client_error_text, withheld_text
from novafabric.serve.seal_listing import (
    SEAL_INVALID_FIELD,
    SEAL_UNCHECKED_COUNT_FIELD,
    SealCounts,
    SealListing,
)
from novafabric.serve.shown_paths import (
    full_paths,
    shown_bundle,
    shown_erasure,
    shown_erasure_row,
    shown_fields,
    shown_manifest,
    shown_manifest_text,
    shown_path,
    shown_record,
    shown_text,
)
from novafabric.serve.static_assets import DashboardStaticFiles
from novafabric.serve.stream_auth import (
    StreamAuth,
    StreamCredential,
    StreamRefusedError,
    TooManyStreamsError,
    recheck_seconds,
)
from novafabric.serve.tenancy import assert_multi_tenant_ready
from novafabric.serve.topology import TDP_SUBPROTOCOL
from novafabric.serve.unsent import UnsentReportsMiddleware, unsent_reports_dependency
from novafabric.serve.validation_errors import install_bounded_validation_errors
from novafabric.spec.models import AssetType

if TYPE_CHECKING:
    from novafabric.compliance.audit.models import AuditReport
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
    from novafabric.diff._engine import ReadLimits
    from novafabric.replay._engine import ReplayEngine
    from novafabric.replay._result import ReplayResult
    from novafabric.serve.evidence_verify import BundleVerdictCache
    from novafabric.trust.novaseal.sigstore_signer import SigstoreVerificationResult

logger = logging.getLogger(__name__)

#: Reports whose figures are sums over the runs index (ADR-0234 D2 applies).
_RUN_AGGREGATE_REPORTS: frozenset[str] = frozenset(
    {"cost-burn", "throughput", "executive-summary"}
)

# Evidence-bundle identifiers are used to build a filesystem path
# (evidence_dir / f"{bundle_id}.zip"). Constrain them to a strict allowlist so a
# crafted id can never escape the evidence directory via traversal or encoded
# separators, independent of FastAPI's own path-param decoding.
_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")


#: Body of the 401 a request gets when ``?token=`` was its only credential.
QUERY_TOKEN_REFUSED = (
    "?token= is not accepted; send the token as Authorization: Bearer <token>, or open "
    "a live stream with a ticket from POST /api/stream-ticket"
)


def _routes_to_a_mount(request: Request) -> bool:
    """True when routing would hand *request* to a mounted app (the static site).

    Mirrors Starlette's router: the first route that fully matches wins, in order.
    """
    from starlette.routing import Match, Mount

    for route in request.app.router.routes:
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return isinstance(route, Mount)
    return False


def strip_query_token(query_string: bytes) -> tuple[bytes, bool]:
    """Remove every ``token`` parameter from a raw query string.

    Works on the raw bytes so every other parameter keeps its exact encoding. Returns
    the new query string and whether a ``token`` parameter was present.
    """
    # Fast path only when no key can decode to "token": a percent-escape could
    # (``t%6Fken`` reaches the route as ``token``).
    if b"token" not in query_string and b"%" not in query_string:
        return query_string, False
    kept, found = [], False
    for part in query_string.split(b"&"):
        key = part.split(b"=", 1)[0]
        if unquote_to_bytes(key.replace(b"+", b" ")) == b"token":
            found = True
        else:
            kept.append(part)
    return b"&".join(kept), found

#: At most one log line per this many seconds about query-token use when no metrics
#: registry is available (prometheus-client absent).
_QUERY_TOKEN_LOG_INTERVAL_S = 600.0


def _effective_scope_label(record: dict[str, Any]) -> str:
    """The scope an issued-token record is enforced with, as a display label."""
    held = record_scope(record)
    return held.value if held is not None else "none"


def _utc_bound(value: Any, *, end_of_day: bool = False) -> _dt.datetime | None:
    """An inclusive date-range bound in UTC; ``None`` when *value* is empty.

    An offset is converted to UTC and a time without one is read as UTC. A bare
    date is that day's first instant, or its last one with ``end_of_day``.
    """
    if not value:
        return None
    text = str(value)
    if len(text) > 64:
        raise ValueError("date is longer than 64 characters")
    text = text.rstrip("Z")
    try:
        day = _dt.date.fromisoformat(text)
    except ValueError:
        moment = _dt.datetime.fromisoformat(text)
    else:
        edge = _dt.time.max if end_of_day else _dt.time.min
        moment = _dt.datetime.combine(day, edge)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=_dt.UTC)
    return moment.astimezone(_dt.UTC)


def _number_field[N: (int, float)](
    body: dict[str, Any], key: str, default: N, cast: type[N]
) -> N:
    """``body[key]`` as a number; a value that is not one is a 422, not a 500.

    A boolean is not a number, and a fraction is not cut down to an integer.
    """
    value = body.get(key, default)
    if isinstance(value, bool):
        raise HTTPException(status_code=422, detail=f"{key} must be a number")
    if cast is int and isinstance(value, float) and not value.is_integer():
        raise HTTPException(status_code=422, detail=f"{key} must be a whole number")
    try:
        return cast(value)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=422, detail=f"{key} must be a number") from None


def _seal_refusal_text(
    exc: CapsuleSealInvalidError, where: str, *, outcome: str = "exported"
) -> str:
    """The client text of a broken-seal 409 on an export or signing route."""
    return client_error_text(
        exc,
        where=where,
        run_id=exc.capsule_dir.name,
        message=(
            f"failed seal verification (reason: {exc.reason}); not {outcome}. "
            "Run `nova verify` on this capsule"
        ),
    )


def _path_refusal_text(exc: _serve_paths.PathConfinementError) -> str:
    """The client text of a refused request path: no server directory, no file name."""
    if isinstance(exc, _serve_paths.PathDeniedError):
        message = "path refused: it reaches server secrets or key material"
    elif isinstance(exc, _serve_paths.InvalidRequestPathError):
        message = "path must be a non-empty, usable string of ordinary length without a NUL byte"
    else:
        message = (
            "path has '..' segments or resolves outside the directories this server "
            f"may use; an operator can add one with {_serve_paths.PATH_ROOTS_ENV}"
        )
    # A policy refusal: logged, and answered without a reference, so that two refusals
    # of the same rule are identical whatever is behind the path.
    client_error_text(exc, where="request path check", message=message)
    return message


def _too_large_text(exc: Exception) -> str:
    """The client text of a 413 for an evidence bundle over a read bound."""
    return client_error_text(
        exc,
        where="evidence bundle read",
        message="the bundle is too large to read here; run `nova verify` on it instead",
    )


def _profile_refusal_text(exc: ValueError) -> str:
    """The client text of a 422 for a control profile that cannot be loaded."""
    return client_error_text(
        exc,
        where="control profile",
        message="unknown or unusable control profile; name a packaged one or a valid file",
    )


def _unfinalized_text(capsule_id: str, reason: str) -> str:
    """The client text for an ingested capsule that was left unsealed.

    *reason* quotes the exception: an OS error, or a seal configuration or timestamp
    server that failed. The log gets it with the redaction ``metadata.finalization_error``
    has, which knows secret shapes that the log's own rules do not.
    """
    from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

    return withheld_text(
        redact_secrets_in_text(reason), where=f"finalizing capsule {capsule_id}"
    )


def _validate_bundle_id(bundle_id: str) -> None:
    """Reject any evidence bundle_id that is not a safe path segment."""
    if not _BUNDLE_ID_RE.match(bundle_id):
        raise HTTPException(status_code=400, detail="invalid bundle_id")


def _bundle_tsa_chain_ok(tsr_bytes: bytes, timestamped: bytes) -> bool | None:
    """TSA trust-chain result for a token over *timestamped*, or None with no anchors.

    Anchors are ``tsa_ca_certs`` from ``novaseal.yaml``; without them nothing vouches
    for the TSA, and the caller reports the time as ``unanchored`` — never as trusted.
    """
    import hashlib  # noqa: PLC0415

    from novafabric.trust.novaseal.config import load_signing_profile  # noqa: PLC0415
    from novafabric.trust.novaseal.tsa_trust import verify_tsa_trust_chain  # noqa: PLC0415

    try:
        profile = load_signing_profile()
    except Exception:  # noqa: BLE001 — no usable config means no anchors, not a failure
        return None
    anchors = list(getattr(profile, "tsa_ca_certs", None) or [])
    if not anchors:
        return None
    try:
        anchors_pem = b"\n".join(read_regular_bytes(p) for p in anchors)
    except OSError:
        return False
    outcome = verify_tsa_trust_chain(
        tsr_bytes, anchors_pem, None, expected_digest=hashlib.sha256(timestamped).digest()
    )
    return outcome.valid


def _confine_path(
    candidate: str | Path, confiner: Callable[[str | Path], Path]
) -> Path:
    """Confine a request-supplied filesystem path with *confiner*, as HTTP 400/403.

    The allowlist and the secret deny list live in :mod:`novafabric.serve.paths`.
    Inside ``create_app`` the ``_confine_read`` / ``_confine_key`` /
    ``_confine_write`` closures pick the rule set. Every route that takes a
    filesystem path from the request (body or query) goes through one of them. A
    denylist of system directories preceded this, and it left the rest of the
    filesystem open to any ``operate``-scoped token.
    """
    try:
        return confiner(candidate)
    except _serve_paths.PathConfinementError as exc:
        raise HTTPException(status_code=exc.status_code, detail=_path_refusal_text(exc)) from exc


# ---------- Cursor pagination helpers (B-1) ----------
# Extracted to serve/pagination.py (ADR-0199 shared helper); thin aliases keep
# the historical private names used throughout this module.

_encode_cursor = encode_keyset
_decode_cursor = decode_keyset


# ---------- SSE event bus (B-3) ----------

#: Seconds of silence after which ``/api/runs/stream`` sends a ``heartbeat`` event.
#: The page treats a stream that has sent one before, and then goes quiet for several
#: of these, as dropped (``ui/dashboard/src/lib/api.ts``).
RUN_STREAM_HEARTBEAT_SECONDS = 15.0


class _RunEventBus:
    """Thread-safe in-memory broadcast bus for new-run SSE events.

    Each subscriber has a bounded queue. One that falls behind loses its place:
    its queue is emptied, it is unsubscribed and ``None`` is left as the only
    item, which tells it to reload its list (the stream has no replay).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: list[asyncio.Queue[dict[str, Any] | None]] = []

    def subscribe(self) -> asyncio.Queue[dict[str, Any] | None]:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=64)
        with self._lock:
            self._queues.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            try:
                self._queues.remove(q)
            except ValueError:
                pass

    def publish(self, run: dict[str, Any]) -> None:
        with self._lock:
            queues = list(self._queues)
        for q in queues:
            try:
                q.put_nowait(run)
            except asyncio.QueueFull:
                self._drop(q)  # slow consumer — never block, never lose silently

    def _drop(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        """Unsubscribe *q* and replace its backlog with the resync marker."""
        self.unsubscribe(q)
        while not q.empty():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover — consumer raced us
                break
        q.put_nowait(None)


# NOTE: the bus is instantiated **per app** inside create_app(), not here. A
# module-level instance is shared by every create_app() in the process, so one
# app's new-run events are broadcast to another app's SSE subscribers.


# DD-2 collector health-file discovery. The /tmp fallback exists for
# deployments whose collector cannot write under $HOME; it sits in a
# world-writable directory, so readers must pair it with
# _owned_by_current_user() before trusting its contents.
_DEFAULT_COLLECTOR_HEALTH = "/tmp/novafabric-collector-health.json"  # noqa: S108


def _max_file_response_bytes() -> int:
    """Per-request byte cap for /api/runs/{id}/file responses.

    Bounded-memory contract: the endpoint never reads more than this from
    disk. Override with NOVA_SERVE_MAX_FILE_BYTES; default 5 MB.
    """
    raw = os.environ.get("NOVA_SERVE_MAX_FILE_BYTES", "")
    try:
        value = int(raw) if raw else 5_000_000
    except ValueError:
        value = 5_000_000
    return max(1, value)


class CollectorStatusResponse(BaseModel):
    """``GET /api/infra/collector``: documents the body; it does not filter it.

    Every value is what an external writer put in the health file, or ``None``.
    """

    detected: bool
    stale: bool | None = None
    age_seconds: float | None = None
    spool_lag: float | None = None
    signing_p99_ms: float | None = None
    events_per_sec: float | None = None
    events_processed_total: float | None = Field(
        default=None,
        deprecated=True,
        description=(
            "removed in a future minor release; it never returned real data because the "
            "collector exports no such metric"
        ),
    )
    last_heartbeat: str | None = None
    collector_version: str | None = None
    source: str | None = None


#: ``NOVA_COLLECTOR_METRICS_URL`` fed a metrics fallback that read names the collector never
#: exported. It is not read any more; setting it is said once per process.
_metrics_url_warned = False


def _warn_collector_metrics_url_ignored() -> None:
    global _metrics_url_warned  # noqa: PLW0603 - once per process, by design
    if _metrics_url_warned or not os.environ.get("NOVA_COLLECTOR_METRICS_URL"):
        return
    _metrics_url_warned = True
    logger.warning(
        "NOVA_COLLECTOR_METRICS_URL is set and ignored: the collector status is read from "
        "its health file only, and the collector exports no metrics endpoint (deprecated "
        "setting, to be removed)"
    )


def _collector_health_paths() -> list[Path]:
    """Candidate collector health files, most-trusted first.

    Order: the operator's explicit ``NOVA_COLLECTOR_HEALTH_FILE`` override,
    the ``$NOVAFABRIC_HOME`` (default ``~/.novafabric``) location, then the /tmp fallback.
    """
    paths: list[Path] = []
    env_override = os.environ.get("NOVA_COLLECTOR_HEALTH_FILE")
    if env_override:
        paths.append(Path(env_override))
    paths.append(_nf_paths.collector_health_path())
    paths.append(Path(_DEFAULT_COLLECTOR_HEALTH))
    return paths


#: A health file whose write time or heartbeat is older than this is reported
#: ``stale``: it says what the collector last wrote, not that it is running.
_COLLECTOR_HEALTH_STALE_AFTER_S = 120.0
#: A time further ahead of this server's clock than this cannot show freshness.
_COLLECTOR_HEALTH_CLOCK_SKEW_S = 5.0


def _collector_health_freshness(
    path: Path, heartbeat: object
) -> tuple[bool | None, float | None]:
    """``(stale, age_seconds)`` of a health file; ``(None, None)`` when unknown.

    The older of the file's write time and *heartbeat* decides. It is unknown,
    not fresh, when a heartbeat is present but is not an ISO-8601 time with a
    zone, or when either time is in the future.
    """
    now = time.time()
    ages = [now - path.stat().st_mtime]
    readable = True
    if heartbeat is not None:
        beat = None
        if isinstance(heartbeat, str):
            try:
                beat = _dt.datetime.fromisoformat(heartbeat)
            except ValueError:
                beat = None
        if beat is not None and beat.tzinfo is not None:
            ages.append(now - beat.timestamp())
        else:
            readable = False
    oldest = max(ages)
    if oldest > _COLLECTOR_HEALTH_STALE_AFTER_S:
        return True, round(oldest, 1)
    if not readable or min(ages) < -_COLLECTOR_HEALTH_CLOCK_SKEW_S:
        return None, None
    return False, round(max(0.0, oldest), 1)


def _owned_by_current_user(path: Path) -> bool:
    """True when *path* exists and is owned by the effective user."""
    try:
        return path.stat().st_uid == os.geteuid()
    except OSError:
        return False


def _ws_put_drop_oldest(queue: asyncio.Queue[bytes], item: bytes) -> bool:
    """Enqueue *item* on a bounded per-client WS queue; never raise.

    On overflow the OLDEST entry is evicted so the newest delta (and the
    periodic checkpoint, which flows through the same queue) always gets
    through — a slow client loses history, not liveness, and resyncs at the
    next checkpoint. Returns True when an eviction happened so callers can
    count drops. Must run on the event-loop thread that owns *queue*.
    """
    try:
        queue.put_nowait(item)
        return False
    except asyncio.QueueFull:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:  # pragma: no cover — single-threaded loop
            pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:  # pragma: no cover — single-threaded loop
            pass
        return True


# ---------- Stats cache (B-4) ----------

class _StatsCache:
    """Holds a cached stats snapshot refreshed every 30 seconds."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None
        self._cached_at: float | None = None
        self.TTL = 30.0  # seconds

    def get(self) -> dict[str, Any] | None:
        with self._lock:
            if self._data is None:
                return None
            if time.monotonic() - (self._cached_at or 0) > self.TTL:
                return None
            return dict(self._data)

    def set(self, data: dict[str, Any]) -> None:
        with self._lock:
            self._data = dict(data)
            self._cached_at = time.monotonic()

    def get_or_compute(
        self, compute: Callable[[], dict[str, Any]]
    ) -> dict[str, Any]:
        """Return the cached snapshot, computing it under the lock on a miss.

        Uses double-checked locking so that when several requests hit a cold
        (or expired) cache at once, only the first acquires the lock and runs
        ``compute``; the rest re-check inside the lock and reuse the freshly
        stored snapshot instead of all recomputing.
        """
        cached = self.get()
        if cached is not None:
            return cached
        with self._lock:
            # Re-check inside the lock — another thread may have filled it.
            if self._data is not None and (
                time.monotonic() - (self._cached_at or 0) <= self.TTL
            ):
                return dict(self._data)
            fresh = compute()
            self._data = dict(fresh)
            self._cached_at = time.monotonic()
            return dict(fresh)

    def cached_at_iso(self) -> str | None:
        with self._lock:
            if self._cached_at is None:
                return None
            import datetime
            dt = datetime.datetime.fromtimestamp(
                time.time() - (time.monotonic() - self._cached_at),
                tz=datetime.timezone.utc,
            )
            return dt.isoformat()


# NOTE: the cache is instantiated **per app** inside create_app(), not here.
# See the _RunEventBus note above — the same isolation rule applies, and here it
# also broke conditional GET: /api/stats memoises its payload per app while a
# module-level cache is per process, so another app's ~2 s refresh loop flipped
# this app's data between two requests and churned the ETag.


def _get_version() -> str:
    try:
        return importlib_metadata.version("novafabric")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


# ---------- Layer B request bodies (module-level so Pydantic can resolve them) ----------


class _BundleNotReadable(Exception):
    """A bundle whose archive cannot be read: HTTP 422 with ``valid: false``."""


class RegisterAssetRequest(BaseModel):
    spec_yaml: str
    confirmed: bool = False


class EvalRequest(BaseModel):
    confirmed: bool = False


class ExportEvidenceRequest(BaseModel):
    output_path: str | None = None
    key_path: str | None = None
    allow_unsafe_skips: bool = False
    #: Refuse a capsule with no ``.seal`` (409). Default: it exports, visibly unsealed.
    require_seal: bool = False
    confirmed: bool = False


class PromoteRequest(BaseModel):
    to_status: str  # "staging" | "production" | "archived"
    actor: str = "dashboard"
    force: bool = False
    confirmed: bool = False


class ForensicReplayRequest(BaseModel):
    confirmed: bool = False


class DryRunReplayRequest(BaseModel):
    confirmed: bool = False


class SemanticReplayRequest(BaseModel):
    confirmed: bool = False


class ExactReplayRequest(BaseModel):
    confirmed: bool = False


class RedactRequest(BaseModel):
    """Confirm a redaction. A field the route does not know is refused with 422."""

    model_config = ConfigDict(extra="forbid")

    confirmed: bool = False


class RollbackRequest(BaseModel):
    """Confirm a rollback. A field the route does not know is refused with 422.

    A misspelt ``to_version`` would otherwise be the automatic choice of a version.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = ""
    #: Version to restore, as ``nova rollback --to``. Absent: chosen automatically.
    #: Never empty: that would silently be the automatic choice.
    to_version: str | None = Field(default=None, min_length=1)
    #: Asset type to roll back, as ``nova rollback --type``.
    asset_type: AssetType | None = None
    actor: str = "dashboard"
    confirmed: bool = False


class ApproveRequest(BaseModel):
    role: str
    actor: str = "dashboard"
    note: str = ""
    confirmed: bool = False


class IssueTokenRequest(BaseModel):
    label: str = "dashboard-issued"
    confirmed: bool = False
    #: ADR-0228 D5. Optional and defaulting to ``admin`` so an un-updated
    #: client mints exactly the credential it minted before this field existed.
    scope: str = "admin"


class AssignRoleRequest(BaseModel):
    subject: str
    role: str

    @field_validator("subject")
    @classmethod
    def _subject_names_someone(cls, value: str) -> str:
        return checked_name(value)


class ErasureRequestBody(BaseModel):
    """ADR-0210: GDPR Art.17 erasure request (safe-mutations gated, extra=forbid)."""

    subject_id: str
    capsule_ids: Annotated[list[str], FailFast()] | None = None
    reason: str = "gdpr_art_17"
    confirmed: bool = False

    model_config = {"extra": "forbid"}


class MCPScanRequest(BaseModel):
    manifest: dict[str, Any]
    threshold: str = "HIGH"


def _extract_score(raw: object) -> float | None:
    """Extract a float score from a raw score_json column value.

    Rules (in order):
    1. None / SQL NULL → None
    2. Parse as JSON; if it fails → None
    3. Bare finite number → use directly
    4. Dict with a finite number under "score" → use that value
    5. Otherwise, including booleans, NaN and infinities → None
    """
    import json as _json

    if raw is None:
        return None
    try:
        parsed = _json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError, RecursionError):
        return None
    return finite_number(parsed.get("score") if isinstance(parsed, dict) else parsed)


#: S3 scale-slice caps: the most evidence bundles / incidents a single list
#: response will materialise, so response cost stays bounded regardless of how
#: much is on disk. Callers see ``truncated=True`` + a ``total`` when exceeded.
#: The 409 of a server export whose redaction gate refused (RO-Crate, audit bundle, BagIt).
_UNREDACTED_REFUSAL = (
    "the capsule records unsafe_skips or has no usable redaction proof; "
    "set allow_unsafe_skips (needs scope 'operate') to export it"
)


def _require_waiver_scope(request: Request, body: Mapping[str, Any]) -> None:
    """403 below ``operate`` for a body that waives the redaction check.

    The export routes themselves are ``read``: they hand out what the caller may
    already read. The waiver lets out a capsule that redaction did not clear.
    """
    if body.get("allow_unsafe_skips") is True:
        from novafabric.serve.authz import Scope, require_held_scope  # noqa: PLC0415

        require_held_scope(
            request,
            Scope.operate,
            capability="waive the redaction check (allow_unsafe_skips)",
        )


def _waiver_flag(call: Mapping[str, Any]) -> str | None:
    """``--allow-unsafe-skips`` for a recorded command whose request asked for it."""
    body = call.get("body")
    asked = isinstance(body, Mapping) and body.get("allow_unsafe_skips") is True
    return "--allow-unsafe-skips" if asked else None


_EVIDENCE_LIST_MAX = 500
#: Bound on any one archive member the evidence detail route reads whole (the run
#: envelope, its certificate); manifest.json has its own bound in bundle_verify.
_EVIDENCE_MEMBER_MAX_BYTES = 16 * 1024 * 1024
_INCIDENT_LIST_MAX = 500

#: Hard cap on audit-log lines scanned per policy-endpoint request (ADR-0199):
#: keeps /api/policy/{recent-decisions,explain} O(constant) per page regardless
#: of audit-log size; callers resume with the byte-offset ``cursor``.
_POLICY_SCAN_CAP = 10_000

#: Wall-clock bound on one ``opa`` subprocess started for a request
#: (/api/policy/check, /api/policy/test). It runs in a worker thread, so the
#: bound protects the thread pool, not the event loop.
_POLICY_OPA_TIMEOUT_S = 10.0

#: How long ``POST /api/seal/sigstore/sign`` waits for Sigstore.
SIGSTORE_SIGN_TIMEOUT_S = 60.0
#: How long ``POST /api/seal/sigstore/verify`` waits.
SIGSTORE_VERIFY_TIMEOUT_S = 30.0


def _log_sigstore_failure(call: asyncio.Future[Any]) -> None:
    """Retrieve and log the error of a Sigstore call, one nobody waits for included."""
    if not call.cancelled() and (error := call.exception()) is not None:
        logger.warning("a Sigstore call ended with an error: %s", error)

#: A decision id or audit id as written by NovaFabric (UUID / ULID / ``aud-…``).
#: /api/policy/explain matches it exactly; a pattern keeps wildcards and empty
#: strings out of the query entirely.
_DECISION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


def _list_evidence_bundles(
    limit: int | None = None, verdicts: "BundleVerdictCache | None" = None
) -> tuple[list[dict[str, Any]], int]:
    """Scan evidence dir and return ``(EvidenceSummary dicts newest-first, total)``.

    Only the newest *limit* bundles are opened and verified — the per-zip work is
    the expensive part, so bounding it keeps the response cost independent of how
    many bundles are on disk. ``total`` is the full count of ``*.zip`` files (a
    cheap glob), so the caller can report truncation. When *limit* is ``None``
    every bundle is opened (legacy unbounded behaviour).

    ``verified`` is the shared verifier's verdict (``evidence/bundle_verify``, the
    one behind ``nova verify`` and ``POST /api/evidence/{id}/verify``) under the
    operator trust list, cached per file identity in *verdicts*. It used to
    compare a bare hash with the ``sha256:``-prefixed ``manifest_hash`` and so was
    always false — and a fixed comparison would only have re-checked a self-hash.
    ``run_id`` is the signed run when exactly one verifies, else the bundle id;
    ``manifest.json`` is read with a size bound, never whole.
    """
    import zipfile

    from novafabric.evidence.bundle_verify import (  # noqa: PLC0415
        MEMBER_READ_ERRORS,
        BundleArchiveError,
        TrustedKeysError,
        read_bundle_manifest,
    )
    from novafabric.serve.evidence_verify import (  # noqa: PLC0415
        BundleVerdict,
        BundleVerdictCache,
        evidence_trust_anchors,
    )

    unreadable_errors: tuple[type[BaseException], ...] = (
        *MEMBER_READ_ERRORS,
        UnicodeDecodeError,
        CapsuleEntryError,
        BundleArchiveError,
    )
    cache = verdicts if verdicts is not None else BundleVerdictCache()
    evidence_dir = _nf_paths.evidence_dir()
    if not evidence_dir.is_dir():
        return [], 0

    # Only regular files directly in the evidence dir: a planted link (to a
    # bundle or anything else) or a FIFO is neither listed nor opened — the
    # same rule the detail, download and verify routes apply.
    regular = [
        p for p in evidence_dir.glob("*.zip") if is_capsule_regular_file(evidence_dir, p.name)
    ]
    all_paths = sorted(regular, key=lambda p: (p.lstat().st_mtime, p.name), reverse=True)
    total = len(all_paths)
    paths = all_paths if limit is None else all_paths[:limit]

    anchors: list[bytes] | None
    try:
        anchors = evidence_trust_anchors()
    except TrustedKeysError as exc:
        # A configured anchor that cannot be read never degrades to "no anchor":
        # nothing is reported verified.
        logger.error("evidence_trust_list_unusable", extra={"reason": str(exc)[:300]})
        anchors = None

    results = []
    for zip_path in paths:
        bundle_id = zip_path.stem
        size_bytes = zip_path.lstat().st_size
        verdict = BundleVerdict(False, reason="not verified")
        timestamp: str | None = None

        try:
            with open_capsule_file(
                evidence_dir, zip_path.name, operation="nova serve evidence list"
            ) as handle:
                if anchors is not None:
                    verdict = cache.verdict(
                        handle,
                        bundle_id,
                        trusted_public_pems=anchors,
                        tsa_chain_check=_bundle_tsa_chain_ok,
                    )
                if verdict.created_at is not None:
                    # From the very bytes the verdict covers (review r8), not a re-read.
                    timestamp = verdict.created_at
                else:
                    handle.seek(0)
                    with zipfile.ZipFile(handle, "r") as zf:
                        manifest = read_bundle_manifest(zf)
                        created = manifest.get("created_at") or manifest.get("timestamp")
                        timestamp = created if isinstance(created, str) else None
        except unreadable_errors as exc:
            logger.info(
                "evidence_bundle_unreadable",
                extra={"bundle_id": bundle_id, "reason": str(exc)[:200]},
            )

        results.append({
            "bundle_id": bundle_id,
            "run_id": verdict.run_id or bundle_id,
            "run_ids": list(verdict.run_ids),
            "timestamp": timestamp or "",
            "size_bytes": size_bytes,
            "verified": verdict.verified,
            "signer_trust": verdict.signer_trust,
            "members_signed": verdict.members_signed,
        })

    return results, total



def _kg_ingest_interval() -> float:
    """``NOVA_KG_INGEST_INTERVAL`` in seconds; 60 when it is not a positive number.

    A bad value used to end the ingest task unrecorded, or spin it with no sleep.
    """
    raw = os.environ.get("NOVA_KG_INGEST_INTERVAL", "60")
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 0.0
    if 0 < seconds < float("inf"):
        return seconds
    logger.warning(
        "NOVA_KG_INGEST_INTERVAL=%r is not a positive number of seconds; using 60", raw
    )
    return 60.0


async def _cost_auto_ingest_loop(capsule_dir: Path, interval_seconds: float = 120.0) -> None:
    """Background asyncio task: push new capsule cost events to ClickHouse.

    Scans *capsule_dir*, the store this server reads (``--capsule-dir`` /
    ``NOVAFABRIC_CAPSULE_DIR``), not ``$NOVAFABRIC_HOME/capsules``. No-op when
    NOVA_CLICKHOUSE_URL is not set. Runs every 2 minutes so the CostTab reflects
    recent runs without a manual trigger.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        if not os.environ.get("NOVA_CLICKHOUSE_URL"):
            continue
        try:
            from novafabric.cost import clickhouse_store  # noqa: PLC0415

            results = await asyncio.get_event_loop().run_in_executor(
                None, lambda: clickhouse_store.ingest_all_capsules(capsule_dir)
            )
            total = sum(n for n in results.values() if n > 0)
            if total > 0:
                logger.info(
                    "cost auto-ingest: %d new cost row(s) across %d run(s)",
                    total,
                    sum(1 for n in results.values() if n > 0),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("cost auto-ingest tick error: %s", exc)


def _calls_within(
    cdir: Path, bounds: tuple[int, int, int, int, int], *, required: bool = False
) -> list[dict[str, Any]]:
    """The logical model calls of one run, read within a request's *bounds* (ADR-0339).

    Raises:
        ComparisonTooLargeError: the run's ``model-calls.jsonl`` is over one of them.
    """
    from novafabric.capture.record_roles import logical_model_calls  # noqa: PLC0415
    from novafabric.diff._engine import ReadLimits  # noqa: PLC0415
    from novafabric.serve.run_detail_read import bounded_model_calls  # noqa: PLC0415

    return logical_model_calls(
        bounded_model_calls(cdir, ReadLimits(*bounds), required=required)
    )


def _calls_for_total(
    cdir: Path, bounds: tuple[int, int, int, int, int] | None
) -> list[dict[str, Any]]:
    """The logical model calls of one run, for a total that must not skip it silently.

    A run with no ``model-calls.jsonl`` has none.

    Raises:
        CapsuleEntryError: the file is present but refused or unreadable.
        OSError: the same, met while the size-bounded read opens or reads it.
        ComparisonTooLargeError: the file is over one of *bounds*.
    """
    from novafabric.capture.record_roles import read_logical_model_calls  # noqa: PLC0415

    if bounds is None:
        return read_logical_model_calls(cdir / "model-calls.jsonl", required=True)
    try:
        # The bounded reader reads a refused file as empty, so open it first.
        with open_capsule_file(cdir, "model-calls.jsonl", operation="cost report"):
            pass
    except FileNotFoundError:
        return []
    return _calls_within(cdir, bounds, required=True)


def _cost_report_from_capsules(
    capsule_dir: "Path",
    days: int,
    run_id: "str | None" = None,
    bounds: "tuple[int, int, int, int, int] | None" = None,
    unreadable: "list[str] | None" = None,
    dates: "RunDateStore | None" = None,
) -> "dict[str, Any]":
    """Aggregate per-model token usage straight from capsule ``model-calls.jsonl``.

    The DuckDB accumulator is the *cluster-scale* projection: it is fed by the
    NATS consumer and the collector app, both of which open it at ``:memory:``.
    Nothing writes the on-disk file, so in local mode the cost view reported
    ``$0.0000`` and ``0`` model calls no matter how much was actually spent —
    while every capsule already carried exact ``gen_ai.usage.*`` counts. Reading
    the capsules keeps the endpoint's promise that cost data is available with no
    external infrastructure, and uses the same source ``/api/runs`` reads.

    Returns the ``{model: {...}}`` shape of ``query_cost_report``. A run whose
    ``model-calls.jsonl`` is present but cannot be read is not in it; its id is
    added to *unreadable*, so the caller can say the total is incomplete. *dates* keeps
    when the runs ended from one call to the next.

    Raises:
        OSError: *capsule_dir* cannot be listed.
        TooManyCapsulesError: the window needs more capsules than one request reads.
        ComparisonTooLargeError: one run's ``model-calls.jsonl`` is over one of *bounds*.
    """
    import datetime as _dt

    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)
    from novafabric.cost.pricing_catalog import (  # noqa: PLC0415
        UNNAMED_MODEL,
        load_merged_catalog,
        tokens_incomplete,
        usd_cost_for_model_call_record,
    )

    agg: dict[str, dict[str, Any]] = {}
    if not capsule_dir.is_dir():
        return agg
    # The same catalog and per-call pricing as `nova cost estimate`.
    catalog = load_merged_catalog()
    # No link is followed: a linked capsule entry is never listed, and a linked
    # or special model-calls.jsonl is listed so that its refusal is counted.
    dirs = capsule_dirs_with_entry(capsule_dir, "model-calls.jsonl")
    if run_id:
        dirs = [d for d in dirs if d.name == run_id]
    since, dates = cutoff.timestamp(), dates or RunDateStore()
    for cdir in fallback_capsules_since(dirs, "model-calls.jsonl", since, dates):
        # ADR-0305: one entry per logical call, never one per wire attempt.
        try:
            records = _calls_for_total(cdir, bounds)
        except (CapsuleEntryError, OSError) as exc:
            # The regular file of a run that ended before the window holds no call of it.
            if is_capsule_regular_file(cdir, "model-calls.jsonl") and ended_before(
                [cdir], "model-calls.jsonl", since, dates
            ):
                continue
            logger.warning("cost report: model calls of run %s not read: %s", cdir.name, exc)
            if unreadable is not None:
                unreadable.append(cdir.name)
            continue
        for rec in records:
            started = rec.get("started_at") or ""
            try:
                when = _dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
            except ValueError:
                when = None
            if when is not None and when < cutoff:
                continue
            named = rec.get("gen_ai.response.model") or rec.get("gen_ai.request.model")
            # A call without a model name is still a call: its tokens count, and
            # with no recorded cost there is nothing to price it by.
            model = named if isinstance(named, str) and named else UNNAMED_MODEL
            usage = rec.get("nova.usage") or {}
            tok_in = int(
                rec.get("gen_ai.usage.input_tokens") or usage.get("input_tokens") or 0
            )
            tok_out = int(
                rec.get("gen_ai.usage.output_tokens") or usage.get("output_tokens") or 0
            )
            entry = agg.setdefault(
                model,
                {
                    "calls": 0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "cost_usd": 0.0,
                    "unpriced_calls": 0,
                    "calls_without_tokens": 0,
                },
            )
            entry["calls"] += 1
            # The token sums leave these out (or hold only part of them).
            entry["calls_without_tokens"] += tokens_incomplete(rec)
            entry["tokens_in"] += tok_in
            entry["tokens_out"] += tok_out
            cost = usd_cost_for_model_call_record(rec, catalog)
            if cost is None:
                entry["unpriced_calls"] += 1
            else:
                entry["cost_usd"] += cost

    for entry in agg.values():
        # An unpriced call adds $0.00, which is not the same claim as "this
        # call was free".  Callers must be able to tell the two apart, so record
        # it rather than let a zero pass for a measurement.
        entry["priced"] = not entry["unpriced_calls"]
        entry["cost_usd"] = round(entry["cost_usd"], 6)
        entry["estimated_tokens"] = entry["tokens_in"] + entry["tokens_out"]
    return agg


def _server_kg_path(capsule_dir: Path) -> Path:
    """The knowledge-graph store this server reads and writes."""
    env = os.environ.get("NOVA_KG_PATH")
    return Path(env) if env else (capsule_dir / ".nova" / "kg" / "nova_kg.kuzu")


def create_app(
    *,
    token: str,
    capsule_dir: Path,
    db_path: Path | None = None,
    static_dir: Path | None = None,
    static_mounted_by_caller: bool = False,
    csp_static_dir: Path | None = None,
    topology_enabled: bool = False,
    topology_louvain_resolution: float | None = None,
    extra_routers: Sequence[APIRouter] = (),
    max_diff_calls: int | None = None,
    max_diff_bytes: int | None = None,
    max_diff_concurrency: int | None = None,
    max_inflight_body_bytes: int | None = None,
    loopback_bind: bool = False,
    max_diff_values: int | None = None,
    max_diff_depth: int | None = None,
    max_diff_manifest_bytes: int | None = None,
    allowed_hosts: Sequence[str] | None = None,
    browser_sessions: BrowserSessions | None = None,
    hold_store: Path | None = None,
    console_read_enabled: bool = False,
) -> FastAPI:
    """Build the FastAPI app. Pure factory; no side effects beyond app creation.

    ``extra_routers`` are included after every built-in route but **before** the
    WebSocket catch-all (``/{ws_path:path}``). A router a caller includes after
    ``create_app`` returns is unreachable over WebSocket, because Starlette
    matches in registration order and the catch-all closes the socket (1011).
    ``nova serve`` passes the TV-5 router (``/api/tv5/ws``) here for that reason.

    ``static_mounted_by_caller`` exists because ``nova serve`` deliberately
    mounts the static site **after** ``create_app`` returns, so that routers
    added in between (TV-5) are registered before the ``/`` catch-all. Without
    this flag the factory sees ``static_dir=None``, registers a "dashboard
    static missing" route on ``/``, and — since Starlette matches routes in
    registration order — that route permanently shadows the real landing page
    the caller is about to mount. Callers that mount static themselves must
    pass ``True`` so the placeholder is never registered.

    ``allowed_hosts`` are the ``Host`` names answered beside the loopback ones
    (ADR-0340); ``None`` reads ``NOVAFABRIC_SERVE_ALLOWED_HOSTS``. A value that is
    not one host name or IP address raises ``AllowedHostError``.

    ``browser_sessions`` holds the link tickets and cookie sessions; ``nova
    serve`` passes its own so it can put a ticket in the links it prints.

    ``csp_static_dir`` is the directory whose inline-script hashes the
    Content-Security-Policy allows (issue #278). It defaults to ``static_dir``; a
    caller that mounts the site itself passes the directory it mounts, or the
    dashboard's inline scripts are blocked by the browser.

    ``console_read_enabled`` mounts the console's read operations (experimental).

    Raises ``MultiTenancyUnavailableError``, before anything else is done, when
    ``NOVAFABRIC_SERVE_TENANCY=multi`` (ADR-0229).
    """
    # Here as well as in the CLI, so an app built directly is refused the same way.
    assert_multi_tenant_ready()

    # *hold_store* is the capsule store as the operator wrote it. ``nova serve``
    # hands over a resolved ``capsule_dir``, which drops a store link, and what lies
    # beside either end of it binds every delete, also when its storage goes away.
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415

    hold_locations = HoldLocations(hold_store or capsule_dir, capsule_dir)

    _db_path = db_path  # capture for lifespan closure

    from novafabric.retention.deferred_scrub import DeferredScrub  # noqa: PLC0415

    # Rewrites the databases after deletes, off the request and once for many.
    deferred_scrub = DeferredScrub()

    # Per-app instance state. Both of these were module-level singletons, which
    # made every app in a process share one bus and one stats cache: an SSE
    # subscriber on app A received app B's runs, and /api/stats could serve app
    # B's counts for app A's capsule directory. Constructing them here is what
    # makes create_app() the isolated factory its docstring already claims.
    _run_bus = _RunEventBus()
    _stats_cache = _StatsCache()
    # #273: per app, like the cache — remembers each manifest's marker check.
    _incomplete_counter = IncompleteRunCounter()
    _seal_listing = SealListing()

    async def _seal_invalid_dirs(dirs: Iterable[Path]) -> set[str]:
        """Those of *dirs* whose seal does not verify, as the run lists judge it."""
        probes: list[dict[str, Any]] = [{"capsule_path": str(d)} for d in dict.fromkeys(dirs)]
        await asyncio.to_thread(_seal_listing.flag, probes)
        return {p["capsule_path"] for p in probes if p.get(SEAL_INVALID_FIELD)}

    def _seal_run_fields(dirs: Iterable[Path]) -> dict[str, Any]:
        """``seal_invalid_runs`` and ``seal_unchecked_count`` for *dirs*, when not empty.

        Bounded: the newest sealed directories are verified, the rest counted.
        Blocking, so call it off the event loop.
        """
        def _changed(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:  # removed since it was discovered
                return 0.0

        newest = sorted(dirs, key=_changed, reverse=True)
        invalid, unchecked = _seal_listing.invalid_among(str(d) for d in newest)
        fields: dict[str, Any] = {}
        if invalid:
            fields["seal_invalid_runs"] = sorted(Path(d).name for d in invalid)
        if unchecked:
            fields[SEAL_UNCHECKED_COUNT_FIELD] = unchecked
        return fields

    # Mutable holder so that topology startup hooks (defined later in the
    # topology_enabled block) are visible to _lifespan at runtime.  The
    # topology block populates these before the event loop ever calls _lifespan.
    _topo_hooks: dict[str, Any] = {
        "seed_fn": None,   # async () -> dict — set when topology_enabled
        "loop_fn": None,   # async () -> None — set when topology_enabled
    }

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:  # noqa: ARG001
        try:
            from novafabric.registry.service import list_assets
            count = len(list_assets(None, None, db_path=_db_path))
            if count == 0:
                from novafabric.registry.store import get_db_path

                logger.warning(
                    "Registry is empty — run `nova register <spec.yaml>` to add assets. "
                    "DB path: %s",
                    _db_path or get_db_path(),
                )
            else:
                logger.info("Registry loaded: %d asset(s) available.", count)
        except Exception:  # noqa: BLE001
            pass  # never block startup on a registry check failure

        # One WARNING when NOVA_CAPTURE_LEVEL makes OTLP trace ingest store content.
        from novafabric.serve.otlp_content_audit import (  # noqa: PLC0415
            warn_if_ingest_stores_content,
        )

        warn_if_ingest_stores_content(logger)

        # ClickHouse: auto-apply schema migrations when URL is configured.
        if os.environ.get("NOVA_CLICKHOUSE_URL"):
            try:
                from novafabric.cost.clickhouse_store import ensure_schema
                await asyncio.get_event_loop().run_in_executor(None, ensure_schema)
            except Exception as _exc:  # noqa: BLE001
                logger.warning("clickhouse: schema migration failed (non-fatal): %s", _exc)

        # Scale-S3: delegate startup indexing to CapsuleWatcher.
        try:
            _indexed = _get_watcher().ingest_all(trust_stamps=True)
            if _indexed:
                logger.info(
                    "runs index: indexed %d capsule(s) on startup [%s backend].",
                    _indexed, _get_watcher().backend_name(),
                )
        except Exception as _exc:  # noqa: BLE001
            logger.debug("runs index: startup build failed (non-fatal): %s", _exc)

        deferred_scrub.request_if_pending(_db_path)  # a server stopped before its scrub

        # Auto-seed topology from existing capsules on disk (if enabled).
        if _topo_hooks["seed_fn"] is not None:
            try:
                _tv5_pipe_at_startup = getattr(app.state, "tv5_layout_pipe", None)
                _seed_result = await _topo_hooks["seed_fn"](tv5_pipe=_tv5_pipe_at_startup)
                logger.info(
                    "topology: auto-seeded %d agent(s), %d edge(s) on startup",
                    _seed_result.get("agents_added", 0),
                    _seed_result.get("edges_added", 0),
                )
                _log_seed_omissions(_seed_result)
            except Exception as _exc:  # noqa: BLE001
                logger.warning("topology: startup seed failed: %s", _exc)

        # Start KG auto-ingest background task.  The loop itself is a no-op
        # until the KG store is initialised, so it is always safe to launch.
        _kg.start()
        _spkg.start()
        _kg_task = asyncio.create_task(
            _kg_auto_ingest_loop(), name="nova-serve-kg-auto-ingest"
        )
        # Start ClickHouse cost auto-ingest background task.  No-op when
        # NOVA_CLICKHOUSE_URL is not set.
        _cost_task = asyncio.create_task(
            _cost_auto_ingest_loop(capsule_dir), name="nova-serve-cost-auto-ingest"
        )
        # Start topology periodic re-seed loop (no-op when topology is disabled).
        _topo_task: asyncio.Task | None = None  # type: ignore[type-arg]
        if _topo_hooks["loop_fn"] is not None:
            _topo_task = asyncio.create_task(
                _topo_hooks["loop_fn"](), name="nova-serve-topology-auto-reseed"
            )

        # Stats-refresh / SSE-publish / incremental-index daemon thread. Started
        # here (not at app construction) and joined in the finally below, so its
        # lifetime is bounded by the app lifespan — see _stats_refresh_loop.
        _stats_stop = threading.Event()
        _refresh_thread = threading.Thread(
            target=_stats_refresh_loop, args=(_stats_stop,),
            daemon=True, name="nova-serve-stats-refresh",
        )
        _refresh_thread.start()
        from novafabric.registry.hold import registry_held_open  # noqa: PLC0415

        try:
            # Reads must go on when the volume fills up.
            with registry_held_open(_db_path):
                yield
        finally:
            # Stop the stats thread first so it is not mid-poll on the watcher.
            _stats_stop.set()
            _refresh_thread.join(timeout=5.0)
            try:
                _close_watcher_if_created()  # stop the watchdog Observer, if any
            except Exception:  # noqa: BLE001
                pass
            # Release the TV-5 layout ProcessPoolExecutor if topology was enabled.
            _tv5_pipe = getattr(app.state, "tv5_layout_pipe", None)
            if _tv5_pipe is not None:
                _close = getattr(_tv5_pipe, "close", None)
                if callable(_close):
                    try:
                        _close()
                    except Exception:  # noqa: BLE001
                        pass
            # A running KG worker finishes its capsule and closes the store.
            await asyncio.to_thread(deferred_scrub.drain, 30.0)
            await asyncio.to_thread(_kg.stop)
            await asyncio.to_thread(_spkg.stop)
            _bg_tasks = [_kg_task, _cost_task]
            if _topo_task is not None:
                _bg_tasks.append(_topo_task)
            for _t in _bg_tasks:
                _t.cancel()
                try:
                    await _t
                except asyncio.CancelledError:
                    pass

    hosts = resolve_allowed_hosts(allowed_hosts)
    app = FastAPI(
        title="NovaFabric — local dashboard (experimental)",
        version=_get_version(),
        description=(
            "Local dashboard API over the registry, lineage, and capsule files. "
            "A token is required; only health and this document (on a loopback "
            "server) answer without one. Some routes change state; the token's "
            "scope decides which ones it may call."
        ),
        docs_url=None,  # Swagger UI loads a CDN script; see routers/api_docs.py
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=_lifespan,
        # ADR-0228 D2: one app-level dependency enforces the scope table for
        # every route, including routers included after this factory returns
        # (TV-5). Declared here rather than per-route because ADR-0183 froze
        # this module's inline-route count, and because a central table is the
        # only form that can be tested for completeness. Default local posture
        # is unchanged (D4): the .serve-token holds `admin`.
        # Second: a report's place, after the scope check and the token check.
        dependencies=[
            Depends(build_authz_dependency(token)),
            Depends(
                unsent_reports_dependency(
                    shared=is_shared_server(
                        loopback_bind=loopback_bind,
                        listed_hosts=bool(hosts),
                    ),
                    # verify_token is defined below; this runs per request.
                    authenticate=lambda connection: verify_token(
                        t=connection.query_params.get("token"),
                        authorization=connection.headers.get("authorization"),
                    ),
                )
            ),
        ],
    )
    # Read by the HTTP guard below and by every WebSocket route (TV-5 included).
    app.state.allowed_hosts = hosts
    app.state.deferred_scrub = deferred_scrub

    # The bodies in hand together (default: on a shared server only). Added before
    # the per-request cap, so that the cap wraps it: a body over the cap is a 413,
    # busy or not.
    install_body_budget(
        app,
        resolve_max_inflight_body_bytes(
            max_inflight_body_bytes,
            shared=is_shared_server(
                loopback_bind=loopback_bind, listed_hosts=bool(app.state.allowed_hosts)
            ),
        ),
    )
    # Added first, so it is innermost: the host guard and the response headers
    # wrap its 413 like any other answer.
    app.add_middleware(BodyLimitMiddleware, limit=max_body_bytes())
    install_bounded_validation_errors(app)
    # Inside the session middleware, so that a signed-in dashboard page passes.
    if is_shared_server(
        loopback_bind=loopback_bind, listed_hosts=bool(app.state.allowed_hosts)
    ):
        app.add_middleware(OpenAPIGuard, server_token=token)

    # A dashboard page signs in with a cookie instead of a token in its link; inside
    # the host guard, so a refused Host never reaches the session store.
    sessions = browser_sessions or BrowserSessions(token)
    app.state.browser_sessions = sessions
    app.add_middleware(SessionCookieMiddleware, sessions=sessions)

    # CORS: none by default, since the dashboard is served from this origin. A development
    # dashboard on another loopback port is opted in (novafabric.serve.dev_cors).
    if dev_origins := dev_cors_origins():
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(dev_origins),
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["*"],
            allow_credentials=False,
        )

    # A required capsule file (capsule.yaml, a primary stream) that is present
    # but unusable (a link, FIFO, directory) fails the request: 422, never an
    # empty answer reported as success. The detail names the capsule-relative
    # file only, not the server path.
    @app.exception_handler(CapsuleRequiredFileError)
    async def capsule_file_unusable(
        request: Request, exc: CapsuleRequiredFileError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": f"capsule file {exc.rel} is present but cannot be used "
                "(a link, FIFO, directory or unreadable file); refused",
            },
        )

    # Any other capsule refusal (a symlink inside the capsule, which the Merkle
    # root, subjects and copies never follow; a file swapped for a FIFO or
    # device) is also 422, never a 500 and never a root over fewer files. The
    # detail names capsule-relative links only, never a server path.
    @app.exception_handler(CapsuleEntryError)
    async def capsule_entry_refused(request: Request, exc: CapsuleEntryError) -> JSONResponse:
        if isinstance(exc, CapsuleLinkError):
            shown = ", ".join(exc.links[:20]) or "a path component"
            detail = (
                f"the capsule holds {len(exc.links) or 1} symlink(s), which are never "
                f"followed: {shown}; refused"
            )
        else:
            detail = "a capsule file is not a regular file (a FIFO, socket or device); refused"
        return JSONResponse(status_code=422, content={"detail": detail})

    # A directory the server writes to is inside a sealed capsule. The detail
    # names no server path.
    @app.exception_handler(SealedCapsuleError)
    async def sealed_capsule_refused(
        request: Request, exc: SealedCapsuleError
    ) -> JSONResponse:
        logger.warning("refused: %s", exc)
        return JSONResponse(status_code=409, content={"detail": SEALED_DIRECTORY_REFUSAL})

    @app.exception_handler(TopLevelEntryRefusal)
    async def top_level_entry_refused(
        request: Request, exc: TopLevelEntryRefusal
    ) -> JSONResponse:
        detail = exc.detail if full_paths(request) else exc.detail_below_admin()
        return JSONResponse(status_code=exc.status_code, content={"detail": detail})

    @app.exception_handler(YamlLimitError)
    async def yaml_document_refused(request: Request, exc: YamlLimitError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    # A stored record that does not parse: 422 with a fixed text. The parser's error,
    # which can repeat what is stored, and the record's id are in the log only.
    @app.exception_handler(StoredRecordError)
    async def stored_record_refused(request: Request, exc: StoredRecordError) -> JSONResponse:
        detail = client_error_text(exc, where="reading a stored record", message=str(exc))
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(_BundleNotReadable)
    async def bundle_not_readable(request: Request, exc: _BundleNotReadable) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc), "valid": False})

    # A database file that is damaged, or is not SQLite at all: 503 naming the
    # cause, never a bare 500. Other database errors (locked, a bad query) are
    # not that, and stay as they were.
    @app.exception_handler(sqlite3.DatabaseError)
    async def database_damaged(request: Request, exc: sqlite3.DatabaseError) -> JSONResponse:
        name = getattr(exc, "sqlite_errorname", "")
        if not name.startswith(("SQLITE_NOTADB", "SQLITE_CORRUPT")):
            raise exc
        logger.error("damaged database while serving %s: %s", request.url.path, exc)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "a NovaFabric database file is damaged or is not a SQLite "
                "database, so this cannot be answered",
            },
        )

    # A YAML file the request needs (capsule.yaml) is damaged: 422 from any route
    # that does not answer for it itself. The parser's message holds server paths.
    @app.exception_handler(yaml.YAMLError)
    async def yaml_unreadable(request: Request, exc: yaml.YAMLError) -> JSONResponse:
        logger.warning("unreadable YAML while serving %s: %s", request.url.path, exc)
        return JSONResponse(
            status_code=422,
            content={
                "detail": "a YAML file this request needs (such as capsule.yaml) "
                "is damaged and cannot be read",
            },
        )

    # A name too long for the filesystem names nothing: 404, not a 500. Any other
    # OSError stays as it was.
    @app.exception_handler(OSError)
    async def name_too_long(request: Request, exc: OSError) -> JSONResponse:
        if exc.errno != errno.ENAMETOOLONG:
            raise exc
        return JSONResponse(status_code=404, content={"detail": "not found: name too long"})

    # A held run directory that is no longer the one resolved (ADR-0028 reads).
    @app.exception_handler(CapsuleRootChangedError)
    async def run_changed(request: Request, exc: CapsuleRootChangedError) -> JSONResponse:
        logger.warning("refused: %s", exc)
        return JSONResponse(status_code=409, content={"detail": RUN_CHANGED})

    # ---------- middleware ----------

    @app.middleware("http")
    async def hold_run_directories(request: Request, call_next):  # type: ignore[no-untyped-def]
        # Every route that resolves a run holds that directory until it has answered.
        with holding_capsules() as changed:
            try:
                response = await call_next(request)
            except Exception:
                if not changed():
                    raise
                logger.warning("refused: a run changed while it was read", exc_info=True)
            else:
                if not changed():
                    return response
            return JSONResponse(status_code=409, content={"detail": RUN_CHANGED})

    @app.middleware("http")
    async def host_header_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        # DNS-rebinding defence: only loopback names and listed hosts (ADR-0340).
        if not is_allowed_host(request.headers.getlist("host"), app.state.allowed_hosts):
            return JSONResponse(
                status_code=403,
                content={"error": "host_not_localhost", "host": request.headers.get("host")},
            )
        return await call_next(request)

    # Issue #278: script-src with the hashes of the inline scripts actually served,
    # computed once here (a rebuilt bundle takes effect on restart).
    _csp_hashes = _csp.inline_script_hashes(
        csp_static_dir if csp_static_dir is not None else static_dir
    )
    dashboard_csp = _csp.build_content_security_policy(_csp_hashes)

    @app.middleware("http")
    async def request_bounds(request: Request, call_next):  # type: ignore[no-untyped-def]
        # For reads made where the request is not at hand (the manifest lookup).
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        token = _request_bounds.set(bounds)
        try:
            return await call_next(request)
        finally:
            _request_bounds.reset(token)

    # Added last, so outermost: it sees each body as the server is about to.
    app.add_middleware(UnsentReportsMiddleware)

    # ---------- auth dependency ----------

    #: The server token's audit fingerprint, computed once (see token_fingerprint).
    server_token_fp = token_fingerprint(token)
    # One Sigstore signing at a time, off the event loop; further ones are refused.
    sigstore_signers = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-sigstore")
    sigstore_signing: asyncio.Future[tuple[dict[str, Any], Path]] | None = None
    sigstore_signing_capsule: Path | None = None  # of the signing above
    # Likewise for verification, apart, so a signing that hangs does not stop it.
    sigstore_verifiers = ContextThreadPoolExecutor(
        max_workers=1, thread_name_prefix="nova-sigstore-v"
    )
    sigstore_verifying: asyncio.Future[SigstoreVerificationResult] | None = None
    # A bad NOVAFABRIC_REDACT_TIME_LIMIT stops the start, not the first redaction.
    redact_time_limit = resolve_time_limit()
    # Capsules a redaction is running on (``POST /api/runs/{run_id}/redact``).
    _redactions_running: set[str] = set()
    _redactions_lock = threading.Lock()
    # One trust root fetch at a time; whoever needs it meanwhile waits for that one.
    sigstore_fetchers = ContextThreadPoolExecutor(
        max_workers=1, thread_name_prefix="nova-sigstore-f"
    )
    sigstore_fetching: asyncio.Future[None] | None = None
    diff_concurrency = resolve_max_diff_concurrency(max_diff_concurrency, shared=False)
    diff_slots = DiffSlots()
    # What was set explicitly; the defaults are added per request (ADR-0339). The
    # caller says whether it binds loopback only; unsaid means shared.
    diff_configured = (
        resolve_max_diff_calls(max_diff_calls, shared=False),
        resolve_max_diff_bytes(max_diff_bytes, shared=False),
        resolve_max_diff_values(max_diff_values, shared=False),
        resolve_max_diff_depth(max_diff_depth, shared=False),
        resolve_max_diff_manifest_bytes(max_diff_manifest_bytes, shared=False),
    )
    diff_shared = is_shared_server(
        loopback_bind=loopback_bind, listed_hosts=bool(app.state.allowed_hosts)
    )
    # Bounded and paged reads of a run's detail: off the event loop, and one at a
    # time, so that their memory does not add up.
    run_reads = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-run-read")
    # RO-Crate exports hold a whole capsule and its ZIP in memory: one at a time too.
    rocrate_exports = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-rocrate")
    # Evidence Bundles (a read can take a whole archive) and graph queries (each waits
    # for the one graph worker) have their own threads, so that many of either leave the
    # shared pool to the other routes.
    evidence_reads = ContextThreadPoolExecutor(max_workers=4, thread_name_prefix="nova-evidence")
    graph_reads = ContextThreadPoolExecutor(max_workers=8, thread_name_prefix="nova-graph")
    # Validations apart from the run reads, which a long one would stall.
    validations = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-validate")
    # A replay re-checks stored schemas for up to a minute: off the event loop, and
    # a few at once, so one slow capsule does not hold back every other replay.
    replays = ContextThreadPoolExecutor(max_workers=4, thread_name_prefix="nova-replay")

    # An erasure waits for whoever uses dek.db, up to 30 s at a time. One at a time: a
    # second request for the same subject must find the outcome of the first.
    erasures = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-erasure")

    def _off_the_loop(endpoint: Callable[..., Any]) -> Callable[..., Any]:
        """Run an erasure route in the thread of the erasures.

        The whole handler, so that an erasure whose request is cancelled is still recorded.
        """

        @functools.wraps(endpoint)
        async def run(**call: Any) -> Any:
            return await asyncio.get_running_loop().run_in_executor(
                erasures, functools.partial(copy_context().run, endpoint, **call)
            )

        return run

    async def _run_replay(engine: ReplayEngine) -> ReplayResult:
        from novafabric.replay._replayability import entry_files_unread  # noqa: PLC0415

        def run() -> ReplayResult:
            with entry_files_unread():
                return engine.run()

        return await asyncio.get_running_loop().run_in_executor(
            replays, copy_context().run, run
        )

    async def _hold_to_run_limits(cdir: Path, request: Request) -> None:
        """413 for a run too large for a route that loads it whole (ADR-0339).

        The limits and defaults of the run detail; none on a local server unless set.
        """
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        if bounds is None:
            return
        from novafabric.diff._engine import (  # noqa: PLC0415
            ComparisonTooLargeError,
            ReadLimits,
        )
        from novafabric.serve.run_detail_read import check_run  # noqa: PLC0415

        try:
            await asyncio.get_running_loop().run_in_executor(
                run_reads, check_run, cdir, ReadLimits(*bounds)
            )
        except ComparisonTooLargeError as exc:
            message = whole_run_detail(exc.measure, exc.limit, exc.found, exc.file)
            raise HTTPException(status_code=413, detail=message) from exc

    async def _hold_lineage_to_limits(
        cdir: Path, request: Request, *, manifest: bool = False
    ) -> None:
        """413 for a ``lineage.jsonl`` too large for a route that loads it whole (ADR-0339).

        The route answers nothing from part of the file: a graph or an event built
        from the first edges would read as that of the run.
        """
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        if bounds is None:
            return
        from novafabric.diff._engine import (  # noqa: PLC0415
            ComparisonTooLargeError,
            ReadLimits,
        )
        from novafabric.serve.run_detail_read import check_lineage  # noqa: PLC0415

        try:
            await asyncio.get_running_loop().run_in_executor(
                run_reads,
                functools.partial(
                    check_lineage, cdir, ReadLimits(*bounds), manifest=manifest
                ),
            )
        except ComparisonTooLargeError as exc:
            over = whole_file_detail(exc.measure, exc.limit, exc.file or "lineage.jsonl")
            raise HTTPException(status_code=413, detail=f"Not done: {over}") from exc

    async def _proof_within_limits(cdir: Path, request: Request) -> dict[str, Any]:
        """The redaction proof, read within the request's limits; 413 over them."""
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        if bounds is None:
            return await off_loop.one_at_a_time(_proof_document, cdir)
        from novafabric.diff._engine import ComparisonTooLargeError  # noqa: PLC0415

        try:
            return await asyncio.get_running_loop().run_in_executor(
                run_reads, _proof_document, cdir, bounds
            )
        except ComparisonTooLargeError as exc:
            raise _proof_refused(exc.measure, exc.limit) from exc

    def _proof_refused(measure: str, limit: int) -> HTTPException:
        if measure == "depth":  # as a proof too deep to parse is answered
            return HTTPException(status_code=422, detail=_UNUSABLE_PROOF_DETAIL)
        over = whole_file_detail(measure, limit, "redaction-proof.json")
        return HTTPException(status_code=413, detail=f"Not done: {over}")

    async def _hold_proof_to_limits(cdir: Path, request: Request) -> None:
        """Refuse an over-limit redaction proof before a route that parses it (ADR-0339).

        A missing, linked or unreadable proof is left to the route to report.
        """
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        if bounds is None:
            return
        from novafabric.diff._engine import (  # noqa: PLC0415
            ComparisonTooLargeError,
            ReadLimits,
        )
        from novafabric.serve.run_detail_read import read_bounded_file  # noqa: PLC0415

        def check() -> None:  # returns nothing, so the bytes are not held
            read_bounded_file(cdir, "redaction-proof.json", ReadLimits(*bounds))

        try:
            await asyncio.get_running_loop().run_in_executor(run_reads, check)
        except ComparisonTooLargeError as exc:
            raise _proof_refused(exc.measure, exc.limit) from exc
        except (OSError, CapsuleEntryError):
            return

    async def _hold_files_to_limits(
        cdir: Path, request: Request, names: Callable[[], list[str]] | list[str]
    ) -> None:
        """413 for a capsule file too large for a route that loads it whole (ADR-0339).

        *names* are capsule-relative; a callable lists them off the event loop.
        """
        await _hold_files_to_bounds(
            cdir, read_bounds(diff_configured, shared=diff_shared, headers=request.headers), names
        )

    async def _hold_files_to_bounds(
        cdir: Path,
        bounds: tuple[int, int, int, int, int] | None,
        names: Callable[[], list[str]] | list[str],
    ) -> None:
        if bounds is None:
            return
        from novafabric.diff._engine import ComparisonTooLargeError  # noqa: PLC0415
        from novafabric.serve.run_detail_read import check_files  # noqa: PLC0415

        limits = _read_limits(bounds)

        def check() -> None:
            check_files(cdir, limits, names() if callable(names) else names)

        try:
            await asyncio.get_running_loop().run_in_executor(run_reads, check)
        except ComparisonTooLargeError as exc:
            over = whole_file_detail(exc.measure, exc.limit, exc.file or "a capsule file")
            raise HTTPException(status_code=413, detail=f"Not done: {over}") from exc

    def _whole_or_413(rows: Sized, what: str) -> None:
        """413 for more rows than one answer holds, for a bare array that cannot say it is cut."""
        most = _reports.MAX_REPORT_ROWS
        if len(rows) > most:
            raise HTTPException(
                status_code=413,
                detail=f"more than {most:,} {what}: no part of them is returned",
            )

    def _byte_limit(bounds: tuple[int, int, int, int, int] | None) -> int | None:
        """The byte limit of *bounds*, ``None`` when bytes are not limited.

        ``read_bounds`` fills an unset limit with ``sys.maxsize``, which a read of
        one byte more than the limit cannot take.
        """
        return None if bounds is None or bounds[1] == sys.maxsize else bounds[1]

    def _audit_scan(engine_args: dict[str, Any], request: Request) -> AuditReport:
        """One compliance audit, each record held to the request's byte limit (ADR-0339)."""
        from novafabric.compliance.audit.engine import (  # noqa: PLC0415
            AuditEngine,
            AuditRecordTooLargeError,
        )

        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        engine = AuditEngine(**engine_args, max_record_bytes=_byte_limit(bounds))
        try:
            return engine.scan()
        except AuditRecordTooLargeError as exc:
            over = whole_file_detail("bytes", exc.limit, f"a record of {exc.name}")
            raise HTTPException(status_code=413, detail=f"Not done: {over}") from exc

    def _lineage_scan(request: Request) -> LineageScan:
        """A scan of the runs' lineage files, limited as the run reads are (ADR-0339)."""
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        return LineageScan(bounded=bounds is not None)

    def _lineage_too_large(exc: LineageAnswerTooLargeError, run_id: str) -> HTTPException:
        command = nova_command(
            "nova run lineage", run_id, options=[("--spool-dir", gap("capsule_dir"))]
        )
        return HTTPException(
            status_code=413,
            detail=f"Not done: the matching lineage edges are over {exc.limit:,} bytes, the "
            f"API limit of one answer. `{command}` has no such limit.",
        )

    # ---------- request-supplied filesystem paths (serve.paths allowlist) ----------

    if os.environ.get(_serve_paths.LEGACY_ALLOW_ANY_ENV, "").strip():
        logger.warning(
            "%s is set but no longer honoured: request-supplied paths are confined "
            "to allowlisted roots; list extra directories in %s",
            _serve_paths.LEGACY_ALLOW_ANY_ENV,
            _serve_paths.PATH_ROOTS_ENV,
        )

    def _confine_read(candidate: str | Path) -> Path:
        """A source the request asks the server to read: the read roots minus secrets."""
        return _confine_path(candidate, lambda c: _serve_paths.confine_read(c, capsule_dir))

    def _confine_key(candidate: str | Path) -> Path:
        """A signing key/certificate the request names: key material allowed, no other secret."""
        return _confine_path(candidate, lambda c: _serve_paths.confine_key(c, capsule_dir))

    def _refuse_held_file(
        path: Path, *, instead: str, capsule: Path | None = None
    ) -> None:
        """409 when a legal hold or WORM lock keeps the file at *path* as it is."""
        from novafabric.capsule._held import replace_blocked  # noqa: PLC0415

        blocked = replace_blocked(path, capsule=capsule, locations=hold_locations)
        if blocked is None:
            return
        text = change_refusal(blocked, where="replacing a file of a capsule")
        raise HTTPException(
            status_code=409,
            detail=f"{text} {path.name} is already in the capsule. "
            f"Nothing was written. {instead}",
        )

    def _confine_write(candidate: str | Path, *, directory: bool = False) -> Path:
        """A path the request asks the server to write: the export/evidence dirs only.

        Never a file a capsule's seal covers or a hold keeps, nor a directory in a
        sealed capsule.
        Unless the route writes a *directory*, never a folder either: a write root that
        does not exist yet, or a folder above one, would be created as a file, and refuse
        every later export.
        """
        from novafabric.cli._sealed_output import (  # noqa: PLC0415
            sealed_directory_reason,
            sealed_output_reason,
        )

        target = _confine_path(
            candidate, lambda c: _serve_paths.confine(c, _serve_paths.write_roots())
        )
        reason = sealed_output_reason(target) or (
            sealed_directory_reason(target) if target.is_dir() else None
        )
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
        if not directory and (
            target.is_dir()
            or any(root.is_relative_to(target) for root in _serve_paths.write_roots())
        ):
            raise HTTPException(
                status_code=400, detail="path names a folder; name a file inside it"
            )
        if not directory:
            _refuse_held_file(target, instead="Name a path outside the capsule.")
        return target

    def _confine_bundle(candidate: str, run_id: str) -> Path:
        """Where a request may write the bundle of *run_id*; 409 on another bundle's name."""
        from novafabric.serve.evidence_verify import bundle_output_refusal  # noqa: PLC0415

        target = _confine_write(candidate)
        refusal = bundle_output_refusal(target, run_id, _nf_paths.evidence_dir())
        if refusal is not None:
            raise HTTPException(status_code=409, detail=refusal)
        return target

    def _folder_of(run: str) -> str:
        """The directory of run *run*, for a recorded command that takes one; else a gap."""
        if run:
            try:
                return str(_resolve_capsule(run, capsule_dir))
            except (HTTPException, OSError, ValueError):
                pass  # the handler answers why; the record shows what is still missing
        return gap("capsule_dir")

    def _of_run(name: str, *, options: Sequence[Option] = ()) -> Describe:
        """Record ``run_id`` and the command *name* with that run's directory."""
        return lambda call: (
            named(call.get("body"), "run_id"),
            nova_argv(name, _folder_of(sent(call, "run_id")), options=options),
        )

    def _of_capsule_path(name: str, *, require_manifest: bool = True) -> Describe:
        """Record ``capsule_path`` and the command *name* with the directory it means.

        A bare id means what it means to :func:`_capsule_target`; a path stays as sent.
        """

        def describe(call: Call) -> tuple[dict[str, Any], list[str]]:
            shown = sent(call, "capsule_path")
            if "/" not in shown:
                try:
                    shown = str(_capsule_target(shown, require_manifest=require_manifest))
                except (HTTPException, OSError, ValueError):
                    shown = gap("capsule_dir")
            return named(call.get("body"), "capsule_path"), nova_argv(name, shown)

        return describe

    def _capsule_target(capsule_path_str: str, *, require_manifest: bool = True) -> Path:
        """Resolve a ``capsule_path`` field: a bare run id, or a confined directory path.

        A bare id (no ``/``) names a capsule under the server's capsule dir, as it
        always did, and must be one safe path segment (never ``.``, ``..``, ``\\``,
        NUL or a control character; 400 otherwise). Anything else is a filesystem
        path and goes through the read allowlist, then must be a directory.
        """
        if "/" not in capsule_path_str:
            if not is_safe_path_segment(capsule_path_str):
                raise HTTPException(status_code=400, detail="invalid capsule_path")
            if require_manifest:
                return _resolve_capsule(capsule_path_str, capsule_dir)
            target = _confine_read(capsule_dir / capsule_path_str)
        else:
            target = _confine_read(capsule_path_str)
        if not target.is_dir():
            raise HTTPException(
                status_code=404, detail=f"Directory not found: {capsule_path_str}"
            )
        return hold_capsule(_refuse_top_level_links(target))

    def _profile_arg(profile: object) -> str:
        """A compliance profile a request names: a built-in id, or a confined YAML path.

        ``load_profile`` treats anything that is not a built-in id as a file
        path. Unconfined, a read-scope ``?profile=/etc/...`` was an existence and
        parse oracle for any file the server user can read.
        """
        from novafabric.compliance.audit.loader import list_profiles  # noqa: PLC0415

        text = str(profile)
        if text in list_profiles():
            return text
        return str(_confine_read(text))

    def verify_token(
        t: str | None = Query(default=None, alias="token"),
        authorization: str | None = Header(default=None),
    ) -> str:
        # Bearer-first: when an Authorization header is present it is authoritative.
        # ``t`` never arrives over HTTP: refuse_query_token strips ?token= from every
        # request before routing.
        candidate = extract_bearer(authorization) or t
        if not candidate:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing or invalid token",
            )
        if _consteq(candidate, token):
            # A digest, never a slice of the token: this value is written to the
            # audit log and exported to the SIEM as `user.uid`.
            return server_token_fp
        # ADR-0252: a token minted by POST /api/admin/tokens used to get 401 on
        # every endpoint — the endpoint said "save this token" for a credential
        # that worked nowhere. Checked only after the server token misses, so the
        # common path still does zero IO.
        issued = token_store.find_active(candidate)
        if issued is not None:
            return str(issued.get("fingerprint", ""))[:8]
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing or invalid token",
        )

    # The same check, run first.
    install_serve_admission(app, verify_token)
    record_call = mutation_recorder(verify_token)
    record_refusal = refusal_recorder(verify_token)

    # ---------- routes ----------

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        # Health is unauthenticated by design — useful for probes and the connect
        # form — so without a credential it says only that it is up, and its version.
        if not may_read(request.headers.get("authorization"), token):
            return {"ok": True, "version": _get_version()}
        import shutil

        # Extended system health — each check is wrapped so one failure never breaks the response.
        # The backend this process actually reads: `nova serve` opens its registry
        # with registry.store.get_connection, which is always SQLite (`db_path`
        # below). It used to read NOVAFABRIC_DB_URL just to print "postgres" — a
        # URL this process never connects to. Server mode (`nova server`) reports
        # its own Postgres backend on its health route.
        backend_type = "sqlite"

        try:
            from novafabric.registry.store import get_db_path as _resolved_registry_db

            # The same resolution the connection uses ($NOVAFABRIC_DB_PATH, then
            # $NOVAFABRIC_HOME), so the health panel names the file actually read.
            resolved_db_path = str(db_path or _resolved_registry_db())
            # Home-relative, never the absolute path with the user's home
            # directory in it (review serve-15). Outside home, admin only.
            short = shown_path(resolved_db_path, full=False)
            admin = may_see_paths(request.headers.get("authorization"), token)
            if short.startswith("~") or not admin:
                resolved_db_path = short
        except Exception:  # noqa: BLE001
            resolved_db_path = ""

        try:
            keystore_ok = _nf_paths.keys_dir().exists()
        except Exception:  # noqa: BLE001
            keystore_ok = False

        try:
            opa_available = shutil.which("opa") is not None
        except Exception:  # noqa: BLE001
            opa_available = False

        try:
            from novafabric.trust.novaseal.config import load_signing_profile  # noqa: PLC0415
            novaseal_configured = load_signing_profile() is not None
        except Exception:  # noqa: BLE001
            novaseal_configured = False

        return {
            "ok": True,
            "service": "nova-serve",
            "version": _get_version(),
            "experimental": True,
            "docs": "/api/docs",
            "backend_type": backend_type,
            "db_path": resolved_db_path,
            "keystore_ok": keystore_ok,
            "opa_available": opa_available,
            "novaseal_configured": novaseal_configured,
            "schema_version": "0.1.0",
        }

    # ---------- self-observability surface (ADR-0182, experimental) ----------
    # /livez + /readyz probe endpoints (unauthenticated, like /api/health) and
    # /metrics behind the existing serve token. /api/health above is unchanged
    # as the compatibility alias. Helpers shared with the server app.
    from novafabric.buildinfo import detect_build_sha_source  # noqa: PLC0415
    from novafabric.server.observability import (  # noqa: PLC0415
        CHECK_SKIPPED,
        check_migrations_sqlite,
        check_sqlite_db,
        detect_git_sha,
        install_http_metrics_middleware,
        livez_payload,
        maybe_http_metrics,
        metrics_response,
        readiness_response,
        resolve_route_template,
        storage_checks,
    )

    # The [serve] extra has no prometheus-client, so its absence is no fault here.
    _http_metrics = maybe_http_metrics("serve", expected=False)
    if _http_metrics is not None:
        app.state.http_metrics = _http_metrics
        install_http_metrics_middleware(app, _http_metrics)

    # Phase 2 of retiring ``?token=`` on plain HTTP routes (ADR-0228; phase 1, the
    # ``Deprecation`` header, shipped in v0.110.0): the ``token`` parameter is removed
    # before routing, the event-stream routes included, so no dependency can
    # authenticate with it. A request refused only for that reason gets a 401 that says so (RFC 6750
    # §3 ``invalid_request``) and is counted (``nova_query_token_requests_total``), or
    # logged at most once per interval without prometheus-client. Page loads such as
    # ``/dashboard?token=`` are unaffected: the SPA only removes the token there.
    # -inf, not 0.0: time.monotonic() counts from boot, so a host up for less than
    # the interval (a fresh CI runner or node) would otherwise never log the first use.
    _query_token_last_log = [float("-inf")]

    @app.middleware("http")
    async def refuse_query_token(request: Request, call_next):  # type: ignore[no-untyped-def]
        stripped, found = strip_query_token(request.scope.get("query_string", b""))
        if not found or _routes_to_a_mount(request):
            # A static page (``/dashboard?token=``) never authenticates, and its
            # trailing-slash redirect keeps the query for the browser app to clean up.
            return await call_next(request)
        request.scope["query_string"] = stripped
        response = await call_next(request)
        if (
            response.status_code != status.HTTP_401_UNAUTHORIZED
            or extract_bearer(request.headers.get("authorization")) is not None
        ):
            return response
        route = resolve_route_template(request.scope)
        try:
            if _http_metrics is not None:
                _http_metrics.observe_query_token(route)
            else:
                now = time.monotonic()
                if now - _query_token_last_log[0] >= _QUERY_TOKEN_LOG_INTERVAL_S:
                    _query_token_last_log[0] = now
                    logger.warning(
                        "refused ?token= on %s; send Authorization: Bearer", route
                    )
        except Exception:  # noqa: BLE001 — observing must never break the request
            logger.debug("query-token observation failed", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": QUERY_TOKEN_REFUSED},
            headers={
                "WWW-Authenticate": 'Bearer error="invalid_request", '
                'error_description="query-string token not accepted; use the '
                'Authorization header"'
            },
        )

    # Added after every other middleware, so it wraps them: the host guard's 403 and the
    # query-token 401 carry the headers like a route's answer. It also answers an
    # unhandled exception, which no middleware sees.
    install_security_headers(app, content_security_policy=dashboard_csp)

    @app.get("/livez", include_in_schema=False)
    async def livez() -> dict[str, str]:
        return livez_payload()

    def _written_paths() -> list[Path]:
        from novafabric.audit import resolve_audit_log_path  # noqa: PLC0415
        from novafabric.registry.store import get_db_path  # noqa: PLC0415

        paths = [(db_path or get_db_path()).parent, resolve_audit_log_path()]
        # The dashboard may serve a store it can only read: then a full or read-only
        # volume there stops nothing.
        if os.access(capsule_dir, os.W_OK):
            paths.append(capsule_dir)
        return paths

    _storage_checks = storage_checks(_written_paths)

    # Not async: the checks wait for a file or a volume, and on the event loop that
    # would hold up /livez too, which gets the pod killed.
    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        # metrics= feeds nova_readyz_check_status{app="serve"} (audit L4); it
        # is None without prometheus_client, which is the existing no-op.
        return readiness_response(
            {
                "db": lambda: check_sqlite_db(db_path),
                "migrations": lambda: check_migrations_sqlite(db_path),
                **_storage_checks,
                # serve has no object-store configuration surface — spec: skipped.
                "object_store": lambda: CHECK_SKIPPED,
            },
            metrics=_http_metrics,
        )

    @app.get("/metrics", include_in_schema=False, dependencies=[Depends(verify_token)])
    async def metrics_endpoint() -> Response:
        return metrics_response(_http_metrics)

    def _compute_stats() -> dict[str, Any]:
        """Compute fresh aggregate stats. May be called from background thread."""
        from novafabric.registry.runs_cache import count_cached_runs  # noqa: PLC0415
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415
        from novafabric.serve.aggregates import (  # noqa: PLC0415
            AggregateCondition,
            computable,
            refuse,
        )

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            cached = count_cached_runs(conn)
            run_count: int | None
            failed_count: int | None
            incomplete_count: int | None
            if cached > 0:
                # Fast path: query the index (O(1) SQL).
                run_count = conn.execute("SELECT COUNT(*) FROM runs_cache").fetchone()[0]
                failed_count = conn.execute(
                    "SELECT COUNT(*) FROM runs_cache WHERE status != 'success'"
                ).fetchone()[0]
                # ADR-0234 D2: an index behind the disk undercounts. A directory
                # listing (no manifest parsing) is enough to tell.
                listed = discover_capsule_dirs(capsule_dir)
                on_disk = len(listed)
                if on_disk > int(run_count or 0):
                    verdict = refuse(
                        AggregateCondition.TRUNCATED_SOURCE,
                        reason=(
                            f"the runs index holds {run_count} of the {on_disk} capsules "
                            "on disk, so run counts from it would undercount"
                        ),
                        remedy=(
                            "wait for the index to catch up after a capture, or rebuild "
                            "it: Infra → Maintenance → reindex runs"
                        ),
                        indexed=run_count,
                        on_disk=on_disk,
                    )
                    # #273: the incomplete count is refused with the run counts —
                    # it would count capsules the run list does not show yet.
                    run_count = failed_count = incomplete_count = None
                else:
                    verdict = computable(run_count, source="runs_cache")
                    # #273: the index holds no metadata, so the capsules are read
                    # (byte pre-filter, as the runs-index run list does; bounded).
                    incomplete_count = _incomplete_counter.count(listed)
            elif cut := fallback_truncation(discover_capsule_dirs(capsule_dir)):
                # ADR-0234 D2: counting only the capsules one refresh reads would
                # undercount, so none are read and no count is stated.
                verdict = refuse(
                    AggregateCondition.TRUNCATED_SOURCE,
                    reason=(
                        f"there is no runs index, and the {cut.on_disk} capsules on "
                        f"disk are more than the {cut.read} read without one"
                    ),
                    remedy=cut.as_dict()["remedy"],
                    on_disk=cut.on_disk,
                )
                run_count = failed_count = incomplete_count = None
            else:
                # Fallback: disk scan (first startup before index is built).
                summaries = list_run_summaries(capsule_dir)
                run_count = len(summaries)
                failed_count = sum(1 for s in summaries if s.get("status") != "success")
                # #273: from the parsed manifests, as the filesystem run list flags them.
                incomplete_count = sum(
                    1 for s in summaries if s.get(CAPTURE_INCOMPLETE_FIELD) is True
                )
                verdict = computable(run_count, source="capsule_scan")

            asset_count = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
            pending_count = conn.execute(
                "SELECT COUNT(*) FROM assets WHERE status = 'staging'"
            ).fetchone()[0]
            production_count = conn.execute(
                "SELECT COUNT(*) FROM assets WHERE status = 'production'"
            ).fetchone()[0]
        finally:
            conn.close()

        return {
            # ``None`` (never 0) when the verdict refuses — absent is not zero.
            "run_count": run_count,
            "failed_run_count": failed_count,
            "passed_run_count": (
                run_count - failed_count
                if run_count is not None and failed_count is not None
                else None
            ),
            "aggregate": verdict.as_dict(),
            # #273: captures that stopped part way (``capture_incomplete`` on the
            # run list). They are also in the counts above, by recorded status.
            # ``None`` with the run counts on a refusal, and while a large store
            # has not been checked in full yet.
            "incomplete_run_count": incomplete_count,
            "asset_count": asset_count,
            "pending_eval_count": pending_count,
            "production_asset_count": production_count,
        }

    # Scale-S3: one CapsuleWatcher instance for the full app lifetime —
    # constructed on FIRST USE, not here.
    #
    # WatchdogBackend opens an OS-level inotify watch and starts an observer
    # thread in its constructor (deliberately: poll_once only drains the event
    # queue, so a watch that starts late misses everything created before it).
    # That construction cannot move, but it must not happen at create_app()
    # time: _watcher is only ever touched inside _lifespan and
    # _stats_refresh_loop, and _lifespan closes it — so a TestClient used
    # WITHOUT its context manager never ran the lifespan and therefore never
    # closed a watcher it had nonetheless created.
    #
    # The suite creates thousands of apps that way. Each leaked one inotify
    # instance and one observer thread. Two consequences, one cause: the box's
    # 512 inotify instances ran out (OSError EMFILE across the serve tier),
    # and the accumulated threads eventually starved an xdist worker of C
    # stack during pydantic-core's deeply-recursive schema generation,
    # SEGFAULTING the worker. pytest then blamed whichever test was running,
    # so this presented for weeks as an unreproducible flake in unrelated
    # tests.
    #
    # _stats_refresh_loop already carries this exact rule for its own thread.
    # This applies it to the watcher.
    _watcher_holder: list[Any] = []

    # Resolved now, not on first use: a bad NOVA_WATCHER_BACKEND/_INTERVAL
    # raises WatcherConfigError here, at startup, instead of inside the
    # background refresh loop that swallows every exception (audit L27). This
    # is pure env parsing — no observer, no IO.
    from novafabric.serve.capsule_watcher import (  # noqa: PLC0415
        resolve_watcher_settings as _resolve_watcher_settings,
    )

    _watcher_settings = _resolve_watcher_settings()

    def _get_watcher() -> Any:
        """Construct the CapsuleWatcher on first use, once per app."""
        if not _watcher_holder:
            from novafabric.serve.capsule_watcher import (  # noqa: PLC0415
                CapsuleWatcher as _CapsuleWatcher,
            )

            _watcher_holder.append(
                _CapsuleWatcher(
                    capsule_dir,
                    db_path=_db_path,
                    backend=_watcher_settings.backend,
                    interval=_watcher_settings.interval,
                )
            )
        return _watcher_holder[0]

    def _close_watcher_if_created() -> None:
        """Close only a watcher that was actually built — never build one to close it."""
        if _watcher_holder:
            _watcher_holder[0].close()

    def _stats_refresh_loop(stop: threading.Event) -> None:  # runs in a daemon thread
        """Refresh stats cache every 30 s and publish new runs to the SSE bus.

        Also performs incremental runs-index updates so the /api/runs index
        stays current without full O(N) disk scans on every API call.

        Exits promptly when *stop* is set. The thread is started and stopped by
        the app lifespan (see ``_lifespan``) — it does **not** start at app
        construction time, so a ``TestClient`` used without its context manager
        (no lifespan) never spawns it, which keeps the test suite from
        accumulating one un-joined daemon thread per ``create_app()``.
        """
        from novafabric.serve.new_run_tracker import NewRunTracker  # noqa: PLC0415

        _tracker = NewRunTracker()
        # Two steps, each with its own failure log: a stats error that keeps
        # recurring must not leave the runs index stale, or the reverse.
        _stats_failures = _RefreshFailureLog("stats refresh")
        _index_failures = _RefreshFailureLog("runs index refresh")
        while not stop.is_set():
            try:
                data = _compute_stats()
                _stats_cache.set(data)
                _stats_failures.succeeded()
            except Exception as exc:  # noqa: BLE001 — the loop must keep running
                # A silent `pass` left the SSE stream and runs index stale with no
                # trace (review serve-11).
                _stats_failures.failed(exc)
            try:
                # Scale-S3: incremental index update via CapsuleWatcher.
                _get_watcher().poll_once()
                # Watermark-based new-run detection: per-tick cost is bounded
                # by rows at/after the newest seen timestamp, not index size.
                from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415
                _conn = get_connection(db_path)
                init_schema(_conn)
                try:
                    for r in _tracker.poll(_conn):
                        _run_bus.publish(r)
                finally:
                    _conn.close()
                _index_failures.succeeded()
            except Exception as exc:  # noqa: BLE001 — the loop must keep running
                _index_failures.failed(exc)
            if stop.wait(2.0):  # poll every 2 s for SSE freshness; wake early on stop
                break

    # ETag stability for /api/stats: the background stats-refresh daemon
    # recomputes the cache every ~2s, which changes cached_at even when the
    # DATA is identical — that would churn the ETag and defeat 304s. Reuse the
    # previous payload (same cached_at) while the data is unchanged.
    _stats_payload_memo: dict[str, Any] = {}

    @app.get("/api/stats", dependencies=[Depends(verify_token)])
    async def get_stats(request: Request) -> Response:
        """Aggregate counts for the HomeTab.

        ``incomplete_run_count`` counts the runs whose capsule still carries
        ``metadata.capture_incomplete`` (the run list's ``capture_incomplete``);
        they are also counted by recorded status. From the runs index it is a
        byte pre-filter over the manifests, as that run list does; from the
        filesystem fallback it reads the parsed manifests, as that run list
        does. It is ``null`` when the run counts are refused, and until a store
        too large for one refresh (2,000 manifests or 64 MiB) has been checked
        in full, which takes about N / 2,000 refreshes.

        Returns cached counts (approximate: true) when the 30-second cache
        is warm, or computes fresh counts on the first request. Conditional
        GET (S6): the ETag changes only when the underlying counts change,
        so pollers get 304s.
        """
        # Double-checked locking: on a cold/expired cache, concurrent
        # cache-miss requests do not all recompute — only the first does.
        # Off the event loop: _compute_stats does sync DB/disk work (B4);
        # _StatsCache is thread-safe by design.
        data = await asyncio.to_thread(_stats_cache.get_or_compute, _compute_stats)
        prev = _stats_payload_memo.get("payload")
        if prev is not None and _stats_payload_memo.get("data") == data:
            payload = prev
        else:
            payload = {
                **data,
                "approximate": True,
                "cached_at": _stats_cache.cached_at_iso(),
            }
            _stats_payload_memo["data"] = data
            _stats_payload_memo["payload"] = payload
        return conditional_json(request, payload, max_age=15)

    @app.get(
        "/api/runs",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def list_runs(
        request: Request,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        since: str | None = Query(default=None, description="ISO-8601 lower bound on created_at"),
        until: str | None = Query(default=None, description="ISO-8601 upper bound on created_at"),
        status: str | None = Query(default=None, description="Filter by run status"),
        q: str | None = Query(default=None, description="Free-text search on run_id and command"),
        cursor: str | None = Query(
            default=None,
            description=(
                "Opaque keyset cursor from a previous page's next_cursor; "
                "O(page) paging that ignores offset"
            ),
        ),
    ) -> Response:
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415
        after = decode_run_cursor(cursor)

        cut: Truncation | None = None

        def _read_page() -> tuple[list[dict[str, Any]], int, str | None, bool]:
            # Whole sqlite lifecycle inside the worker thread — connections
            # are thread-bound (B4).
            nonlocal cut
            next_cursor: str | None = None
            _conn = get_connection(db_path)
            init_schema(_conn)
            widen_page_cache(_conn)
            try:
                if has_cached_runs(_conn):
                    page, total = _query_runs_cache(
                        _conn, limit=limit, offset=offset,
                        since=since, until=until, status=status, q=q,
                        after=after[:2] if after else None,
                    )
                    if len(page) == limit:
                        next_cursor = _encode_cursor(
                            page[-1]["created_at"], page[-1]["run_id"]
                        )
                    has_more = (len(page) == limit) if after else (offset + limit < total)
                    # The cache holds no metadata: flag a capture that stopped part
                    # way from its capsule (additive capture_incomplete field).
                    mark_capture_incomplete(page)
                    mark_capture_gaps(page)
                    mark_sealed(page)
                else:
                    summaries, cut = list_run_summaries_bounded(capsule_dir)
                    if since:
                        first = lower_bound(since)
                        summaries = [s for s in summaries if (s.get("created_at") or "") >= first]
                    if until:
                        last = upper_bound(until)
                        # A run with no date is not known to be inside the bound.
                        summaries = [
                            s for s in summaries
                            if s.get("created_at") and s["created_at"] <= last
                        ]
                    if status and status != "all":
                        summaries = [s for s in summaries if s.get("status") == status]
                    if q:
                        q_lower = q.lower()
                        summaries = [
                            s for s in summaries
                            if q_lower in " ".join(s.get("command") or []).lower()
                            or q_lower in (s.get("run_id") or "").lower()
                        ]
                    total = len(summaries)
                    page, next_cursor = page_runs(summaries, cursor, limit=limit, offset=offset)
                    has_more = next_cursor is not None
            finally:
                _conn.close()
            return _seal_listing.flag(page), total, next_cursor, has_more

        page, total, next_cursor, has_more = await asyncio.to_thread(_read_page)
        payload = {
            "capsule_dir": shown_path(capsule_dir.resolve(), full=full_paths(request)),
            "count": total,
            "total": total,
            "has_more": has_more,
            "limit": limit,
            "offset": offset,
            "next_cursor": next_cursor,
            "runs": [shown_fields(r, "capsule_path", full=full_paths(request)) for r in page],
        }
        if cut:
            # ``count``/``total`` cover only the capsules read; say what was not.
            payload["truncation"] = cut.as_dict()
        return conditional_json(request, payload, max_age=10)

    # Declared before /api/runs/{run_id} so FastAPI does not swallow it as a wildcard match.
    @app.get("/api/runs/suggest-register", dependencies=[Depends(verify_token)])
    async def suggest_register_endpoint(
        request: Request,
        capsule_limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, Any]:
        """Return asset registration suggestions derived from recent capsules.

        Skips assets already present in the registry. 422 when a recent capsule
        is damaged, 413 when a file of one is over a read limit.
        """
        try:
            from novafabric.registry.suggestion_engine import (
                SuggestionEngine,
                analyzed_files,
            )
        except ImportError:
            return {"total_capsules_analyzed": 0, "suggestions": []}

        await _hold_files_to_limits(
            capsule_dir, request, lambda: analyzed_files(capsule_dir, capsule_limit)
        )
        engine = SuggestionEngine()
        try:
            # The engine reads db_path=None as "do not filter", not "the default".
            suggestions = await off_loop.one_at_a_time(
                engine.analyze_recent,
                capsule_dir,
                db_path=db_path or _nf_paths.registry_db_path(),
                limit=capsule_limit,
                refuse_damaged=True,
            )
            listed = await off_loop.in_thread(iter_capsule_dirs, capsule_dir)
            analyzed = min(capsule_limit, len(listed))
        except Exception as exc:  # noqa: BLE001 — never 500 on a hints endpoint
            # An empty list would read as "nothing left to register".
            detail = client_error_text(
                exc,
                where="suggest-register",
                message="no suggestions: a recent capsule is damaged or too large to analyse",
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        return {
            "total_capsules_analyzed": analyzed,
            "suggestions": encodable([
                {
                    "asset_type": s.asset_type,
                    "detected_name": s.detected_name,
                    "detected_version": getattr(s, "detected_version", None),
                    "confidence": s.confidence,
                    "call_count": s.call_count,
                    "draft_spec_yaml": s.draft_spec_yaml,
                    "warnings": s.warnings,
                }
                for s in suggestions
            ]),
        }

    # ---------- per-run cost summary (DB-COST-2) ----------

    @app.get("/api/runs/cost-summary", dependencies=[Depends(verify_token)])
    async def runs_cost_summary(
        run_ids: str = Query(description="Comma-separated list of run IDs (max 100)"),
    ) -> dict[str, Any]:
        """Return per-run token and cost totals from ClickHouse.

        Response shape::

            {"costs": {"<run_id>": {"input_tokens": int, "output_tokens": int,
                                    "cost_usd": float, "calls": int}, ...}}

        ADR-0234 D2 (the honest-degradation rule) governs the ``aggregate``
        block. Three things this endpoint used to do silently now say so:

        * **Unavailable is not empty.** With ``NOVA_CLICKHOUSE_URL`` unset it
          returned ``{"costs": {}}`` and called it degrading gracefully. An empty
          result is indistinguishable from *"these runs cost nothing"*.
        * **Truncation is reported.** The 100-id cap is a bound on the answer.
        * **Unpriced is not free.** ``_estimate_cost`` returns 0.0 for a model
          with no catalog price, so ``sum(cost_usd)`` reported an unpriced run as
          ``$0.00``. ``unpriced_calls`` says how many calls carry no established
          price, and the aggregate refuses when *every* contributing call is one.

        ``costs`` keeps its previous shape, so existing consumers are unchanged.
        """
        from novafabric.serve.aggregates import (  # noqa: PLC0415
            AggregateCondition,
            computable,
            refuse,
        )

        clickhouse_url = os.environ.get("NOVA_CLICKHOUSE_URL")
        if not clickhouse_url:
            return {
                "costs": {},
                "aggregate": refuse(
                    AggregateCondition.SOURCE_UNAVAILABLE,
                    reason=(
                        "cost aggregation needs the ClickHouse cost store, which is "
                        "not configured; no cost figure can be established"
                    ),
                    remedy=(
                        "set NOVA_CLICKHOUSE_URL to a reachable ClickHouse instance "
                        "and restart `nova serve`, which then copies the costs there "
                        "every two minutes, or read per-run cost from the capsule's "
                        "cost facet instead"
                    ),
                ).as_dict(),
            }

        requested = [rid.strip() for rid in run_ids.split(",") if rid.strip()]
        ids = requested[:100]
        truncated = len(requested) > len(ids)
        if not ids:
            return {
                "costs": {},
                "aggregate": computable({}).as_dict(),
            }

        def _query() -> dict[str, Any]:
            from urllib.parse import urlparse

            from novafabric.cost.clickhouse_store import (  # noqa: PLC0415
                connection_target,
                require_clickhouse_connect,
            )

            # ADR-0222: clickhouse-connect is an extra now, so surface the
            # install hint in the dashboard's error envelope rather than a bare
            # "No module named 'clickhouse_connect'".
            require_clickhouse_connect()

            import clickhouse_connect

            url = os.environ.get("NOVA_CLICKHOUSE_URL", "")
            p = urlparse(url)
            client = clickhouse_connect.get_client(
                **connection_target(url),
                username=p.username or "default",
                password=p.password or "",
                database=(p.path or "/nova").lstrip("/") or "nova",
            )
            # Use positional IN list to avoid parameter-binding limitations
            placeholders = ",".join(f"{{run_id_{i}:String}}" for i in range(len(ids)))
            params = {f"run_id_{i}": rid for i, rid in enumerate(ids)}
            sql = (
                "SELECT run_id,"
                " sum(input_tokens) AS input_tokens,"
                " sum(output_tokens) AS output_tokens,"
                " sum(cost_usd) AS cost_usd,"
                " count() AS calls,"
                # ADR-0234 D2: a call whose model had no catalog price
                # contributed 0.0 to the sum above. Counting them is what makes
                # "unpriced" distinguishable from "free".
                " countIf(priced = 0) AS unpriced_calls,"
                " countIf(tokens_reported = 0) AS calls_without_tokens"
                " FROM nova.cost_events"
                f" WHERE run_id IN ({placeholders})"
                " GROUP BY run_id"
            )
            result = client.query(sql, parameters=params)
            costs: dict[str, Any] = {}
            for row in result.result_rows:
                calls = int(row[4])
                unpriced = int(row[5])
                costs[row[0]] = {
                    "input_tokens": int(row[1]),
                    "output_tokens": int(row[2]),
                    "cost_usd": round(float(row[3]), 6),
                    "calls": calls,
                    "unpriced_calls": unpriced,
                    # Stated per run rather than left to the caller to derive:
                    # a total built only from unpriced calls is 0.0 and means
                    # "no price is known", never "this run was free".
                    "cost_is_complete": unpriced == 0,
                }
                if len(row) > 6:
                    costs[row[0]]["calls_without_tokens"] = int(row[6])
            return costs

        try:
            costs = await asyncio.get_event_loop().run_in_executor(None, _query)
        except Exception as exc:  # noqa: BLE001
            return {
                "costs": {},
                "error": client_error_text(exc, where="ClickHouse cost query"),
                "aggregate": refuse(
                    AggregateCondition.SOURCE_UNAVAILABLE,
                    reason=(
                        "the ClickHouse cost store is configured but did not answer, "
                        "so no cost figure can be established"
                    ),
                    remedy=(
                        "check NOVA_CLICKHOUSE_URL and that the instance is reachable; "
                        "the capsule's cost facet is available offline in the meantime"
                    ),
                ).as_dict(),
            }

        unpriced_total = sum(int(c.get("unpriced_calls", 0)) for c in costs.values())
        calls_total = sum(int(c.get("calls", 0)) for c in costs.values())
        if truncated:
            verdict = refuse(
                AggregateCondition.TRUNCATED_SOURCE,
                reason=(
                    f"{len(requested)} run ids were requested and this endpoint "
                    f"answers at most {len(ids)}; a total over the returned subset "
                    "is not a total over what was asked"
                ),
                remedy=(
                    f"request at most {len(ids)} run ids per call and combine the "
                    "pages client-side, or use `nova cost report` for a whole-range total"
                ),
                requested=len(requested),
                returned=len(ids),
            )
        elif calls_total and unpriced_total == calls_total:
            verdict = refuse(
                AggregateCondition.ABSENT_CONTRIBUTOR,
                reason=(
                    f"none of the {calls_total} model call(s) in this selection has "
                    "an established USD cost, so the cost sum is 0.00 because it is "
                    "unpriced — not because the runs were free"
                ),
                remedy=(
                    "a call is unpriced when its recorded amount is not USD, is "
                    "negative or is not finite, or when it has no recorded amount and "
                    "its model has no USD price. A price added with `nova pricing add` "
                    "(ADR-0133) applies only to calls ingested later with no recorded "
                    "amount; ingested rows are not rewritten. Token counts are exact "
                    "regardless"
                ),
                unpriced_calls=unpriced_total,
                calls=calls_total,
            )
        else:
            verdict = computable(
                {"runs": len(costs)},
                unpriced_calls=unpriced_total,
                calls=calls_total,
            )
        return {"costs": costs, "aggregate": verdict.as_dict()}

    # ---------- B-1: cursor-based search endpoint ----------

    def _flag_search_hits(conn: Any, items: list[dict[str, Any]]) -> None:
        """Add ``seal_invalid`` to content-search items; they carry no capsule path."""
        marks = ",".join("?" * len(items))
        cached = dict(
            conn.execute(
                f"SELECT run_id, capsule_path FROM runs_cache WHERE run_id IN ({marks})",  # noqa: S608
                [item["run_id"] for item in items],
            ).fetchall()
        )
        probes = [
            {"capsule_path": item.get("capsule_path") or cached.get(item["run_id"]), "item": item}
            for item in items
        ]
        for probe in _seal_listing.flag(probes):
            if probe.get(SEAL_INVALID_FIELD):
                probe["item"][SEAL_INVALID_FIELD] = True

    def _content_scope_search(
        *,
        scope: str,
        q: str | None,
        limit: int,
        since: str | None,
        until: str | None,
        status: str | None,
    ) -> Any:
        """`scope=content|all` handler for /api/runs/search (ADR-0204 P1).

        Additive: `scope=meta` (or absent) never reaches this function.
        FTS5-unavailable environments degrade to a 501 error envelope for
        content scopes only — metadata search is unaffected.
        """
        from novafabric.query import content_index  # noqa: PLC0415
        from novafabric.query.content_index import (  # noqa: PLC0415
            SNIPPET_MARKERS,
            ContentIndexUnavailableError,
            ContentSearchError,
            partly_indexed_runs,
            search_content,
            time_limit,
        )
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

        if not q or not q.strip():
            raise HTTPException(
                status_code=400,
                detail=f"scope={scope} requires a non-empty q parameter",
            )
        conn = get_connection(db_path)
        seconds = content_index.SEARCH_TIME_LIMIT_SECONDS
        try:
            init_schema(conn)
            deadline = time.monotonic() + seconds
            try:
                with time_limit(conn, deadline):
                    # One run past the limit shows whether the list was cut.
                    hits = search_content(
                        conn, q, limit=limit + 1,
                        since=since, until=until, status=status,
                    )
                    truncated = len(hits) > limit
                    hits = hits[:limit]
                    partial = partly_indexed_runs(
                        conn, since=since, until=until, status=status
                    )
            except ContentIndexUnavailableError as exc:
                return JSONResponse(
                    status_code=501,
                    content={"error": {
                        "code": "fts5_unavailable", "message": str(exc),
                    }},
                )
            except ContentSearchError as exc:
                failed = client_error_text(
                    exc, where="content search", message="content query failed"
                )
                raise HTTPException(status_code=400, detail=failed) from exc

            items: list[dict[str, Any]] = [
                {
                    "run_id": h.run_id,
                    "created_at": h.created_at,
                    "status": h.status,
                    "matches": [
                        {
                            "stream": m.stream,
                            "ref": m.ref,
                            "line_no": m.line_no,
                            "snippet": m.snippet,
                        }
                        for m in h.matches
                    ],
                    "matches_truncated": h.matches_truncated,
                }
                for h in hits
            ]
            if scope == "all":
                # Metadata hits follow content hits, deduplicated by run_id,
                # in the existing newest-first order (no `matches` array).
                seen = {item["run_id"] for item in items}
                with time_limit(conn, deadline):
                    meta_page, meta_total = _query_runs_cache(
                        conn, limit=limit, offset=0,
                        since=since, until=until, status=status, q=q,
                    )
                truncated = truncated or meta_total > len(meta_page)
                items.extend(
                    r for r in meta_page if r.get("run_id") not in seen
                )
            _flag_search_hits(conn, items)
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"content search did not finish within {seconds:g} seconds; "
                "narrow the search",
            ) from exc
        finally:
            conn.close()
        return {
            "items": items,
            "next_cursor": None,
            "total_approx": len(items),
            "truncated": truncated,
            "snippet_markers": list(SNIPPET_MARKERS),
            "incomplete": partial.total > 0,
            "partly_indexed": partial.as_dict(),
        }

    @app.get(
        "/api/runs/search",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def search_runs_cursor(
        request: Request,
        cursor: str | None = Query(default=None, description="Opaque cursor from previous response"),  # noqa: E501
        limit: int = Query(default=50, ge=1, le=200),
        q: str | None = Query(default=None, description="Free-text search on run_id and command"),  # noqa: E501
        status: str | None = Query(default=None, description="Filter by run status"),
        since: str | None = Query(default=None),
        until: str | None = Query(default=None),
        scope: str = Query(
            default="meta",
            pattern="^(meta|content|all)$",
            description="meta = run_id/command matching (default, unchanged); "
            "content = FTS5 search over redacted capsule text (ADR-0204, "
            "experimental); all = merged, content-ranked first",
        ),
    ) -> Any:
        """Cursor-based run listing.

        The cursor encodes (created_at, run_id) from the last item of the
        previous page. Items are ordered newest-first. Pass the returned
        ``next_cursor`` value as ``cursor`` to fetch the next page.

        ``scope=content`` / ``scope=all`` (ADR-0204, experimental) search the
        redacted capsule text via the registry's FTS5 content index; content
        results are rank-ordered and not cursor-paginated (``next_cursor`` is
        always null for those scopes in v0); ``truncated`` says when more runs
        matched than ``limit``.
        """
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

        full = full_paths(request)

        def _shown(found: dict[str, Any]) -> dict[str, Any]:
            rows = [shown_fields(r, "capsule_path", full=full) for r in found["items"]]
            return {**found, "items": rows}

        if scope != "meta":
            found = await asyncio.to_thread(
                _content_scope_search,
                scope=scope, q=q, limit=limit,
                since=since, until=until, status=status,
            )
            # The metadata rows of scope=all carry capsule_path. A refusal is a
            # response already.
            return _shown(found) if isinstance(found, dict) else found

        def _fast_path() -> dict[str, Any] | None:
            # Whole sqlite lifecycle inside the worker thread (B4).
            _conn = get_connection(db_path)
            init_schema(_conn)
            widen_page_cache(_conn)
            try:
                if has_cached_runs(_conn):
                    # Fast path: true keyset — the decoded (created_at, run_id)
                    # cursor seeks directly in the index (O(page)); no
                    # cursor→OFFSET COUNT(*) conversion (ADR-0199).
                    after = decode_run_cursor(cursor)
                    page, total_approx = _query_runs_cache(
                        _conn, limit=limit, offset=0,
                        since=since, until=until, status=status, q=q,
                        after=after[:2] if after else None,
                    )
                    next_cursor: str | None = None
                    if len(page) == limit:
                        next_cursor = _encode_cursor(
                            page[-1]["created_at"], page[-1]["run_id"]
                        )
                    return {
                        "items": _seal_listing.flag(
                            mark_sealed(mark_capture_gaps(mark_capture_incomplete(page)))
                        ),
                        "next_cursor": next_cursor,
                        "total_approx": total_approx,
                    }
                return None
            finally:
                _conn.close()

        fast = await asyncio.to_thread(_fast_path)
        if fast is not None:
            return _shown(fast)

        # Fallback: full disk scan (pre-index startup) — worker thread (B4).
        def _disk_scan() -> dict[str, Any]:
            summaries, cut = list_run_summaries_bounded(capsule_dir)
            if since:
                since_text = lower_bound(since)
                summaries = [s for s in summaries if (s.get("created_at") or "") >= since_text]
            if until:
                until_text = upper_bound(until)
                summaries = [
                    s for s in summaries
                    if s.get("created_at") and s["created_at"] <= until_text
                ]
            if status and status != "all":
                summaries = [s for s in summaries if s.get("status") == status]
            if q:
                q_lower = q.lower()
                summaries = [
                    s for s in summaries
                    if q_lower in " ".join(s.get("command") or []).lower()
                    or q_lower in (s.get("run_id") or "").lower()
                ]
            total_approx = len(summaries)
            page, next_cursor = page_runs(summaries, cursor, limit=limit)
            found: dict[str, Any] = {
                "items": _seal_listing.flag(page),
                "next_cursor": next_cursor,
                "total_approx": total_approx,
            }
            if cut:
                found["truncation"] = cut.as_dict()
            return found

        return _shown(await asyncio.to_thread(_disk_scan))

    # ---------- B-3: SSE stream endpoint ----------

    @app.get("/api/runs/stream")
    async def stream_runs(
        request: Request,
        authorization: str | None = Header(default=None),
        ticket: str | None = Query(default=None),
    ) -> StreamingResponse:
        """Server-Sent Events stream of new run summaries.

        Emits ``data: <run_json>\\n\\n`` whenever a new run capsule is detected.
        A client that falls more than 64 runs behind gets ``event: resync`` and
        the stream ends: it must reconnect and reload its run list. While no run
        arrives it sends ``event: heartbeat`` every 15 seconds (an ``EventSource``
        ``onmessage`` handler never sees it).
        The token is validated inline (SSE cannot use streaming + Depends easily).

        ``?ticket=`` from ``POST /api/stream-ticket`` opens it without the token
        in the URL; ``?token=`` is refused. The stream ends when the issued
        token behind it is revoked.
        """
        # The same check as every other route, issued (ADR-0252) tokens included:
        # comparing against the session token alone 401'd them (review serve-14).
        try:
            credential = _open_stream(request, "/api/runs/stream", ticket, authorization)
        except HTTPException:
            return StreamingResponse(
                iter([]),
                status_code=401,
                media_type="text/event-stream",
            )

        release = _reserve_stream(credential)
        q = _run_bus.subscribe()
        full = credential.full_paths()

        def done() -> None:
            # Here too: a stream ended before its body started runs no ``finally``.
            _run_bus.unsubscribe(q)
            release()

        async def event_generator() -> AsyncGenerator[str, None]:
            # Send initial heartbeat comment so the browser knows the connection is live
            yield ": connected\n\n"
            try:
                while True:
                    try:
                        run = await asyncio.wait_for(
                            q.get(), timeout=RUN_STREAM_HEARTBEAT_SECONDS
                        )
                        if run is None:  # events were lost for this client
                            yield "event: resync\ndata: {}\n\n"
                            return
                        flagged = dict(run)  # every stream is handed the same row
                        await asyncio.to_thread(_seal_listing.flag, [flagged])
                        row = shown_fields(flagged, "capsule_path", full=full)
                        payload = json.dumps(row, separators=(",", ":"))
                        yield f"data: {payload}\n\n"
                    except asyncio.TimeoutError:
                        # Keeps the connection alive, and is a named event (not a
                        # comment) so the page can tell a quiet stream from a dead one.
                        yield "event: heartbeat\ndata: {}\n\n"
            finally:
                _run_bus.unsubscribe(q)

        return _stream_auth.event_stream(
            event_generator(),
            credential,
            done,
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    def _run_metadata_only(run_id: str) -> dict[str, Any] | None:
        """Degraded run-detail payload built from the runs_cache index.

        Returned when the capsule directory is missing on disk but the run is
        still indexed (e.g. metadata persisted while the capsule was not). Keeps
        the same top-level shape as :func:`load_full_capsule` — with empty
        sub-file lists and ``capsule_available: False`` — so the dashboard can
        render the run's summary instead of hanging on a hard 404.
        """
        from novafabric.registry.runs_cache import get_run_summary  # noqa: PLC0415
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

        conn = get_connection(db_path)
        try:
            init_schema(conn)
            summary = get_run_summary(conn, run_id)
        finally:
            conn.close()
        if summary is None:
            return None
        return {
            "run_id": run_id,
            "capsule_available": False,
            "capsule_path": summary.get("capsule_path"),
            "manifest": {
                "run_id": run_id,
                "status": summary.get("status"),
                "created_at": summary.get("created_at"),
                "finished_at": summary.get("finished_at"),
                "duration_ms": summary.get("duration_ms"),
                "exit_code": summary.get("exit_code"),
                "command": summary.get("command"),
                "model_call_count": summary.get("model_call_count"),
                "tool_call_count": summary.get("tool_call_count"),
                "mutating_tool_count": summary.get("mutating_tool_count"),
                "novafabric_version": summary.get("novafabric_version"),
            },
            "trace": [],
            "model_calls": [],
            "transport_model_calls": [],
            "tool_calls": [],
            "lineage": [],
            "assets": [],
            "inputs": [],
            "outputs": [],
        }

    @app.get(
        "/api/runs/{run_id}",
        dependencies=[Depends(verify_token)],
        response_model=dict[str, Any],
        responses=documented_refusals(422),
    )
    async def get_run(
        request: Request,
        run_id: str,
        limit: int | None = Query(None, ge=1, le=MAX_PAGE_ITEMS),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any] | StreamingResponse:
        try:
            # A replay's own records too: the comparison of a run and its replay shows them.
            cdir = await off_loop.in_thread(_resolve_run_or_replay, run_id, capsule_dir)
        except HTTPException as exc:
            # Capsule missing on disk — degrade to indexed metadata rather than
            # leaving the dashboard stuck on "Loading…". Only for 404s.
            if exc.status_code == 404:
                degraded = _run_metadata_only(run_id)
                if degraded is not None:
                    return shown_fields(degraded, "capsule_path", full=full_paths(request))
            raise
        # The run is held to what a comparison holds it to, and a page is read a
        # line at a time (ADR-0339).
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        paged = limit is not None or offset > 0
        from novafabric.eval.score_store import seal_findings  # noqa: PLC0415

        full = full_paths(request)

        def shown(body: dict[str, Any]) -> dict[str, Any]:
            findings = seal_findings(cdir)
            if findings:  # the records are still returned, never without saying this
                body["findings"] = findings
            body = shown_fields(body, "capsule_path", full=full)
            body["manifest"] = shown_manifest(body["manifest"], full=full)
            return body if full else run_detail_below_admin(body)

        # A large manifest's detail is serialized before the next large one is read,
        # so that only the bytes are kept while a slow client reads them. The others
        # are sent in chunks: a long run's records are tens of megabytes (#270).
        if bounds is None and not paged:
            async with off_loop.manifest_turn(request, cdir) as large:
                # One job for both: a worker thread holds what a job takes and returns
                # until it next runs, which may be after the response has started.
                def whole_read() -> dict[str, Any] | list[bytes]:
                    body = shown(load_full_capsule(cdir))
                    return json_chunks(body) if large else body

                whole = await off_loop.in_thread(whole_read)
            if isinstance(whole, list):
                return chunked_json_response(whole)
            return await streamed_json_response(whole)

        from novafabric.diff._engine import (  # noqa: PLC0415
            ComparisonTooLargeError,
            ReadLimits,
        )
        from novafabric.serve.run_detail_read import (  # noqa: PLC0415
            RunChangedError,
            RunRead,
        )

        limits = ReadLimits() if bounds is None else ReadLimits(*bounds)
        read = RunRead(limits, offset, limit)

        # No manifest turn here: the reader thread takes these one at a time, and a
        # turn held in its queue would stop the other reads while it is busy.
        def bounded_read() -> dict[str, Any] | list[bytes]:
            read.check_size(cdir)
            body = load_full_capsule(cdir, read.manifest, read.records, read.model_calls)
            if paged:
                body["page"] = read.page()
            body = shown(body)
            return json_chunks(body) if off_loop.any_large((cdir,)) else body

        try:
            answer = await asyncio.get_running_loop().run_in_executor(
                run_reads, bounded_read
            )
        except ComparisonTooLargeError as exc:
            message = too_large_detail(
                exc.measure, exc.limit, exc.found, run_id, file=exc.file, paged=paged
            )
            raise HTTPException(status_code=413, detail=message) from exc
        except RunChangedError as exc:
            detail_text = "Not shown: run changed while reading, retry."
            raise HTTPException(status_code=409, detail=detail_text) from exc
        if isinstance(answer, list):
            return chunked_json_response(answer)
        return await streamed_json_response(answer)

    @app.get(
        "/api/runs/{run_id}/file/{filepath:path}",
        dependencies=[Depends(verify_token)],
        response_model=None,
    )
    async def get_run_file(request: Request, run_id: str, filepath: str) -> Any:
        parts = filepath.split("/")
        if len(parts) == 1:
            if ".." in parts[0] or parts[0].startswith("."):
                raise HTTPException(status_code=400, detail="invalid filename")
        elif len(parts) == 2:
            if parts[0] not in ("inputs", "outputs"):
                raise HTTPException(
                    status_code=400,
                    detail="only inputs/ and outputs/ subdirectories are accessible",
                )
            if not parts[1] or ".." in parts[1] or parts[1].startswith("."):
                raise HTTPException(status_code=400, detail="invalid filename")
        else:
            raise HTTPException(status_code=400, detail="path too deep")
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        # One open, never following a link on any path component (a link
        # planted in inputs/ used to return ~/.ssh/id_rsa to a read token), and
        # every later read uses that descriptor: nothing re-resolves the path.
        try:
            handle = open_capsule_file(cdir, filepath, operation="nova serve")
        except (CapsuleEntryError, FileNotFoundError, NotADirectoryError, ValueError):
            raise HTTPException(status_code=404, detail="file not found") from None
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        with handle:
            body = await off_loop.one_at_a_time(
                _file_response, filepath, handle, _max_file_response_bytes()
            )
        if filepath == "capsule.yaml":
            # Parsed off the event loop: a manifest can be megabytes long.
            body["content"] = await asyncio.to_thread(
                shown_manifest_text, body["content"], full=full_paths(request)
            )
        seal = await asyncio.to_thread(broken_seal, cdir)
        return {**body, **seal.fields()}

    @app.get("/api/runs/{run_id}/energy", dependencies=[Depends(verify_token)])
    async def get_run_energy(request: Request, run_id: str) -> dict[str, Any]:
        """Energy-Anchored Action Receipts + conservation for a run (ADR-0093).

        422 when a line of the receipts file is not a receipt: skipping it
        would report fewer receipts, or none, as the whole record.
        """
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415
        from novafabric.energy._attribution import RECEIPTS_FILE, load_receipts_strict
        from novafabric.energy._conservation import compute_conservation

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(cdir, request, [RECEIPTS_FILE])
        seal = await asyncio.to_thread(broken_seal, cdir)
        try:
            receipts = await off_loop.one_at_a_time(load_receipts_strict, cdir)
        except ValueError as exc:
            detail = client_error_text(
                exc,
                where="energy receipts",
                message="the energy receipts file is damaged: a line is not a receipt",
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        if not receipts:
            return {"receipts": [], "conservation": None, **seal.fields()}
        conservation = await off_loop.one_at_a_time(
            compute_conservation, receipts, run_id=receipts[0].run_id
        )
        return {
            "receipts": [r.to_record() for r in receipts],
            "conservation": conservation.model_dump(),
            **seal.fields(),
        }

    @app.get("/api/runs/{run_id}/ledger", dependencies=[Depends(verify_token)])
    async def get_run_ledger(request: Request, run_id: str) -> dict[str, Any]:
        """Adversary-anchored ledger verification status (ADR-0094)."""
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415
        from novafabric.trust.ledger._verify import (  # noqa: PLC0415
            LedgerExit,
            exit_code_for,
            unanchored_note,
            verify_ledger,
        )

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        # The verifier reads each stream and its chain file, and the checkpoint, whole.
        def _ledger_files() -> list[str]:
            listed = functools.partial(list_capsule_dir_files, cdir, operation="nova serve")
            try:
                anchored = [name for name, _ in listed(".ledger") if name.endswith(".json")]
            except PermissionError:
                anchored = []  # nothing there can be read: the verdict says so
            return sorted(
                [f".ledger/{name}" for name in anchored]
                + [name for name, _ in listed(".") if name.endswith(".jsonl")]
            )

        await _hold_files_to_limits(cdir, request, _ledger_files)
        verdict = await off_loop.one_at_a_time(verify_ledger, cdir)
        seal = await asyncio.to_thread(broken_seal, cdir)
        if seal.broken:
            verdict.reasons.append(f"the capsule's seal does not verify (reason: {seal.reason})")
            # A ledger that fails on its own keeps its own status and code.
            if verdict.ok:
                verdict.ok, verdict.exit = False, LedgerExit.TAMPER
        if verdict.ok:
            # This route holds no signer key. As `nova ledger verify` without
            # --pubkey, an OK here must say that nothing authenticated it.
            verdict.reasons.append(
                "structure only, signature NOT VERIFIED: a ledger re-anchored with any "
                "key also reads OK; verify with `nova ledger verify --pubkey <signer key>`"
            )
            note = unanchored_note(verdict)
            if note is not None:
                verdict.reasons.append(note)
        return {
            **seal.fields(),
            "ok": verdict.ok,
            # One that is there and cannot be read is not a run that was never anchored.
            "status": "CHECKPOINT_UNREADABLE"
            if verdict.checkpoint_unreadable
            else verdict.exit.name,
            "exit_code": exit_code_for(verdict),
            "reasons": [
                shown_text(reason, cdir, full=full_paths(request)) for reason in verdict.reasons
            ],
            "stream_verdicts": verdict.stream_verdicts,
            # No log is consulted here and no signature is checked: a merkle block
            # reads "self-consistent", never as inclusion in a log (ADR-0094 §A).
            "merkle_inclusion": verdict.merkle_inclusion,
        }

    @app.get("/api/runs/{run_id}/safety-case", dependencies=[Depends(verify_token)])
    async def get_run_safety_case(
        request: Request, run_id: str, template: str = "clymer-generic-v0"
    ) -> dict[str, Any]:
        """Compile an evidence-grounded safety case for a run (ADR-0095)."""
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415
        from novafabric.evidence.completeness import COVERAGE_FILES  # noqa: PLC0415
        from novafabric.safetycase.compiler import NotACapsuleError, SafetyCaseCompiler
        from novafabric.safetycase.templates import TemplateError

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)

        def _case_files() -> list[str]:
            try:
                results = list_capsule_dir_names(
                    cdir, "eval-results", operation="nova serve"
                )
            except PermissionError:
                results = []  # nothing there can be read: the case says so
            # With a completeness assertion, the case also reads the capsule's streams.
            # Listed like the results: through the held directory, never by path.
            try:
                top = list_capsule_dir_names(cdir, ".", operation="nova serve")
            except PermissionError:
                top = []
            return [
                *(COVERAGE_FILES if "completeness.json" in top else ()),
                "capsule.yaml",
                "completeness.json",
                "criterion-bindings.json",
                "attestations/reperformance.json",
                ".seal/manifest.dsse",
                *(f"eval-results/{n}" for n in results if n.endswith(".json")),
            ]

        await _hold_files_to_limits(cdir, request, _case_files)
        try:
            async with off_loop.manifest_turn(request, cdir):
                case = await off_loop.in_thread(SafetyCaseCompiler().build, cdir, template)
                seal = await off_loop.in_thread(broken_seal, cdir)
        except TemplateError as exc:
            detail = client_error_text(
                exc, where="safety case", message="unknown or unusable safety-case template"
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        except NotACapsuleError as exc:
            # A capsule.yaml without a valid run_id: the case would name no run.
            detail = client_error_text(
                exc,
                where="safety case",
                message="not a Run Capsule with a usable capsule.yaml",
                run_id=run_id,
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        return {**case.model_dump(mode="json"), **seal.fields()}

    @app.post("/api/runs/{run_id}/verify", dependencies=[Depends(verify_token)])
    async def capsule_verify_endpoint(run_id: str, request: Request) -> dict[str, Any]:
        """Verify DSSE signature + RFC 3161 timestamp + Merkle log inclusion (nova verify).

        Returns:
          sealed=False  — capsule has no .seal/ directory (was not sealed)
          unseal_record_unusable=True — only with sealed=False: unseal-record.json cannot
            be used, so whether a seal was removed on purpose is not known
          seal_logged_and_gone=True — only with sealed=False: the NovaSeal log holds this
            run's seal and no record explains why .seal/ is gone (tampered is true too)
          configured — whether a novaseal.yaml was found on this host. False no
            longer means "not verified": like `nova verify` and the trust radar,
            the capsule is then verified from its own files (no local log, no
            operator anchors), and every field below is still returned
          signature_ok, timestamp_ok, log_integrity_ok, valid, errors — full result
          capsule_binding_ok — ADR-0251 binding (capsule.yaml + evidence_digests +
            log-entry capsule_id); valid is the verdict `nova verify` exits on
          timestamp_ok is null when no RFC 3161 token is present (ADR-0301)
          timestamp_trust — anchored | unanchored | absent | invalid: timestamp_ok says a
            token is intact; only "anchored" (tsa_ca_certs in novaseal.yaml) is trusted time
          sealer_log, log_inclusion, unanchored_claims — what the logs established
            (ADR-0297 Amendment 2); unanchored_claims lists what `nova verify --strict`
            would fail on
          identity_trust, signer_subject, local_seal_identity — signer trust level (ADR-0301)
          not_covered_by_seal — files the seal says nothing about (they never fail valid);
            null when the per-file check did not run
          sealed_manifest_digest, sealed_manifest_digest_status — the signed manifest this
            answer is about, or why there is none, as in `nova verify --json`; both are
            absent when the check did not run

        Below `admin`, a file hidden by its name (`.seal/` aside) is written as
        "(hidden file N)" under the folders above it, in every field that names it. The
        seal folder NovaFabric renames on unseal keeps its name.
        """
        import json as _json

        cdir = await off_loop.in_thread(_resolve_sealed_capsule, run_id, capsule_dir)
        seal_dir = cdir / ".seal"
        if not os.path.lexists(seal_dir):
            from novafabric.capsule._unseal import (
                UnsealError,
                kept_seal_names,
                unseal_state,
            )
            from novafabric.trust.novaseal.manifest_digest import (
                no_seal_digest_fields,
                removed_seal_detail,
            )

            # The log scan is read-only and may be large: off the event loop.
            removed = await asyncio.to_thread(removed_seal_detail, cdir)
            digest = await asyncio.to_thread(
                no_seal_digest_fields, cdir, removed=removed is not None
            )
            full = full_paths(request)
            if removed is not None and not full:
                removed = seal_finding_below_admin(removed, kept_seal_names(cdir))
            try:
                state = unseal_state(cdir)
            except UnsealError as exc:
                logger.warning("nova serve: capsule %r: %s", cdir.name, exc)
                unusable = (
                    "unseal-record.json cannot be used; this capsule is not verified. "
                    "Run `nova verify` on this capsule for the details."
                )
                return {
                    "sealed": False,
                    "unseal_record_unusable": True,
                    **digest,
                    # The log's finding holds whatever the record says or fails to say.
                    **({} if removed is None else {"tampered": True}),
                    "configured": None,
                    "message": unusable if removed is None else f"{unusable} {removed}",
                    "not_covered_by_seal": None,
                }
            if state is not None and not full:
                state = unseal_state_below_admin(state)
            if state is None:
                from novafabric.trust.novaseal.removed_seal import (
                    CANNOT_TELL_SEALED,
                    removed_seal_not_checked,
                )

                if removed is not None:
                    # With no kept seal the finding is the log's, and one kind of it
                    # cannot tell whether this run was ever sealed: claim nothing then.
                    logged = removed != CANNOT_TELL_SEALED
                    return {
                        "sealed": False,
                        **digest,
                        "tampered": True,
                        **({"seal_logged_and_gone": True} if logged else {}),
                        "configured": None,
                        "message": removed,
                        "not_covered_by_seal": None,
                    }
                not_checked = await asyncio.to_thread(removed_seal_not_checked, cdir)
                return {
                    "sealed": False,
                    **digest,
                    "configured": None,
                    "message": (
                        f"No .seal/ directory. Not checked: {not_checked}."
                        if not_checked
                        else "No .seal/ directory — capsule was not sealed with NovaSeal."
                    ),
                    "not_covered_by_seal": None,
                }
            if state.unexplained or state.event is None:
                return {
                    "sealed": False,
                    **digest,
                    "unsealed": True,
                    "inconsistent": True,
                    "configured": None,
                    "unseal": None,
                    "kept_seals": list(state.unexplained),
                    "message": f"{state.unexplained_message}. This capsule is not verified.",
                    "not_covered_by_seal": None,
                }
            return {
                "sealed": False,
                **digest,
                "unsealed": True,
                "configured": None,
                "unseal": state.event.model_dump(),
                "message": (
                    "The seal was removed on purpose; this capsule is not verified. "
                    "See unseal-record.json."
                ),
                "not_covered_by_seal": None,
            }

        from novafabric.trust.novaseal.config import load_signing_profile

        try:
            profile = load_signing_profile()
        except Exception as exc:  # noqa: BLE001 — SealConfigError, unreadable or bad YAML
            # As `nova verify`: a novaseal.yaml that exists but cannot be used is
            # a failed verification, never "not configured" (which now verifies
            # from the capsule alone and could pass).
            return {
                "sealed": True,
                "configured": True,
                "signature_ok": False,
                "timestamp_ok": False,
                "timestamp_trust": "invalid",
                "log_integrity_ok": False,
                "capsule_binding_ok": False,
                "valid": False,
                "errors": [
                    "NovaSeal config: "
                    + client_error_text(exc, where="loading the NovaSeal signing profile")
                ],
            }
        configured = profile is not None

        from novafabric.trust.novaseal import _SEAL_LOG_ENTRY_MAX_BYTES
        from novafabric.trust.novaseal.capsule_verify import verify_capsule
        from novafabric.trust.novaseal.manifest_digest import report_digest_fields

        capsule_id = ""
        try:
            entry = _json.loads(
                await off_loop.in_thread(
                    read_capsule_text,
                    cdir,
                    ".seal/log-entry.json",
                    operation="nova serve",
                    max_bytes=_SEAL_LOG_ENTRY_MAX_BYTES,
                )
            )
            capsule_id = entry.get("entry", {}).get("capsule_id", "")
        except Exception:  # noqa: BLE001 — absent or unusable: the check below says which
            pass

        try:
            # The same function `nova verify <capsule-dir>` reports from (audit
            # H1): NovaSeal checks plus the ADR-0251 capsule binding, with the
            # profile's logs, previous_merkle_dbs, ca_bundle and tsa_ca_certs —
            # or, with no profile, from the capsule alone, as `nova verify` does.
            # Off the event loop: it reads and hashes every evidence file.
            report = await asyncio.to_thread(verify_capsule, cdir, profile)
        except Exception as exc:
            return {
                "sealed": True,
                "configured": configured,
                "capsule_id": capsule_id,
                "signature_ok": False,
                "timestamp_ok": False,
                "timestamp_trust": "invalid",
                "log_integrity_ok": False,
                "capsule_binding_ok": False,
                "valid": False,
                "errors": [client_error_text(exc, where="capsule verification")],
            }

        result = report.result
        extra: dict[str, Any] = {}
        if not configured:
            extra["message"] = (
                "No novaseal.yaml on this host — verified from the capsule alone "
                "(no local Merkle log, no operator trust anchors), as `nova verify` does."
            )
        body = {
            "sealed": True,
            "configured": configured,
            **extra,
            "capsule_id": capsule_id,
            # Not capsule_id above, which is copied from log-entry.json: the payload
            # whose signature was checked.
            **report_digest_fields(report),
            "signature_ok": result.signature_ok,
            # ADR-0301: null when the capsule carries no RFC 3161 token.
            "timestamp_ok": result.timestamp_ok,
            # Only "anchored" is trusted time; "unanchored" = intact token, any TSA.
            "timestamp_trust": result.timestamp_trust,
            "timestamp_gen_time": result.timestamp_gen_time,
            "tsa_subject": result.tsa_subject,
            "log_integrity_ok": result.log_integrity_ok,
            "log_inclusion": result.log_inclusion,
            "sealer_log": result.sealer_log,
            "unanchored_claims": report.strict_claims(),
            # ADR-0251: capsule.yaml and every evidence file match the signed
            # payload, and the log entry names it. False fails `valid`.
            "capsule_binding_ok": report.binding.ok and report.capsule_id_ok,
            "valid": report.valid,
            "errors": report.all_errors(),
            # ADR-0301: at most "self-asserted" unless novaseal.yaml sets ca_bundle.
            "identity_trust": result.identity_trust,
            "signer_subject": result.signer_subject,
            "local_seal_identity": result.local_seal_identity,
            # Additive (issue #271, the dashboard's per-check list): each check
            # `nova verify` prints, with the same names as `nova verify --json`
            # where that output has one, so a check that did not run reads as
            # "not established" instead of being folded into a pass.
            **_per_check_fields(report),
            # Off the event loop: it hashes the proof and lists inputs/.
            **await asyncio.to_thread(
                _evidence_facts,
                cdir,
                read_bounds(diff_configured, shared=diff_shared, headers=request.headers),
            ),
        }
        if not full_paths(request):
            body = run_verify_below_admin(body, report)
        # The seal checks name the operator's key, CA and log files.
        for key in ("errors", "binding_errors", "ca_chain_reason", "tsa_chain_reason"):
            body[key] = shown_record(body[key], full=full_paths(request))
        return body

    @app.get(
        "/api/assets", dependencies=[Depends(verify_token)], responses=documented_refusals(422)
    )
    async def list_assets_endpoint(
        type: str | None = Query(default=None, alias="type"),
        status_filter: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """One page of assets, without specs.

        Each asset carries ``eval_results_total``, its number of recorded eval
        results; the results themselves are on ``GET /api/assets/{asset_id}``.
        """
        from novafabric.registry.service import (
            list_assets_paginated as _list_assets_paginated,
        )

        page, total = _list_assets_paginated(
            type, status_filter, limit=limit, offset=offset, db_path=db_path
        )
        return {
            "count": total,
            "total": total,
            "has_more": offset + limit < total,
            "limit": limit,
            "offset": offset,
            "assets": [_strip_spec(r) for r in page],
        }

    @app.get(
        "/api/assets/{asset_id}",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def get_asset_by_id_endpoint(
        asset_id: str,
        eval_limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        """Asset detail with its recent eval history.

        Bounded (ADR-0199): ``eval_results`` carries at most ``eval_limit``
        newest results, with the additive true ``eval_results_total`` and
        ``eval_results_truncated`` flag (no silent truncation).
        """
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            with reading_stored_text("a stored asset", asset_id):
                row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
            asset = dict(row)
            eval_total = conn.execute(
                "SELECT COUNT(*) FROM eval_results WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()[0]
            evals = conn.execute(
                "SELECT suite_name, passed, score_json, run_at "
                "FROM eval_results WHERE asset_id = ? "
                "ORDER BY run_at DESC, rowid DESC LIMIT ?",
                (asset_id, eval_limit),
            ).fetchall()
            asset["eval_results"] = [
                {"suite_name": e["suite_name"], "passed": bool(e["passed"]),
                 "score": e["score_json"], "run_at": e["run_at"]}
                for e in evals
            ]
            asset["eval_results_total"] = eval_total
            asset["eval_results_truncated"] = eval_total > len(asset["eval_results"])
        finally:
            conn.close()
        return asset

    # NOTE: specific-path routes ({asset_id}/eval-history, {name}/diff) must be
    # registered before the catch-all {name}/{version} to prevent FastAPI from
    # matching e.g. /api/assets/foo/diff as name=foo, version=diff.
    @app.get(
        "/api/assets/{name:asset}/diff",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    def asset_spec_diff_endpoint(
        name: str,
        from_version: str = Query(..., alias="from_version"),
        to_version: str = Query(..., alias="to_version"),
    ) -> dict[str, Any]:
        # Each value must be one safe path segment (no '\\', '..', '.', NUL). A registered
        # name may also hold '/'; it only reaches the registry, never the filesystem.
        for param, val in (
            ("name", name.replace("/", "_")),
            ("from_version", from_version),
            ("to_version", to_version),
        ):
            if not is_safe_path_segment(val):
                raise HTTPException(status_code=400, detail=f"invalid {param}")

        from novafabric.registry.service import (
            AssetNotFoundError,
            asset_spec,
            latest_selector_note,
        )
        from novafabric.registry.service import get_asset as _get_asset
        from novafabric.registry.spec_diff import spec_field_diff

        try:
            asset_from = _get_asset(name, from_version, db_path=db_path)
        except AssetNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))

        try:
            asset_to = _get_asset(name, to_version, db_path=db_path)
        except AssetNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))

        added, removed, changed = spec_field_diff(asset_spec(asset_from), asset_spec(asset_to))
        result: dict[str, Any] = {
            "name": name,
            "from_version": from_version,
            "to_version": to_version,
            "changed": [{"key": k, **v} for k, v in changed.items()],
            "added": [{"key": k, "value": v} for k, v in added.items()],
            "removed": [{"key": k, "value": v} for k, v in removed.items()],
            "identical": not (added or removed or changed),
        }
        notes = [
            note
            for version, asset in ((from_version, asset_from), (to_version, asset_to))
            if (note := latest_selector_note(name, version, asset["version"], db_path=db_path))
        ]
        if notes:
            result["latest_notes"] = notes
        return result

    @app.get("/api/assets/{asset_id}/eval-history", dependencies=[Depends(verify_token)])
    async def eval_history_endpoint(
        asset_id: str,
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            # Verify asset exists
            exists = conn.execute(
                "SELECT 1 FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
            if not exists:
                raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")

            rows = conn.execute(
                "SELECT id, suite_name, passed, score_json, run_at "
                "FROM eval_results WHERE asset_id = ? "
                "ORDER BY run_at DESC, rowid DESC LIMIT ?",
                (asset_id, limit),
            ).fetchall()
        finally:
            conn.close()

        return {
            "asset_id": asset_id,
            "history": [
                {
                    "eval_id": str(row["id"]),
                    "suite_name": row["suite_name"],
                    "passed": bool(row["passed"]),
                    "score": _extract_score(row["score_json"]),
                    "run_at": row["run_at"],
                }
                for row in rows
            ],
        }

    # NOTE: /api/assets/{asset_id}/approvals must be registered before the
    # catch-all {name}/{version} route to prevent FastAPI matching "approvals"
    # as the version segment.
    @app.get("/api/assets/{asset_id}/approvals", dependencies=[Depends(verify_token)])
    async def get_approvals_endpoint(asset_id: str) -> dict[str, Any]:
        """Return approval records for an asset (by UUID): the 500 newest, oldest first.

        ``approvals_total`` counts them all; ``approvals_truncated`` says some are left out.
        """
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            # Resolve asset_id to name+version
            row = conn.execute(
                "SELECT name, version FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
            if not row:
                return {
                    "asset_id": asset_id,
                    "approvals": [],
                    "approvals_total": 0,
                    "approvals_truncated": False,
                    "required": 1,
                    "supported": True,
                }
            name, version = row["name"], row["version"]
            rows = conn.execute(
                """
                SELECT approver, approved_at, note FROM approvals
                WHERE asset_name = ? AND asset_version = ?
                ORDER BY approved_at DESC LIMIT 500
                """,
                (name, version),
            ).fetchall()[::-1]
            total = conn.execute(
                "SELECT COUNT(*) FROM approvals WHERE asset_name = ? AND asset_version = ?",
                (name, version),
            ).fetchone()[0]
        finally:
            conn.close()

        return {
            "asset_id": asset_id,
            "approvals": [
                {
                    "role": "reviewer",
                    "actor": r["approver"],
                    "note": r["note"],
                    "approved_at": r["approved_at"],
                }
                for r in rows
            ],
            "approvals_total": total,
            "approvals_truncated": total > len(rows),
            "required": 1,
            "supported": True,
        }

    @app.get(
        "/api/assets/{name:asset}/{version:asset_version}",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def get_asset_endpoint(
        name: str,
        version: str,
        eval_limit: int = Query(default=500, ge=1, le=500),
    ) -> dict[str, Any]:
        """Asset detail by name and version, with its newest eval results.

        Bounded (ADR-0199): at most ``eval_limit`` ``eval_results``, with the true
        ``eval_results_total`` and the ``eval_results_truncated`` flag.
        """
        from novafabric.registry.service import AssetNotFoundError, latest_selector_note
        from novafabric.registry.service import get_asset as _get_asset
        from novafabric.registry.store import get_connection

        try:
            asset = _get_asset(name, version, db_path=db_path)
        except AssetNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))

        # Pull eval results too.
        conn = get_connection(db_path)
        try:
            eval_total = conn.execute(
                "SELECT COUNT(*) FROM eval_results WHERE asset_id = ?", (asset["id"],)
            ).fetchone()[0]
            evals = conn.execute(
                "SELECT suite_name, passed, score_json, run_at "
                "FROM eval_results WHERE asset_id = ? "
                "ORDER BY run_at DESC, rowid DESC LIMIT ?",
                (asset["id"], eval_limit),
            ).fetchall()
            asset["eval_results"] = [
                {
                    "suite_name": e["suite_name"],
                    "passed": bool(e["passed"]),
                    "score": e["score_json"],
                    "run_at": e["run_at"],
                }
                for e in evals
            ]
            asset["eval_results_total"] = eval_total
            asset["eval_results_truncated"] = eval_total > len(evals)
        finally:
            conn.close()
        note = latest_selector_note(name, version, asset["version"], db_path=db_path)
        if note:
            asset["latest_note"] = note
        return asset

    # ---------- Evidence list / detail (GET — read-only) ----------

    from novafabric.serve.evidence_verify import BundleVerdictCache  # noqa: PLC0415

    # One verdict cache per app (never module-global): the list and detail routes
    # report the shared verifier's verdict without re-verifying an unchanged file.
    # A verdict is cached per archive, so its proof limit is the server's, not a request's.
    _verdict_bounds = read_bounds(diff_configured, shared=diff_shared, headers={})
    _evidence_verdicts = BundleVerdictCache(
        proof_limits=None if _verdict_bounds is None else _read_limits(_verdict_bounds)
    )

    @app.get("/api/evidence", dependencies=[Depends(verify_token)])
    async def list_evidence_endpoint(
        request: Request,
        limit: int = Query(_EVIDENCE_LIST_MAX, ge=1, le=_EVIDENCE_LIST_MAX),
    ) -> Response:
        # S3 scale slice: bound the per-zip manifest reads so a huge evidence
        # directory can't make this endpoint open every archive on every call.
        # Off the event loop: opens + hashes up to `capped` zip archives (B4).
        capped = clamp_limit(limit, _EVIDENCE_LIST_MAX)
        bundles, total = await asyncio.get_running_loop().run_in_executor(
            evidence_reads,
            functools.partial(_list_evidence_bundles, limit=capped, verdicts=_evidence_verdicts),
        )
        payload = {
            "bundles": bundles,
            "count": len(bundles),
            "total": total,
            "truncated": total > len(bundles),
        }
        return conditional_json(request, payload, max_age=30)

    # Tickets and token re-checks for the live streams. The log filter is also
    # installed here, for an app run under uvicorn without ``nova serve``.
    install_token_redaction()
    _stream_auth = StreamAuth(token, recheck_s=recheck_seconds(), watch_session=sessions.watch)
    app.state.stream_auth = _stream_auth
    app.include_router(build_stream_tickets_router(verify_token, stream_auth=_stream_auth))
    sessions.on_sign_out = _stream_auth.token_revoked
    app.include_router(build_browser_session_router(sessions))
    app.include_router(build_api_docs_router("/api/docs"))

    def _open_stream(
        request: Request, path: str, ticket: str | None, authorization: str | None
    ) -> StreamCredential:
        """A stream's credential: the token in the header, or else a ticket."""
        bearer = extract_bearer(authorization)
        if bearer is None and isinstance(ticket, str):
            try:
                return _stream_auth.redeem_ticket(ticket, path)
            except StreamRefusedError as exc:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
                ) from None
        verify_token(None, authorization)
        try:
            return _stream_auth.credential_for(
                bearer or "", session=request.scope.get(SESSION_SCOPE_KEY)
            )
        except StreamRefusedError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
            ) from None

    def _reserve_stream(credential: StreamCredential) -> Callable[[], None]:
        try:
            return _stream_auth.reserve(credential)
        except TooManyStreamsError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from None

    def _metrics_credential(
        request: Request,
        ticket: str | None = Query(default=None),
        authorization: str | None = Header(default=None),
    ) -> StreamCredential:
        return _open_stream(request, "/metrics/stream", ticket, authorization)

    # Single-use download tickets: a browser download is a navigation and cannot
    # send a header, so the dashboard mints a ticket (header-authenticated) and
    # navigates with ``?ticket=`` instead of putting the token in the URL.
    _download_tickets = DownloadTicketStore()
    app.state.download_tickets = _download_tickets

    def verify_download_credential(
        request: Request,
        bundle_id: str,
        ticket: str | None = Query(default=None),
        t: str | None = Query(default=None, alias="token"),
        authorization: str | None = Header(default=None),
    ) -> bool:
        """The token (header or query), or else a ticket minted for this bundle.

        Returns whether the credential holds ``admin``.
        """
        if ticket is None or t or extract_bearer(authorization) is not None:
            verify_token(t, authorization)
            return full_paths(request)
        try:
            redeemed = _download_tickets.redeem(ticket, bundle_id)
        except TicketBundleMismatchError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
        except TicketInvalidError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
            ) from None
        # An issued token revoked after minting voids its tickets. The server token
        # has no record and cannot be revoked (credential_digest is None).
        if redeemed.credential_digest is not None and not token_store.is_active_digest(
            redeemed.credential_digest
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="the token that minted this download ticket has been revoked",
            )
        if redeemed.session is not None and not sessions.is_live(redeemed.session):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="the browser session that minted this download ticket has ended",
            )
        return redeemed.full

    def _issued_credential_digest(t: str | None, authorization: str | None) -> str | None:
        """Digest of the issued token behind this request; None for the server token."""
        candidate = extract_bearer(authorization) or t
        if not candidate or _consteq(candidate, token):
            return None
        # verify_token accepted this bearer, so it is the server token or an issued one.
        # Not found now means the issued token ended since: refuse, never let a ticket
        # pass as the server token's, which nothing can revoke.
        if not token_store.find_active(candidate):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing or invalid token",
            )
        return token_store.digest(candidate)

    @app.get("/api/evidence/{bundle_id}/download", response_model=None)
    async def download_evidence_endpoint(
        bundle_id: str, full: bool = Depends(verify_download_credential)
    ) -> Any:
        """Download the Evidence Bundle ZIP.

        Authenticated by the token, or by ``?ticket=`` from
        ``POST /api/evidence/{bundle_id}/download-ticket`` (single use, ~60 s,
        this bundle only). The file is opened without following a link and
        streamed from that descriptor: a symlink, FIFO or other non-regular file
        is a 422, a missing bundle a 404. The response is never cached.

        Below ``admin``, a bundle that holds hidden files (``.seal/`` aside) or the
        recorded reason why a capsule was left unsealed is a 403: the bundle is
        signed, so it is sent whole or not at all.
        """
        # FileResponse(path) re-opened the path at send time and followed links.
        from fastapi.responses import StreamingResponse  # noqa: PLC0415
        from starlette.background import BackgroundTask  # noqa: PLC0415

        from novafabric.serve.evidence_verify import (  # noqa: PLC0415
            iter_file_chunks,
        )

        _validate_bundle_id(bundle_id)
        handle = _open_evidence_bundle(bundle_id)
        if not full:
            await asyncio.get_running_loop().run_in_executor(
                evidence_reads, _refuse_withheld_bundle, handle
            )
        size = os.fstat(handle.fileno()).st_size
        return StreamingResponse(
            iter_file_chunks(handle),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="evidence-{bundle_id}.zip"',
                "Content-Length": str(size),
                "Cache-Control": "private, no-store",
            },
            # Closes the descriptor even when the client disconnects first.
            background=BackgroundTask(handle.close),
        )

    def _refuse_withheld_bundle(handle: Any) -> None:
        """403, closing *handle*, for a bundle a caller below ``admin`` may not have."""
        refusal = refusal_below_admin(handle)
        if refusal is not None:
            handle.close()
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=refusal)

    def _check_downloadable(bundle_id: str, full: bool) -> None:
        """Raise the download route's own 400/403/404/422 before a ticket is minted."""
        _validate_bundle_id(bundle_id)
        with _open_evidence_bundle(bundle_id) as handle:
            if not full:
                _refuse_withheld_bundle(handle)

    app.include_router(
        build_download_tickets_router(
            verify_token,
            store=_download_tickets,
            check_bundle=_check_downloadable,
            reads=evidence_reads,
            credential_digest=_issued_credential_digest,
        )
    )

    def _open_evidence_bundle(bundle_id: str) -> Any:
        """Open a validated bundle id's ZIP, never through a link; HTTP errors on refusal."""
        from novafabric.serve.evidence_verify import open_bundle  # noqa: PLC0415

        try:
            return open_bundle(_nf_paths.evidence_dir(), bundle_id)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Evidence bundle '{bundle_id}' not found."
            ) from exc
        except CapsuleEntryError as exc:
            logger.warning(
                "evidence_bundle_not_followed",
                extra={"bundle_id": bundle_id, "reason": str(exc)[:200]},
            )
            raise HTTPException(
                status_code=422,
                detail=client_error_text(exc, where=f"Reading evidence bundle '{bundle_id}'"),
            ) from exc

    @app.get("/api/evidence/{bundle_id}", dependencies=[Depends(verify_token)])
    async def get_evidence_detail_endpoint(
        bundle_id: str, request: Request
    ) -> dict[str, Any]:
        """Show one bundle: its manifest and run attestation as data, plus the verdict.

        ``manifest``, ``dsse_statement`` and ``dsse_envelope`` are the bundle's own
        content, shown as data. ``verified``, ``run_id`` and ``run_ids`` come from the
        shared verifier (as ``POST …/verify``, cached per archive SHA-256): ``run_id``
        is the signed run when exactly one verifies, else the bundle id — never the
        manifest's unsigned label. The archive is copied once into a private snapshot
        and both the verdict and everything shown come from that copy, so an in-place
        rewrite can never put forged content beside ``verified: true`` (review r8).
        ``signing_key_fingerprint`` is the ``sha256:`` SPKI fingerprint of the key
        whose signatures verified (``signer_fingerprints`` lists every one), null when
        none did or more than one key signed. ``members_signed`` /
        ``unsigned_members`` report member coverage (ADR-0011 Amendment 7). Every
        member is read with a size bound; a ``manifest.json`` over the limit, or an
        archive over the snapshot bound, is a 413.

        Below ``admin``, files hidden by their name (``.seal/`` aside) are left out of
        ``files``, ``manifest.artifacts``, the statement's ``not_covered_by_seal``
        records and ``unsigned_members``, ``withheld_files`` counts them, and
        ``dsse_envelope`` is empty when its signed payload names one.
        """
        from novafabric.evidence.bundle_verify import TrustedKeysError  # noqa: PLC0415
        from novafabric.serve.evidence_verify import evidence_trust_anchors  # noqa: PLC0415

        _validate_bundle_id(bundle_id)
        try:
            anchors = evidence_trust_anchors()
        except TrustedKeysError as exc:
            logger.error("evidence_trust_list_unusable", extra={"reason": str(exc)[:300]})
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="Reading the evidence signer trust list"),
            ) from exc
        handle = _open_evidence_bundle(bundle_id)
        # Off the event loop: reads, hashes and verifies ZIP members.
        detail = await asyncio.get_running_loop().run_in_executor(
            evidence_reads, _evidence_detail, bundle_id, handle, anchors
        )
        return detail if full_paths(request) else detail_below_admin(detail)

    def _bounded_member(zf: Any, name: str, limit: int) -> bytes:
        """Read archive member *name*, refusing more than *limit* bytes (413)."""
        from novafabric.evidence.bundle_verify import open_member  # noqa: PLC0415

        with open_member(zf, name) as member:
            data = member.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(
                status_code=413, detail=f"{name} is larger than {limit} bytes"
            )
        return bytes(data)

    def _evidence_detail(bundle_id: str, handle: Any, anchors: list[bytes]) -> dict[str, Any]:
        import json as _json
        import zipfile

        from novafabric.evidence.bundle_verify import (  # noqa: PLC0415
            MEMBER_READ_ERRORS,
            BundleArchiveError,
            BundleTooLargeError,
            check_json_size,
            read_bundle_manifest,
        )
        from novafabric.evidence.selection import _unique_keys  # noqa: PLC0415

        manifest: dict[str, Any] = {}
        dsse_statement: dict[str, Any] = {}
        dsse_envelope: dict[str, Any] = {}
        files: list[dict[str, Any]] = []

        with handle:
            try:
                verdict, snapshot = _evidence_verdicts.snapshot_verdict(
                    handle,
                    bundle_id,
                    trusted_public_pems=anchors,
                    tsa_chain_check=_bundle_tsa_chain_ok,
                )
            except BundleTooLargeError as exc:
                raise HTTPException(status_code=413, detail=_too_large_text(exc)) from exc
        size_bytes = os.fstat(snapshot.fileno()).st_size
        fingerprints = list(verdict.signer_fingerprints)
        signing_key_fingerprint = fingerprints[0] if len(fingerprints) == 1 else None

        detail_errors: tuple[type[BaseException], ...] = (
            *MEMBER_READ_ERRORS,
            UnicodeDecodeError,
        )
        try:
            with snapshot:
                zf = zipfile.ZipFile(snapshot, "r")
                names = zf.namelist()

                # Manifest (bounded; absent → {})
                if "manifest.json" in names:
                    try:
                        manifest = read_bundle_manifest(zf)
                    except BundleTooLargeError as exc:
                        raise HTTPException(status_code=413, detail=_too_large_text(exc)) from exc
                    except BundleArchiveError:
                        manifest = {}

                # DSSE envelope
                dsse_path = "attestations/run.intoto.json"
                if dsse_path in names:
                    raw = _bounded_member(zf, dsse_path, _EVIDENCE_MEMBER_MAX_BYTES)
                    try:
                        check_json_size(raw)
                        envelope_raw = _json.loads(raw, object_pairs_hook=_unique_keys)
                    except (ValueError, RecursionError):
                        envelope_raw = None  # the verdict already says unverified
                    if isinstance(envelope_raw, dict):
                        dsse_envelope = envelope_raw
                    # Decode payload field (base64)
                    payload_b64 = dsse_envelope.get("payload", "")
                    if payload_b64:
                        try:
                            payload = base64.b64decode(payload_b64 + "==")
                            check_json_size(payload)
                            decoded = _json.loads(payload, object_pairs_hook=_unique_keys)
                        except Exception:  # noqa: BLE001
                            decoded = None
                        dsse_statement = decoded if isinstance(decoded, dict) else {}

                # File list
                files = sorted(
                    [
                        {"path": info.filename, "size_bytes": info.compress_size}
                        for info in zf.infolist()
                    ],
                    key=lambda f: f["path"],
                )
        except detail_errors:
            raise _BundleNotReadable(f"Bundle '{bundle_id}' is not a valid ZIP.") from None

        timestamp = manifest.get("created_at") or manifest.get("timestamp") or ""

        return {
            "bundle_id": bundle_id,
            "run_id": verdict.run_id or bundle_id,
            "run_ids": list(verdict.run_ids),
            "verified": verdict.verified,
            "signer_trust": verdict.signer_trust,
            "timestamp": timestamp,
            "size_bytes": size_bytes,
            "manifest": manifest,
            "dsse_statement": dsse_statement,
            "dsse_envelope": dsse_envelope,
            "signing_key_fingerprint": signing_key_fingerprint,
            "signer_fingerprints": fingerprints,
            "members_signed": verdict.members_signed,
            "unsigned_members": list(verdict.unsigned_members),
            "files": files,
        }

    @app.post("/api/evidence/{bundle_id}/verify", dependencies=[Depends(verify_token)])
    async def verify_evidence_endpoint(bundle_id: str, request: Request) -> dict[str, Any]:
        """Verify an evidence bundle with the same verifier as ``nova verify <bundle>.zip``.

        Runs the bundle's whole recipe (``evidence/bundle_verify.verify_bundle_archive``):
        every artifact digest, no missing/unlisted/duplicate member, ``manifest_hash``,
        every attestation's DSSE signature, and each signed subject recomputed from the
        bundle's own content. ``valid`` is that verdict, plus the RFC 3161 token
        (``timestamp_ok``/``timestamp_trust``; "anchored" only when ``tsa_ca_certs`` in
        novaseal.yaml validate the TSA chain) and the local NovaSeal log
        (``log_integrity_ok``, null when not configured).

        The verifying key ships inside the bundle, so ``valid`` alone proves the bundle
        is consistent, not who signed it. ``signer_trust`` says which:
        "anchored" (every signer is in the operator's trust list,
        ``NOVAFABRIC_EVIDENCE_TRUSTED_KEYS``), "unanchored" (no trust list configured:
        origin not established), "untrusted" (a signer is not in the list; ``valid`` is
        false) or "none" (no signature verified).

        ``run_ids`` lists every run a verified run statement signs; ``run_id`` is that
        run when exactly one verified, else null. ``manifest.json`` is unsigned, so a
        subject, label or top-level ``run_id`` no verified statement signs fails the
        bundle and is never reported; the local log is checked only for signed runs.

        ``members_signed`` is true when the bundle's members statement covers every
        member and the manifest's fields (ADR-0011 Amendment 7); a rewritten member
        then fails ``valid``. A legacy bundle without one can be ``valid`` with
        ``members_signed: false``: ``unsigned_members`` names what no signature covers.

        Below ``admin``, ``seal_notes`` and ``unsigned_members`` write a file hidden by
        its name (``.seal/`` aside) as "(hidden file N)", and an ``errors`` line that
        names one keeps only which check failed.
        """
        import zipfile  # noqa: PLC0415

        from novafabric.evidence.bundle_verify import (  # noqa: PLC0415
            BundleArchiveError,
            BundleTooLargeError,
            TrustedKeysError,
        )
        from novafabric.serve.evidence_verify import (  # noqa: PLC0415
            BundleProofTooLargeError,
            evidence_trust_anchors,
            verify_bundle_file,
        )
        from novafabric.trust.novaseal import timestamp_trust_for  # noqa: PLC0415

        _validate_bundle_id(bundle_id)
        try:
            anchors = evidence_trust_anchors()
        except TrustedKeysError as exc:
            # A configured anchor that cannot be read must never degrade to "no anchor".
            logger.error("evidence_trust_list_unusable", extra={"reason": str(exc)[:300]})
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="Reading the evidence signer trust list"),
            ) from exc
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        try:
            check = await asyncio.get_running_loop().run_in_executor(
                evidence_reads,
                functools.partial(
                    verify_bundle_file,
                    _nf_paths.evidence_dir(),
                    bundle_id,
                    trusted_public_pems=anchors,
                    tsa_chain_check=_bundle_tsa_chain_ok,
                    proof_limits=None if bounds is None else _read_limits(bounds),
                ),
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Evidence bundle '{bundle_id}' not found."
            ) from exc
        except BundleProofTooLargeError as exc:
            over = whole_file_detail(exc.measure, exc.limit, exc.name)
            raise HTTPException(status_code=413, detail=f"Not verified: {over}") from exc
        except BundleTooLargeError as exc:
            raise HTTPException(status_code=413, detail=_too_large_text(exc)) from exc
        except (
            zipfile.BadZipFile,
            NotImplementedError,  # a newer ZIP format version
            UnicodeDecodeError,  # a member name that is not the UTF-8 it claims
            BundleArchiveError,
            CapsuleEntryError,
        ) as exc:
            raise _BundleNotReadable(
                client_error_text(
                    exc,
                    where="evidence bundle verify",
                    message=f"Bundle '{bundle_id}' is not a valid ZIP",
                )
            ) from without_document(exc)

        fields = check.fields()
        problems = check.outcome.problems()
        if not full_paths(request):
            fields = bundle_verify_below_admin(fields, check.outcome.signatures)
            copies = check.outcome.signatures.capsule_copies
            problems = list(dict.fromkeys(cut_line(p, copies) for p in problems))
        errors = problems + check.timestamp_errors
        # Only runs a verified run statement signs are reported or looked up
        # locally: manifest.json (and the bundle's file name) are unsigned.
        log_integrity_ok, seal_available = await off_loop.one_at_a_time(
            _evidence_local_seal, check.run_ids, errors
        )
        return {
            "bundle_id": bundle_id,
            "run_id": check.run_id,
            "valid": check.ok and log_integrity_ok is not False,
            **fields,
            "timestamp_trust": timestamp_trust_for(check.timestamp_ok, check.tsa_chain_ok),
            "log_integrity_ok": log_integrity_ok,
            "seal_available": seal_available,
            # The seal checks name the operator's key, CA and log files.
            "errors": shown_record(errors, full=full_paths(request)),
        }

    def _evidence_local_seal(
        run_ids: list[str], errors: list[str]
    ) -> tuple[bool | None, bool]:
        """NovaSeal Merkle-log check of the *local* capsules of the signed runs.

        ``(log_integrity_ok, seal_available)``: False when any local sealed capsule
        of a signed run fails its log check, or the signing profile or a check
        raises (the reason and the exception type are appended to *errors*), True
        when at least one was checked and none failed, ``None`` when NovaSeal is
        not configured or no local sealed capsule exists.
        This checks capsules on this host, not the bundle's copies; those are
        covered by their signed run subjects.
        """
        log_integrity_ok: bool | None = None
        seal_available = False
        try:
            from novafabric.trust.novaseal.config import load_signing_profile
            profile = load_signing_profile()
            if profile is not None:
                seal_available = True
                for run_id in run_ids:
                    try:
                        run_ok = _local_run_log_ok(run_id, profile, errors)
                    except Exception as exc:  # noqa: BLE001 — unchecked is not a pass
                        errors.append(
                            f"run {run_id}: "
                            + client_error_text(exc, where="capsule verification")
                            + f" [{type(exc).__name__}]"
                        )
                        run_ok = False
                    if run_ok is not None:
                        log_integrity_ok = run_ok and log_integrity_ok is not False
        except Exception as exc:  # noqa: BLE001 — as the run verify route
            # "Not configured" returns None above; anything raised is a failure.
            errors.append(
                "NovaSeal config: "
                + client_error_text(exc, where="loading the NovaSeal signing profile")
                + f" [{type(exc).__name__}]"
            )
            return False, True
        return log_integrity_ok, seal_available

    def _local_run_log_ok(run_id: str, profile: Any, errors: list[str]) -> bool | None:
        """Log check of the local sealed capsule *run_id*; None when there is none."""
        try:
            cdir = _resolve_capsule(run_id, capsule_dir)
        except HTTPException as exc:
            if exc.status_code == 403:
                raise  # present but refused: not the same as absent
            return None
        if not os.path.lexists(cdir / ".seal"):
            return None
        # verify_capsule opens the configured log only if it already exists.
        # NovaSeal(...) opened it for writing and so created merkle_db on a
        # verifier's machine (verification must create nothing, ADR-0297 S2).
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            verify_capsule,
        )

        seal_result = verify_capsule(cdir, profile).result
        if not seal_result.log_integrity_ok:
            errors.extend(seal_result.errors)
        return bool(seal_result.log_integrity_ok)

    @app.get("/api/lineage/provenance/{ref:path}", dependencies=[Depends(verify_token)])
    async def lineage_provenance(
        ref: str, depth: int = Query(default=5, ge=1, le=20), kind: str | None = None,
    ) -> dict[str, Any]:
        from novafabric.lineage._store import LineageStore

        store = LineageStore(db_path=db_path)
        stored = store.resolve_ref(ref, kind)
        most = _reports.MAX_REPORT_ROWS
        rows = store.provenance(stored, kind, depth, limit=most + 1)
        more = len(rows) > most
        return {
            "ref": ref,
            "depth": depth,
            # An empty list means "no ancestors" only when the graph knows the ref.
            "known": store.has_node(stored, kind),
            "ancestors": rows[:most],
            "truncated": more or store.cut_by_depth(stored, kind, depth, limit=most + 1),
            "nodes_truncated": more,  # over the row limit: a greater depth cannot help
        }

    @app.get("/api/lineage/blast-radius/{ref:path}", dependencies=[Depends(verify_token)])
    async def lineage_blast_radius(
        ref: str, depth: int = Query(default=5, ge=1, le=20), kind: str | None = None,
    ) -> dict[str, Any]:
        from novafabric.lineage._store import LineageStore

        store = LineageStore(db_path=db_path)
        stored = store.resolve_ref(ref, kind)
        most = _reports.MAX_REPORT_ROWS
        rows = store.blast_radius(stored, kind, depth, limit=most + 1)
        more = len(rows) > most
        return {
            "ref": ref,
            "depth": depth,
            # An empty list means "nothing depends on it" only when the graph knows it.
            "known": store.has_node(stored, kind),
            "descendants": rows[:most],
            "truncated": more
            or store.cut_by_depth(stored, kind, depth, downstream=True, limit=most + 1),
            "nodes_truncated": more,  # over the row limit: a greater depth cannot help
        }

    @app.get("/api/lineage/replay-chain/{run_id}", dependencies=[Depends(verify_token)])
    async def lineage_replay_chain(run_id: str) -> dict[str, Any]:
        from novafabric.lineage._store import LineageStore

        store = LineageStore(db_path=db_path)
        most = _reports.MAX_REPORT_ROWS
        rows = store.replay_chain(run_id, limit=most + 1)
        return {
            "run_id": run_id,
            "known": store.has_node(run_id, "run"),
            "chain": rows[:most],
            "truncated": len(rows) > most or store.replay_chain_cut(run_id, limit=most + 1),
        }

    @app.get("/api/lineage/time-travel/{ref:path}", dependencies=[Depends(verify_token)])
    def lineage_time_travel(  # not async: two deep queries would stall the event loop
        ref: str,
        at: str = Query(..., description="ISO-8601 timestamp"),
        depth: int = Query(default=5, ge=1, le=20),
    ) -> dict[str, Any]:
        from novafabric.lineage._store import LineageStore

        store = LineageStore(db_path=db_path)
        # time_travel may not be implemented on all backends; catch AttributeError.
        # The SQLite backend supports a limited temporal query: returns edges whose
        # created_at <= `at`.  Pass `at` as the `asof` argument.
        stored = store.resolve_ref(ref)
        try:
            limit = 5000
            rows = store.time_travel(stored, asof=at, depth=depth, limit=limit + 1)
            ancestors = rows[:limit]
            # Cut by the edge limit, or else by the depth limit.
            truncated = len(rows) > limit or len(
                store.time_travel(stored, asof=at, depth=depth + 1, limit=limit + 1)
            ) > len(rows)
        except AttributeError:
            ancestors = None  # backend doesn't support it
            truncated = False
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="'at' is not an ISO-8601 timestamp in the years 1 to 9999 (UTC)",
            ) from None
        return {
            "ref": ref,
            "at": at,
            "depth": depth,
            "supported": ancestors is not None,
            # An empty list means "no edges yet" only when the graph knows the ref.
            "known": bool(ancestors) or store.has_node(stored),
            "ancestors": ancestors or [],
            "truncated": truncated,
        }

    @app.get("/api/lineage/edges", dependencies=[Depends(verify_token)])
    async def lineage_edges(
        limit: int = Query(default=2000, ge=1, le=20000),
        cursor: str | None = Query(
            default=None,
            description=(
                "Opaque keyset cursor over (created_at, edge_id) from a "
                "previous response's next_cursor; O(page) paging"
            ),
        ),
    ) -> dict[str, Any]:
        """Return lineage edges (newest-first). Powers the dashboard's full-DAG view.

        Bounded (ADR-0199): at most ``limit`` edges per page, with an additive
        keyset ``cursor``/``next_cursor`` pair, the true ``total`` edge count,
        and ``truncated: true`` whenever older edges were not returned.
        """
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            # Lineage tables are created by LineageStore on first use; check if they exist.
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            if "lineage_edges" not in tables:
                return {
                    "count": 0,
                    "edges": [],
                    "total": 0,
                    "next_cursor": None,
                    "truncated": False,
                }

            total = conn.execute(
                "SELECT COUNT(*) FROM lineage_edges"
            ).fetchone()[0]
            after = _decode_cursor(cursor)
            where = ""
            params: list[Any] = []
            if after is not None:
                # Keyset seek matching the DESC sort: strictly older than the
                # (created_at, edge_id) cursor position.
                where = "WHERE (e.created_at, e.edge_id) < (?, ?)"
                params = [after[0], after[1]]
            # limit+1 probe: the extra row only signals that more pages exist.
            rows = conn.execute(
                f"""
                SELECT e.edge_id, e.edge_type, e.capsule_run_id,  -- noqa
                       e.confidence, e.created_at, e.payload,
                       ns.kind AS source_kind, ns.ref AS source_ref,
                       nt.kind AS target_kind, nt.ref AS target_ref
                FROM lineage_edges e
                JOIN lineage_nodes ns ON ns.node_id = e.source_id
                JOIN lineage_nodes nt ON nt.node_id = e.target_id
                {where}
                ORDER BY e.created_at DESC, e.edge_id DESC
                LIMIT ?
                """,
                (*params, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]

            edges = []
            for r in rows:
                payload = {}
                try:
                    payload = stored_json(r["payload"] or "{}", dict)
                except (ValueError, TypeError, RecursionError):
                    pass
                edges.append({
                    "edge_id": r["edge_id"],
                    "edge_type": r["edge_type"],
                    "source": f"{r['source_kind']}:{r['source_ref']}",
                    "target": f"{r['target_kind']}:{r['target_ref']}",
                    "capsule_run_id": r["capsule_run_id"],
                    "confidence": r["confidence"] or "observed",
                    "created_at": r["created_at"],
                    "direction": "source_to_target",
                    "schema_version": payload.get("schema_version", "0.1.0"),
                    "emitter": payload.get(
                        "emitter", {"name": "novafabric.lineage", "version": "unknown"}
                    ),
                })
            next_cursor: str | None = None
            if has_more and edges and edges[-1].get("created_at"):
                next_cursor = _encode_cursor(
                    edges[-1]["created_at"], edges[-1]["edge_id"]
                )
            return {
                "count": len(edges),
                "edges": edges,
                "total": total,
                "next_cursor": next_cursor,
                "truncated": has_more,
            }
        finally:
            conn.close()

    @app.post("/api/lineage/import", dependencies=[Depends(verify_token)])
    @record_call(
        "lineage_import",
        _of_capsule_path("nova lineage import", require_manifest=False),
    )
    async def lineage_import_endpoint(
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Import capsule lineage events into the store — mirrors `nova lineage import`."""
        require_types(body, strings=("capsule_path",))
        capsule_path_str: str = body.get("capsule_path", "")
        if not capsule_path_str:
            raise HTTPException(status_code=422, detail="capsule_path is required")
        # A bare run id names a directory under the capsule dir; anything else is
        # a path confined to the read roots (serve.paths).
        cap_dir = await off_loop.in_thread(
            _capsule_target, str(capsule_path_str), require_manifest=False
        )
        try:
            from novafabric._capsule_incomplete import (  # noqa: PLC0415
                NO_MANIFEST,
                RUNNING,
                UNREADABLE,
                folders_without_manifest,
                shown_folder_name,
            )
            from novafabric.lineage._importer import (  # noqa: PLC0415
                import_capsule_dir,
                index_capsule_lineage,
            )

            # A run id resolves to the capsule itself; import_capsule_dir walks a
            # directory's *children*, so it imported nothing (review serve-06).
            # Decided once: the directory can change while the import is awaited.
            single = (cap_dir / "capsule.yaml").is_file()
            if single:
                results = [await off_loop.one_at_a_time(index_capsule_lineage, cap_dir)]
            else:
                results = await off_loop.one_at_a_time(import_capsule_dir, cap_dir)
            # Folders the scan of a runs directory cannot take for capsules.
            lost = (
                {} if single
                else await off_loop.one_at_a_time(folders_without_manifest, cap_dir)
            )
            lost_fields: dict[str, list[str]] = {}
            lost_note = ""
            for reason, key, said in (
                (NO_MANIFEST, "folders_without_capsule_yaml",
                 "hold capsule records but no capsule.yaml and were not imported"),
                (UNREADABLE, "folders_unreadable", "cannot be read and were not imported"),
                (RUNNING, "folders_with_running_capture",
                 "have a capture running and were not imported"),
            ):
                if names := [shown_folder_name(n) for n, why in lost.items() if why == reason]:
                    lost_fields[key] = names
                    lost_note += f"; {len(names)} folder(s) {said}"
            if not results:
                return {
                    "ok": False,
                    "capsule_path": capsule_path_str,
                    "imported": 0,
                    "skipped": 0,
                    "file_count": 0,
                    "note": "no capsule found: neither a capsule nor a directory of capsules"
                    + lost_note,
                    **lost_fields,
                }
            # The lineage store is a derived index, so a broken seal is named, not
            # refused (as `/api/kg/ingest` does).
            invalid = await _seal_invalid_dirs(
                cap_dir if single else cap_dir / r.folder for r in results
            )
            imported = sum(r.edges_indexed for r in results)
            skipped = sum(1 for r in results if r.skipped)
            # Named, without the parser's text: it can quote the capsule.
            bad = sorted(r.folder for r in results if r.invalid)
            note = f"Imported {imported} lineage event(s) from {len(results)} capsule(s)"
            if bad:
                note += f"; {len(bad)} capsule(s) have lineage that could not be imported"
            note += lost_note
            return {
                "ok": not bad and not set(lost.values()) - {RUNNING},
                "capsule_path": capsule_path_str,
                "imported": imported,
                "skipped": skipped,
                "file_count": len(results),
                "note": note,
                **({"invalid_runs": [shown_folder_name(b) for b in bad]} if bad else {}),
                **lost_fields,
                **(
                    {"seal_invalid_runs": sorted(shown_folder_name(Path(d).name) for d in invalid)}
                    if invalid
                    else {}
                ),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "capsule_path": capsule_path_str,
                "imported": 0,
                "skipped": 0,
                "note": client_error_text(exc, where="lineage import"),
            }

    @app.get("/api/lineage/{run_id}/emit-openlineage", dependencies=[Depends(verify_token)])
    async def lineage_emit_openlineage_endpoint(
        request: Request, run_id: str
    ) -> dict[str, Any]:
        """Return OpenLineage events for a capsule as JSON (nova lineage emit-openlineage)."""
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_lineage_to_limits(cdir, request, manifest=True)
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        async with off_loop.manifest_turn(request, cdir):
            # A read answer that sends nothing: what the command refuses is said beside the events.
            seal = await off_loop.in_thread(broken_seal, cdir, exported=True)
            skipped: dict[str, int] = {}
            try:
                from novafabric.lineage._openlineage import (  # noqa: PLC0415
                    build_events_from_capsule,
                    unexportable_reason,
                )

                def _events() -> tuple[list[dict[str, Any]], str | None]:
                    built = build_events_from_capsule(cdir, skipped=skipped)
                    return built, None if built else unexportable_reason(cdir)

                events, reason = await off_loop.in_thread(_events)
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "run_id": run_id,
                    "event_count": 0,
                    "events": [],
                    "error": client_error_text(exc, where="building OpenLineage events"),
                    **seal.fields(),
                }
        if reason is not None:
            return {
                "ok": False,
                "run_id": run_id,
                "event_count": 0,
                "events": [],
                "error": reason,
                **seal.fields(),
            }
        return {
            "ok": True,
            "run_id": run_id,
            "event_count": len(events),
            "events": encodable(events),
            "skipped_lines": sum(skipped.values()),
            **seal.fields(),
        }

    # ---------- OTLP GenAI ingest (NF-034, ADR-0098; experimental) ----------

    def _otlp_capsule_entry(
        capsule_id: str, manifest: dict[str, Any], result: Any, sealed: bool
    ) -> dict[str, Any]:
        reasons = (manifest.get("metadata") or {}).get("otlp.status_reasons")
        return {
            "capsule_id": capsule_id,
            "status": manifest.get("status"),
            "status_reasons": str(reasons).split(",") if reasons else [],
            "model_call_count": result.model_call_count,
            "tool_call_count": len(result.tool_calls),
            "sealed": sealed,
        }

    @app.post("/api/otlp/v1/traces")
    async def otlp_ingest_traces(
        request: Request, actor_fp: str = Depends(verify_token)
    ) -> dict[str, Any]:
        """Ingest OTLP OTel GenAI spans into a run capsule (NF-034, experimental).

        Accepts an ExportTraceServiceRequest as OTLP/HTTP **JSON** (default), or as
        OTLP/**protobuf** when the request ``Content-Type`` is
        ``application/x-protobuf`` (ADR-0177; needs the server to have the ``otlp``
        extra installed — otherwise a clear 400 is returned). Spans carrying
        gen_ai.* attributes become capsule events sealed at capture_level
        'ingested-otlp'; other spans are skipped (counted, never guessed). Both wire
        encodings converge on identical events.

        The capsule finalizes through the path ``nova capture`` uses (secret scan,
        manifest redaction, residual pass, ``evidence_digests``, and a seal only
        when a signing profile exists). ``sealed`` says whether it was sealed; a
        finalization failure keeps every ingested record, leaves the capsule
        unsealed and is reported in ``finalization_error`` (still a 200: the data
        was written).

        An export with no GenAI span writes no capsule. It is still a 200, logged as
        a warning (counts only), and ``partialSuccess.rejectedSpans`` says how many
        spans were not imported.

        A request is one capsule. With the server's ``NOVA_OTLP_SPLIT_TRACES=1``
        (experimental; a request cannot change this) each trace with GenAI spans
        gets its own, up to 32 traces; above that the request stays one capsule.
        ``capsules`` has one entry per capsule, and the other fields cover the whole
        request: ``capsule_id`` is the first written capsule's, ``sealed`` is true
        only if every capsule is sealed. A capsule that could not be written is an
        entry with a null ``capsule_id`` and ``write_error``: a response never names
        a capsule that was not written. Its spans are counted in
        ``partialSuccess.rejectedSpans``. The request is a 500 if none was written.

        The same request sent again with the same credential writes no second capsule
        (experimental): the answer names the ones it already made, and
        ``received_again`` says how often it came before. A capsule deleted since is
        not written again; its entry is ``{"capsule_id": null, "deleted": true}``.

        By default, OTLP ingest keeps span structure and keyed digests and
        withholds message content (``content: "digest"``; the withheld fields are
        listed in ``content_fields_withheld``). The server's
        ``NOVA_CAPTURE_LEVEL=forensic`` or ``air_gapped`` stores it (``content:
        "full"``); a request cannot change this. Each such ingest that writes a
        capsule appends one ``otlp.ingest.content_stored`` dashboard audit record
        (counts and ids, never content); a default ingest appends none.

        ``schema_urls_unknown`` lists the scope blocks' ``schemaUrl`` values other
        than the mapped version (redacted and cut; at most 16 entries), and
        ``schema_url_missing_spans`` counts the spans under none (experimental).
        Each is absent when there is nothing to say.
        """
        from novafabric.capsule._manifest_write import is_sealed  # noqa: PLC0415
        from novafabric.capture._ulid import new_ulid  # noqa: PLC0415
        from novafabric.otel import genai_ingest  # noqa: PLC0415
        from novafabric.otel.genai_ingest import (  # noqa: PLC0415
            CAPTURE_LEVEL,
            OTLPIngestError,
            ingest_otlp_json,
            ingest_otlp_json_by_trace,
            ingest_otlp_protobuf,
            ingest_otlp_protobuf_by_trace,
            split_traces_enabled,
        )
        from novafabric.serve import otlp_resend  # noqa: PLC0415
        from novafabric.serve.body_limits import (  # noqa: PLC0415
            finish_with_body,
            read_otlp_body,
        )
        from novafabric.serve.otlp_content_audit import record_content_stored  # noqa: PLC0415

        # Same 16 MiB bound as /api/otlp/v1/logs; read bounded, 413 past it.
        body = await read_otlp_body(request, genai_ingest.MAX_OTLP_TRACES_BYTES)
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        split = split_traces_enabled()

        def ingest() -> list[genai_ingest.GenAIIngestResult]:
            if content_type == "application/x-protobuf":
                return (
                    ingest_otlp_protobuf_by_trace(body)
                    if split
                    else [ingest_otlp_protobuf(body)]
                )
            payload = genai_ingest.load_otlp_json(body)
            return ingest_otlp_json_by_trace(payload) if split else [ingest_otlp_json(payload)]

        try:
            # Off the event loop: up to 16 MiB to decode, digest and search for secrets.
            results = await finish_with_body(request, asyncio.to_thread(ingest))
        except OTLPIngestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (ValueError, RecursionError) as exc:  # bad JSON, encoding or depth
            detail = client_error_text(
                exc, where="OTLP trace ingest", message="invalid JSON body"
            )
            raise HTTPException(status_code=400, detail=detail) from exc

        skipped = sum(r.skipped_spans + r.unclassified_spans for r in results)
        writable = [r for r in results if r.genai_spans]
        if not writable:
            seen = sum(r.spans_seen for r in results)
            # An exporter takes a 200 for success: say here and to it that nothing was
            # imported. Counts only, since span names are the sender's text.
            summary = (
                f"0 of {seen} spans imported: no OTel GenAI spans in payload; "
                "no capsule written"
            )
            logger.warning("OTLP trace ingest: %s", summary)
            nothing: dict[str, Any] = {
                "capsule_id": None,
                "spans_ingested": 0,
                "spans_skipped": skipped,
                "capture_level": CAPTURE_LEVEL,
                "note": "no OTel GenAI spans in payload; no capsule written",
            }
            if seen:
                nothing["partialSuccess"] = {"rejectedSpans": seen, "errorMessage": summary}
            return nothing

        async def store(attempt: otlp_resend.Attempt | None) -> dict[str, Any]:
            capsules: list[dict[str, Any]] = []
            # Stored by this request or by an earlier copy of it.
            stored: list[genai_ingest.GenAIIngestResult] = []
            rejected: list[genai_ingest.GenAIIngestResult] = []
            finalization_errors: list[str] = []
            first_failure: Exception | None = None
            again = 0
            for number, result in enumerate(writable):
                if attempt is not None and attempt.received_before:
                    state = await asyncio.to_thread(
                        otlp_resend.slot_state, attempt, number, capsule_dir
                    )
                    earlier = attempt.slots[number].capsule_id
                    if state == "deleted":
                        again += 1
                        logger.warning(
                            "OTLP trace ingest: a request was received again; its capsule %s "
                            "has been deleted and is not written again",
                            earlier,
                        )
                        capsules.append({"capsule_id": None, "deleted": True})
                        continue
                    if state == "kept":
                        again += 1
                        logger.warning(
                            "OTLP trace ingest: a request was received again (%d times before); "
                            "capsule %s is kept and no second one is written",
                            attempt.received_before,
                            earlier,
                        )
                        cdir = capsule_dir / earlier
                        await asyncio.to_thread(
                            otlp_resend.count_in_capsule, cdir, actor=f"serve:{actor_fp}"
                        )
                        manifest = (
                            await asyncio.to_thread(otlp_resend.stored_manifest, cdir) or {}
                        )
                        stored.append(result)
                        capsules.append(
                            _otlp_capsule_entry(cdir.name, manifest, result, is_sealed(cdir))
                        )
                        error = (manifest.get("metadata") or {}).get("finalization_error")
                        if error:
                            finalization_errors.append(
                                await asyncio.to_thread(
                                    _unfinalized_text, cdir.name, str(error)
                                )
                            )
                        continue
                # Scan + digest + optional seal (a TSA round trip) off the event loop.
                # The id is chosen here so a write that raises is still audited by
                # capsule id.
                run_id = attempt.slots[number].capsule_id if attempt else new_ulid()
                result.request_digest = attempt.digest if attempt else None
                try:
                    cdir, finalized = await asyncio.to_thread(
                        genai_ingest.write_ingest_capsule_finalized,
                        result,
                        capsule_dir,
                        run_id=run_id,
                    )
                except Exception as exc:  # noqa: BLE001 — the other traces still get written
                    record_content_stored(
                        result, capsule_id=run_id, actor_token_fp=actor_fp, write_error=exc
                    )
                    logger.warning(
                        "OTLP trace ingest: capsule %s was not written: %s",
                        run_id,
                        type(exc).__name__,
                    )
                    first_failure = first_failure or exc
                    rejected.append(result)
                    # No id: the response never names a capsule that was not written.
                    # The log and audit records above keep it for the operator.
                    capsules.append({"capsule_id": None, "write_error": "capsule write failed"})
                    continue
                record_content_stored(
                    result, capsule_id=cdir.name, actor_token_fp=actor_fp, finalized=finalized
                )
                if attempt is not None:
                    await asyncio.to_thread(otlp_resend.finish, attempt, number, cdir)
                stored.append(result)
                if "duplicate_span_id" in result.status_reasons:
                    logger.warning(
                        "OTLP trace ingest: capsule %s holds different spans with one span id; "
                        "all are kept, so its call and token totals may be too high",
                        cdir.name,
                    )
                capsules.append(
                    _otlp_capsule_entry(cdir.name, finalized.manifest, result, finalized.sealed)
                )
                if finalized.unsealed_reason is not None:
                    finalization_errors.append(
                        await asyncio.to_thread(
                            _unfinalized_text, cdir.name, finalized.unsealed_reason
                        )
                    )
            if first_failure is not None and not stored:
                # An error, so the exporter sends it again and the missing ones are written.
                raise first_failure

            # The keys are the sender's text: searched for secrets off the event loop.
            unmapped_keys, withheld_keys = await asyncio.to_thread(
                lambda: (
                    genai_ingest.attribute_keys_listed(
                        key for r in stored for key in r.unmapped_keys
                    ),
                    genai_ingest.attribute_keys_listed(
                        key for r in stored for key in r.withheld_keys
                    ),
                )
            )
            response: dict[str, Any] = {
                "capsule_id": next((c["capsule_id"] for c in capsules if c["capsule_id"]), None),
                "capsules": capsules,
                "spans_ingested": sum(r.genai_spans for r in stored),
                "spans_skipped": skipped,
                "model_call_count": sum(r.model_call_count for r in stored),
                "tool_call_count": sum(len(r.tool_calls) for r in stored),
                "capture_level": CAPTURE_LEVEL,
                "unmapped_attribute_keys": unmapped_keys,
                "content": writable[0].content_mode,
                "content_fields_withheld": withheld_keys,
                "sealed": all(entry.get("sealed", False) for entry in capsules),
            }
            if names_withheld := sum(r.names_withheld for r in stored):
                response["names_withheld"] = names_withheld
            if schema_urls := genai_ingest.schema_urls_listed(stored):
                response["schema_urls_unknown"] = schema_urls
            if unstated := sum(r.schema_url_missing_spans for r in stored):
                response["schema_url_missing_spans"] = unstated
            if left_out := sum(r.dropped_attributes for r in stored):
                response["attributes_dropped"] = left_out
                response["dropped_attribute_keys"] = genai_ingest.dropped_keys_listed(stored)
            if again and attempt is not None:
                response["received_again"] = attempt.received_before
            if finalization_errors:
                response["finalization_error"] = finalization_errors[0]
            if rejected:
                # The OTLP field a standard exporter reads: without it a 200 says every
                # span was accepted. Still a 200, so the written traces are not resent.
                response["partialSuccess"] = {
                    "rejectedSpans": sum(r.genai_spans for r in rejected),
                    "errorMessage": (
                        f"{len(rejected)} of {len(writable)} capsules could not be written"
                    ),
                }
            return response

        # The whole credential: the fingerprint in actor_fp is cut to 32 bits.
        credential = extract_bearer(request.headers.get("authorization")) or actor_fp

        async def store_once() -> dict[str, Any]:
            digest = await asyncio.to_thread(
                otlp_resend.request_digest,
                body,
                media_type=content_type,
                credential=credential,
                capsule_dir=capsule_dir,
                split=split,
            )
            if digest is None:
                return await store(None)
            async with otlp_resend.exclusive(digest):
                return await store(
                    await asyncio.to_thread(otlp_resend.begin, digest, len(writable))
                )

        # A sender that hangs up must not stop a write half-way and let its retry start
        # a second one beside it: the attempt runs on, and the retry waits for it.
        return await finish_with_body(request, store_once())

    # POST /api/otlp/v1/logs — span-less log records go to the sidecar store,
    # never into a capsule (ADR-0293, experimental).
    from novafabric.otel.logs_ingest import register_otlp_logs_route  # noqa: PLC0415

    register_otlp_logs_route(app, capsule_dir=capsule_dir, verify_token=verify_token)

    async def _compare_runs(
        request: Request, run_a: str, run_b: str, limit: int | None, offset: int
    ) -> dict[str, Any] | StreamingResponse:
        cdir_a = await off_loop.in_thread(_resolve_run_or_replay, run_a, capsule_dir)
        cdir_b = await off_loop.in_thread(_resolve_run_or_replay, run_b, capsule_dir)
        try:
            from novafabric.diff._engine import (
                CapsuleFileError,
                ComparisonTooLargeError,
                DiffEngine,
                ReadLimits,
                check_read_limits,
            )
        except (ImportError, ModuleNotFoundError):
            raise HTTPException(status_code=501, detail="diff engine unavailable")
        engine = DiffEngine()
        # Capsule reads + structural diff off the event loop (B4).
        try:
            bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
            limits = None if bounds is None else ReadLimits(*bounds)
            # Refuses an oversize pair before anything is loaded; the engine then
            # holds the same limits on what it reads, so growth does not pass them.
            if limits is not None:
                await asyncio.to_thread(check_read_limits, cdir_a, cdir_b, limits)
            report = await asyncio.to_thread(engine.compare, cdir_a, cdir_b, limits=limits)
        except ComparisonTooLargeError as exc:
            detail = too_large_detail(
                exc.measure, exc.limit, exc.found, run_a, run_b, exc.file,
                replays=_shown_replays(
                    (run_a, run_b), capsule_dir, full=full_paths(request)
                ),
            )
            raise HTTPException(status_code=413, detail=detail) from exc
        except CapsuleFileError as exc:
            # An unreadable or malformed capsule.yaml/env.lock is not a server
            # fault but input that cannot be compared (ADR-0303 Am. 2).
            detail = client_error_text(
                exc,
                where="run comparison",
                message=(
                    f"cannot compare {run_a} and {run_b}: "
                    f"{Path(exc.path).name}: {exc.public_reason}"
                ),
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        if hasattr(report, "model_dump"):
            return report.model_dump(mode="json")  # type: ignore[no-any-return]
        # DiffEngine returns the DiffReport dataclass. Its counts and has_changes are
        # properties, which the raw `report` serialization omits, so the canonical
        # as_dict() sections and the CLI gate's has_changes are added beside the
        # legacy keys (additive: existing callers keep `report`).
        response: dict[str, Any] = {"run_a_id": run_a, "run_b_id": run_b, "report": report}
        if hasattr(report, "as_dict"):
            canonical = report.as_dict()
            response["summary"] = canonical["summary"]
            response["sections"] = canonical["sections"]
            response["has_changes"] = report.has_changes
            # A side that fails its seal or carries capture flags is compared, and said.
            from novafabric.trust.trust_flags import pair_trust  # noqa: PLC0415

            response.update(await asyncio.to_thread(pair_trust, cdir_a, cdir_b, run_a, run_b))
            # False when ``has_changes`` is not conclusive (see DiffReport.is_complete).
            response["complete"] = canonical["complete"]
            # Record lines the engine could not read, per side (ADR-0303 Am. 1):
            # non-zero means the comparison above is incomplete.
            response["skipped_malformed_lines"] = canonical["skipped_malformed_lines"]
            # Paired calls whose keyed content digests could not be compared
            # (another installation's key, or no digest): not "unchanged".
            response["content_not_comparable"] = canonical["content_not_comparable"]
            # Streams too long to align exactly; absent when the alignment is exact.
            if "approximate_alignment" in canonical:
                response["approximate_alignment"] = canonical["approximate_alignment"]
            # Calls capture did not record, per side; absent when none is known lost.
            if "records_not_captured" in canonical:
                response["records_not_captured"] = canonical["records_not_captured"]
            for note in ("request_settings_not_compared", "request_settings_other_key"):
                if note in canonical:
                    response[note] = canonical[note]
            if limit is not None or offset:
                # Slices what is sent; every count above is of the whole comparison.
                sliced = replace(
                    report,
                    model_call_pairs=page_items(report.model_call_pairs, offset, limit),
                    tool_call_pairs=page_items(report.tool_call_pairs, offset, limit),
                )
                response["report"] = sliced
                for stream, pairs in (
                    ("model_calls", sliced.model_call_pairs),
                    ("tool_calls", sliced.tool_call_pairs),
                ):
                    response["sections"][stream]["pairs"] = pairs
                response["page"] = {
                    "offset": offset,
                    "limit": limit,
                    "totals": {
                        "model_calls": len(report.model_call_pairs),
                        "tool_calls": len(report.tool_call_pairs),
                    },
                }
        # Sent in chunks: a long comparison is tens of megabytes (#270).
        return await streamed_json_response(response)

    @app.get("/api/diff", dependencies=[Depends(verify_token)], response_model=dict[str, Any])
    async def diff_runs(
        request: Request,
        run_a: str = Query(...),
        run_b: str = Query(...),
        limit: int | None = Query(None, ge=1, le=MAX_PAGE_ITEMS),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any] | StreamingResponse:
        bound = concurrency_bound(diff_concurrency, shared=diff_shared, headers=request.headers)
        slot = diff_slots.take(bound)
        if slot is None:
            assert bound is not None  # without a limit a place is always given
            logger.warning("refused a comparison: %d are already in progress", bound)
            raise HTTPException(
                status_code=503,
                detail=busy_detail(
                    bound, run_a, run_b,
                    _shown_replays((run_a, run_b), capsule_dir, full=full_paths(request)),
                ),
                headers={"Retry-After": str(DIFF_RETRY_AFTER_S)},
            )
        # Released when the report is built; sending it takes no place among these.
        return await slot.hold(_compare_runs(request, run_a, run_b, limit, offset))

    # ---------- audit log ----------

    @app.get("/api/audit", dependencies=[Depends(verify_token)])
    async def list_audit(
        request: Request,
        limit: int = Query(default=200, ge=1, le=2000),
        cursor: int | None = Query(
            default=None,
            ge=0,
            description="Byte-offset cursor from a previous response's next_cursor",
        ),
        action: str | None = Query(
            default=None, description="Exact-match filter on the audit action field"
        ),
    ) -> dict[str, Any]:
        full = full_paths(request)

        def read() -> dict[str, Any]:
            entries, next_cursor = audit.read_recent_tail(
                limit,
                before_offset=cursor,
                action=action,
                budget=audit.TailBudget(audit.MAX_AUDIT_SCAN_BYTES),
            )
            entries = shown_record(entries, full=full)
            return {"count": len(entries), "entries": entries, "next_cursor": next_cursor}

        # Up to 8 MiB is read and parsed, so off the event loop and one at a time.
        return await off_loop.one_at_a_time(read)

    # ---------- legal holds (ADR-0031) ----------
    # Migrated to serve/routers/holds.py in the first ADR-0183 strangler wave.
    # The router carries the same paths/auth/behavior; serve injects its
    # shared-token dependency, server/ can mount it behind OIDC/RBAC.

    app.include_router(build_holds_router(verify_token, locations=hold_locations))

    # ---------- analytics summary (dashboard analytics slice) ----------
    # New route group per the ADR-0183 freeze: lands as a router, not inline.
    app.include_router(
        build_analytics_router(
            verify_token, db_path=db_path, capsule_dir=capsule_dir, seal_listing=_seal_listing
        )
    )

    # ---------- recent operational alerts (ADR-0192 D6 read surface) ----------
    app.include_router(
        build_alerts_router(verify_token, db_path=db_path, capsule_dir=capsule_dir)
    )

    # ---------- admin API-keys read view (ADR-0193 slice 2) ----------
    # Read-only, secret-free projection for the dashboard admin console.
    # Mutations (create/revoke/rotate) live behind server /v0/api-keys.
    app.include_router(build_admin_keys_router(verify_token, db_path=db_path))

    # ---------- dashboard query panel (P4, CLI-parity program Phase C) ----------
    # Wraps the ADR-0129 query DSL's own execution path; no new grammar.
    app.add_exception_handler(QueryIndexingError, query_indexing_response)
    query_reads = QueryReads(
        lambda headers: read_bounds(diff_configured, shared=diff_shared, headers=headers)
    )
    app.include_router(
        build_query_panel_router(verify_token, capsule_dir=capsule_dir, reads=query_reads)
    )
    # ADR-0232 D1/D3 + ADR-0233: the Runs view's filter bar (read-only).
    app.include_router(
        build_filter_bar_router(
            verify_token, capsule_dir=capsule_dir, seal_listing=_seal_listing, reads=query_reads
        )
    )
    # ADR-0235/0236: the Dashboards view — portable widget files, read-only.
    app.include_router(
        build_dashboards_router(
            verify_token, capsule_dir=capsule_dir, reads=query_reads, audit_append=audit.append
        )
    )

    # ---------- forensics timeline (P5, CLI-parity program Phase C) ----------
    # Wraps forensics/timeline.py::merge_timeline over the run's own sealed
    # capsule; resolve_capsule injected so this module has no serve.app import.
    app.include_router(
        build_forensics_router(
            verify_token,
            capsule_dir=capsule_dir,
            resolve_capsule=_resolve_capsule,
            hold_run=_hold_to_run_limits,
        )
    )

    # ---------- cost-analytics trio (P6, CLI-parity program Phase C) ----------
    # Three pure POST compute endpoints wrapping the nova cost attribute /
    # fairness / usage-breakdown cores; descriptive analytics, no capsule IO.
    app.include_router(build_cost_trio_router(verify_token))

    # ---------- backup-set status listing (P7, CLI-parity program Phase C) ----
    # Read-only listing of NOVA_BACKUP_DIR archives (manifest-claimed, not
    # verified); returns {detected: false} when unconfigured, like collector.
    app.include_router(build_backup_status_router(verify_token))

    # ---------- maintenance safe mutations (P8, Phase D) ----------
    # Idempotent, confirm-gated recompute (runs reindex); APIRouter module per
    # the ADR-0183 route freeze rather than an inline serve/app route.
    app.include_router(
        build_maintenance_router(verify_token, capsule_dir=capsule_dir, db_path=db_path)
    )

    # ---------- report catalog + HTML/PDF export (ADR-0200/0201) ----------
    # Registry-driven artifact export with inline-SVG charts; PDF degrades to
    # 501 + install hint when the optional WeasyPrint extra is absent.
    app.include_router(
        build_report_export_router(
            verify_token,
            capsule_dir=capsule_dir,
            db_path=db_path,
            # ADR-0234 D2 for the run-aggregate artifacts; the closure resolves
            # _runs_index_refusal (defined with the report routes) at call time.
            aggregate_guard=lambda rid: (
                _runs_index_refusal() if rid in _RUN_AGGREGATE_REPORTS else None
            ),
        )
    )

    # ---------- trust surfaces (ADR-0173 / ADR-0174 read views) ----------
    # Radar + redaction X-Ray per capsule. A router, not inline routes, per
    # the ADR-0183 freeze — the inline-count guard enforces it.
    app.include_router(
        build_trust_surfaces_router(
            verify_token,
            capsule_dir=capsule_dir,
            resolve_capsule=_resolve_capsule,
            hold_proof=_hold_proof_to_limits,
        )
    )

    # ---------- replay workspace read surface (issue #269) ----------
    # What a strict mocked replay would do (classified now + the capsule's own
    # replayability.json) and which modes the dashboard may start. Read-only.
    app.include_router(
        build_replay_workspace_router(
            verify_token,
            capsule_dir=capsule_dir,
            resolve_capsule=_resolve_capsule,
            resolve_run_or_replay=_resolve_run_or_replay,
        )
    )

    # ---------- evidence-cart export (ADR-0239 D3/D6, experimental) ----------
    # admin-scoped (serve.authz), audited twice (hash-chained + Layer B), and
    # bounded; wires evidence/cart.py's resolve() to CapsuleSetBundleBuilder.
    app.include_router(
        build_evidence_cart_router(
            verify_token,
            capsule_dir=capsule_dir,
            hold_locations=hold_locations,
            resolve_capsule=_resolve_capsule,
            server_token_fp=server_token_fp,
            audit_append=audit.append,
        )
    )

    # ---------- Runs saved views = ADR-0130 `nova view` (ADR-0232 D4, experimental) ----------
    app.include_router(build_saved_views_router(verify_token, audit_append=audit.append))

    # ---------- the console's read operations (`--console-read`, experimental) ----------
    if console_read_enabled:
        from novafabric.serve.console_read import ReadStores  # noqa: PLC0415
        from novafabric.serve.routers.console_read import (  # noqa: PLC0415
            build_console_read_router,
        )

        read_stores = ReadStores.of_this_server(
            db_path,
            capsules=capsule_dir,
            kg=_server_kg_path(capsule_dir),
            # The gateway of the knowledge-graph routes, made further down.
            kg_worker=lambda: app.state.kg_worker,
            holds=hold_locations,
        )
        app.include_router(build_console_read_router(verify_token, stores=read_stores))
        from novafabric.serve.routers.console_upload import (  # noqa: PLC0415
            build_console_upload_router,
        )

        app.include_router(
            build_console_upload_router(
                verify_token, record_call=record_call, stores=read_stores
            )
        )

    # ---------- version identity + served capabilities (issues #263/#283) ----------
    # The dashboard compares this with the API contract it was built for and
    # explains a mismatch instead of failing on it. Capabilities are read off
    # the mounted routes per request, so flag-dependent routes report truthfully.
    app.include_router(
        build_version_contract_router(
            verify_token,
            package_version=_get_version,
            build_sha=detect_git_sha,
            build_sha_source=detect_build_sha_source,
        )
    )

    # ---------- Layer B mutations (per ADR-0027 §1) ----------
    # Safe mutations only: registry writes, eval runs, evidence exports.
    # These never spawn user-supplied code. Layer C (control plane / capture)
    # remains gated by additional review.

    @app.post("/api/assets")
    @record_refusal("register_asset", about_refusal.spec_register, confirmed=True)
    async def register_asset_endpoint(
        body: RegisterAssetRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        require_utf8(spec_yaml=body.spec_yaml)
        import tempfile

        from novafabric.registry.service import (
            DuplicateAssetError,
            RegistrationStatusError,
            prepare_registration,
            write_registration,
        )
        from novafabric.spec.validator import (
            SpecValidationError,
            check_dependency_count,
            validate_spec,
        )

        warnings: list[str] = []
        # Write the YAML to a tmp file so the existing validator (which expects a Path) can read it.
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tmp:
            tmp.write(body.spec_yaml)
            tmp_path = Path(tmp.name)

        try:
            async with off_loop.SPECS:
                try:
                    spec = await off_loop.in_thread(validate_spec, tmp_path)
                    check_dependency_count(spec)
                except SpecValidationError as e:
                    audit.append(
                        action="register_asset",
                        args={"spec_yaml_len": len(body.spec_yaml)},
                        cli_equivalent="nova register <spec.yaml>",
                        actor_token_fp=actor_fp,
                        result="error",
                        # The text can quote the spec, of which only the length is logged.
                        error=f"spec validation failed: {type(e).__name__}",
                    )
                    said = spec_refusal(e, tmp_path)
                    raise HTTPException(status_code=422, detail=f"spec validation failed: {said}")

                try:
                    prepared = await off_loop.in_thread(prepare_registration, spec)
                    # On the loop, like the server's other writes: see off_loop.
                    async with off_loop.CAPSULE_JOBS:
                        result = write_registration(
                            prepared, db_path, actor=f"serve:{actor_fp}", warn=warnings.append
                        )
                except (DuplicateAssetError, RegistrationStatusError) as e:
                    # A declared non-development status is refused, never downgraded
                    # (ADR-0312): registration runs no promotion gate.
                    audit.append(
                        action="register_asset",
                        args={
                            "name": getattr(spec, "name", "?"),
                            "version": getattr(spec, "version", "?"),
                        },
                        cli_equivalent=nova_command(
                            "nova register", gap(f"{getattr(spec, 'name', 'spec')}.yaml")
                        ),
                        actor_token_fp=actor_fp,
                        result="error",
                        error=str(e),
                    )
                    code = 422 if isinstance(e, RegistrationStatusError) else 409
                    raise HTTPException(status_code=code, detail=str(e))
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass

        audit.append(
            action="register_asset",
            args={"name": result.get("name"), "version": result.get("version")},
            cli_equivalent=nova_command("nova register", gap(f"{result.get('name')}.yaml")),
            actor_token_fp=actor_fp,
            extra={"asset_id": result.get("id")},
        )
        registered: dict[str, Any] = {"ok": True, "asset": _strip_spec(result)}
        return {**registered, "warnings": warnings} if warnings else registered

    @app.post("/api/assets/register-from-yaml")
    @record_refusal(
        "register_asset",
        about_refusal.spec_register,
        about=lambda call, actor: {"extra": {"route": "register-from-yaml"}},
    )
    async def register_asset_from_yaml_endpoint(
        body: dict[str, Any],
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Register an asset from a YAML spec string (used by suggest-register panel).

        Same rules as ``POST /api/assets``: the asset enters as ``development``; a spec
        declaring any other status is refused (``ok: false``).
        """
        require_types(body, strings=("spec_yaml",))
        spec_yaml = body.get("spec_yaml") or ""
        if not spec_yaml.strip():
            raise HTTPException(status_code=422, detail="spec_yaml required")
        import tempfile as _tempfile

        from novafabric.registry.service import (
            DuplicateAssetError,
            RegistrationStatusError,
            VersionReuseError,
            prepare_registration,
            write_registration,
        )
        from novafabric.spec.validator import (
            SpecValidationError,
            check_dependency_count,
            validate_spec,
        )

        # Every outcome is in the dashboard audit, as for POST /api/assets — a
        # registration from the suggest-register panel left none (review serve-08).
        def _audited(
            result: dict[str, Any], args: dict[str, Any], *, logged: str | None = None
        ) -> dict[str, Any]:
            audit.append(
                action="register_asset",
                args=args,
                cli_equivalent=nova_command(
                    "nova register", gap(f"{args.get('name', 'spec')}.yaml")
                ),
                actor_token_fp=actor_fp,
                result="ok" if result["ok"] else "error",
                error=None if result["ok"] else logged or str(result.get("error")),
                extra={"route": "register-from-yaml"},
            )
            return result

        args: dict[str, Any] = {"spec_yaml_len": len(spec_yaml)}
        warnings: list[str] = []
        try:
            with _tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
                f.write(spec_yaml)
                tmp = Path(f.name)
            try:
                async with off_loop.SPECS:
                    spec = await off_loop.in_thread(validate_spec, tmp)
                    check_dependency_count(spec)
                    args = {"name": spec.name, "version": spec.version}
                    prepared = await off_loop.in_thread(prepare_registration, spec)
                    # On the loop, like the server's other writes: see off_loop.
                    async with off_loop.CAPSULE_JOBS:
                        write_registration(
                            prepared, db_path, actor=f"serve:{actor_fp}", warn=warnings.append
                        )
                registered: dict[str, Any] = {"ok": True, "name": spec.name}
                if warnings:
                    registered["warnings"] = warnings
                return _audited(registered, args)
            finally:
                tmp.unlink(missing_ok=True)
        except SpecValidationError as exc:
            # The text can quote the spec, of which only the length is logged.
            return _audited(
                {"ok": False, "error": spec_refusal(exc, tmp)},
                args,
                logged=f"spec validation failed: {type(exc).__name__}",
            )
        except VersionReuseError as exc:
            # Refused, not registered: say why (it subclasses DuplicateAssetError).
            return _audited({"ok": False, "error": str(exc)}, args)
        except DuplicateAssetError:
            return _audited({"ok": False, "error": "already registered"}, args)
        except RegistrationStatusError as exc:
            # NovaFabric's own refusal of a `status:` other than development.
            return _audited({"ok": False, "error": str(exc)}, args)
        except Exception as exc:
            return _audited(
                {"ok": False, "error": client_error_text(exc, where="asset registration")},
                args,
            )

    @app.post("/api/assets/{asset_id}/eval", responses=documented_refusals(422))
    @record_refusal(
        "eval_asset",
        about_refusal.evaluate_by_id,
        confirmed=True,
    )
    @off_loop.writes_registry
    async def eval_asset_by_id_endpoint(
        asset_id: str,
        body: EvalRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Eval by UUID — resolves name+version from the registry then delegates."""
        if not body.confirmed:
            raise HTTPException(
                status_code=400, detail="confirmation required (set confirmed=true)"
            )
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            row = conn.execute(
                "SELECT name, version FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
        handler = inspect.unwrap(eval_asset_endpoint)  # its record is this call's
        answer: dict[str, Any] = await handler(row["name"], row["version"], body, actor_fp)
        return answer

    @app.post("/api/assets/{name:asset}/{version}/eval", responses=documented_refusals(422))
    @record_refusal(
        "eval_asset",
        about_refusal.evaluate,
        confirmed=True,
    )
    @off_loop.writes_registry
    async def eval_asset_endpoint(
        name: str,
        version: str,
        body: EvalRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        from novafabric.eval.runner import run_evals
        from novafabric.registry.service import AssetNotFoundError

        try:
            result = run_evals(
                name,
                version,
                db_path=db_path,
                suite_error_text=lambda suite, exc: client_error_text(
                    exc, where=f"eval suite {suite!r}"
                ),
            )
        except AssetNotFoundError as e:
            audit.append(
                action="eval_asset",
                args={"name": name, "version": version},
                cli_equivalent=nova_command("nova eval agent", f"{name}@{version}"),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:  # noqa: BLE001 — surface eval errors to the user
            audit.append(
                action="eval_asset",
                args={"name": name, "version": version},
                cli_equivalent=nova_command("nova eval agent", f"{name}@{version}"),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
            )
            if isinstance(e, StoredRecordError):
                raise
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="eval")
            ) from e

        audit.append(
            action="eval_asset",
            args={"name": name, "version": version},
            cli_equivalent=nova_command("nova eval agent", f"{name}@{version}"),
            actor_token_fp=actor_fp,
            extra={"passed": result.get("passed")},
        )
        return {"ok": True, "result": result}

    @app.post("/api/eval/compare", dependencies=[Depends(verify_token)])
    async def eval_compare_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Compare two EvalResult JSON objects for regression — mirrors `nova eval compare`."""
        require_types(body, strings=("baseline_json", "candidate_json"))
        baseline_json: str = body.get("baseline_json") or ""
        candidate_json: str = body.get("candidate_json") or ""
        alpha: float = _number_field(body, "alpha", 0.05, float)
        min_samples: int = _number_field(body, "min_samples", 5, int)
        if not baseline_json.strip():
            raise HTTPException(status_code=422, detail="baseline_json is required")
        if not candidate_json.strip():
            raise HTTPException(status_code=422, detail="candidate_json is required")
        try:
            from novafabric.evals._stats import RegressionDetector  # noqa: PLC0415
            from novafabric.evals.result import EvalResult  # noqa: PLC0415
            baseline = EvalResult.model_validate_json(baseline_json)
            candidate = EvalResult.model_validate_json(candidate_json)
            detector = RegressionDetector(alpha=alpha, min_samples=min_samples)
            report = detector.compare(baseline=baseline, candidate=candidate)
            return {
                "ok": True,
                "suite_id": report.suite_id,
                "regression_detected": report.regression_detected,
                "comparable": report.comparable,
                "missing_metrics": report.missing_metrics,
                "candidate_suite_id": report.candidate_suite_id,
                "summary": report.summary,
                "metrics": [m.model_dump() for m in report.metrics],
            }
        except Exception as exc:  # noqa: BLE001
            from pydantic import ValidationError as _InvalidResult  # noqa: PLC0415

            summary = client_error_text(
                exc,
                where="eval comparison",
                message=(
                    "baseline_json or candidate_json is not a valid EvalResult"
                    if isinstance(exc, _InvalidResult)
                    else None
                ),
            )
            return {"ok": False, "regression_detected": False, "summary": summary, "metrics": []}

    @app.post("/api/evidence/{run_id}")
    @record_refusal(
        "export_evidence",
        about_refusal.on("nova export-evidence <capsule_dir>", "run_id"),
        confirmed=True,
    )
    async def export_evidence_endpoint(
        request: Request,
        run_id: str,
        body: ExportEvidenceRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        # Request-supplied paths are confined before anything else touches the
        # filesystem: the key is read from a read root, the bundle is written to
        # a write root (serve.paths). Server-chosen defaults are not confined.
        key_pem_default = _nf_paths.local_key_path()
        if body.key_path:
            # Choosing the signing key is key handling: admin, not the route's operate.
            from novafabric.serve.authz import Scope, require_held_scope  # noqa: PLC0415

            require_held_scope(request, Scope.admin, capability="sign with a chosen key_path")
        key_path = _confine_key(body.key_path) if body.key_path else key_pem_default
        out_default = _nf_paths.evidence_dir() / f"{run_id}.zip"
        output_path = (
            await off_loop.one_at_a_time(_confine_bundle, body.output_path, run_id)
            if body.output_path
            else out_default
        )

        if not body.output_path:  # a path the request names keeps the output rule
            from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

            check_export_directory(out_default.parent)
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_proof_to_limits(cdir, request)
        await _hold_to_run_limits(cdir, request)
        try:
            from novafabric.compliance.export._seal_guard import (
                CapsuleSealInvalidError,
                CapsuleSealRequiredError,
            )
            from novafabric.evidence.bundle import (
                CapsuleValidationError,
                EvidenceBundleBuilder,
                UnsafeSkipsError,
            )
            from novafabric.evidence.signing import LocalSigner
            from novafabric.evidence.workspace import export_workspace
            from novafabric.policy import PolicyDeniedError
            from novafabric.policy._denial import public_denial
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/evidence/{run_id}"),
            )

        key_was_autogenerated = False
        if not key_path.exists():
            if body.key_path:
                # User specified a custom path — don't second-guess it.
                audit.append(
                    action="export_evidence",
                    args={"run_id": run_id, "key_path": str(key_path)},
                    cli_equivalent=nova_command(
                        "nova export-evidence", cdir, options=[("--output", output_path)]
                    ),
                    actor_token_fp=actor_fp,
                    result="error",
                    error=f"signing key not found at {key_path}",
                )
                raise HTTPException(
                    status_code=400,
                    detail="Signing key not found. Generate it or correct `key_path`.",
                )
            # Default path is missing — auto-generate a fresh demo keypair.
            try:
                from novafabric.evidence.signing import ensure_signing_key

                # Created at the default name (signing_key.pem, the key `nova init`
                # writes) mode 0600 from its first byte, atomically, never through a
                # link; its public half goes beside it as signing_key.pub.pem.
                ensure_signing_key(key_path)
                key_was_autogenerated = True
            except Exception as e:  # noqa: BLE001
                audit.append(
                    action="export_evidence",
                    args={"run_id": run_id, "key_path": str(key_path)},
                    cli_equivalent=nova_command(
                        "nova export-evidence", cdir, options=[("--output", output_path)]
                    ),
                    actor_token_fp=actor_fp,
                    result="error",
                    error=f"signing key auto-generate failed: {e}",
                )
                raise HTTPException(
                    status_code=500,
                    detail=client_error_text(e, where="auto-generating the signing key"),
                )

        output_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            signer = LocalSigner(key_path)
            with export_workspace(_nf_paths.evidence_dir()) as work:
                builder = EvidenceBundleBuilder(
                    capsule_dir=cdir,
                    signer=signer,
                    output_path=output_path,
                    allow_unsafe_skips=body.allow_unsafe_skips,
                    require_seal=body.require_seal,
                    workspace=work,
                )
                out = await off_loop.one_at_a_time(builder.build)
        except PolicyDeniedError as e:
            # The reason is free text (paths, `opa` output): logged, never returned.
            detail = client_error_text(
                e,
                where="evidence export",
                run_id=run_id,
                message=f"policy denied export {public_denial(e.reason)}; not exported",
            )
            audit.append(
                action="export_evidence",
                args={"run_id": run_id},
                cli_equivalent=nova_command(
                    "nova export-evidence", cdir, options=[("--output", output_path)]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            raise HTTPException(status_code=403, detail=detail) from e
        except CapsuleSealInvalidError as e:
            detail = client_error_text(
                e,
                where="evidence export",
                run_id=e.capsule_dir.name,
                message=(
                    "no .seal and a seal was required; not exported"
                    if isinstance(e, CapsuleSealRequiredError)
                    else f"seal verification failed (reason: {e.reason}); not exported"
                ),
            )
            audit.append(
                action="export_evidence",
                args={"run_id": run_id},
                cli_equivalent=nova_command(
                    "nova export-evidence", cdir, options=[("--output", output_path)]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=detail,
            )
            raise HTTPException(status_code=409, detail=detail) from e
        except UnsafeSkipsError as e:
            audit.append(
                action="export_evidence",
                args={"run_id": run_id},
                cli_equivalent=nova_command(
                    "nova export-evidence", cdir, options=[("--output", output_path)]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            detail = client_error_text(
                e,
                where="evidence export",
                run_id=run_id,
                message="the capsule records unsafe_skips; set allow_unsafe_skips to export it",
            )
            raise HTTPException(status_code=409, detail=detail) from e
        except CapsuleValidationError as e:
            audit.append(
                action="export_evidence",
                args={"run_id": run_id},
                cli_equivalent=nova_command(
                    "nova export-evidence", cdir, options=[("--output", output_path)]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            detail = client_error_text(
                e,
                where="evidence export",
                run_id=run_id,
                message=(
                    "the capsule holds a symbolic link, which an export never follows"
                    if isinstance(e, CapsuleLinkError)
                    else "the capsule is incomplete or malformed; not exported"
                ),
            )
            raise HTTPException(status_code=422, detail=detail) from e

        size = out.stat().st_size if out.exists() else 0
        extra: dict[str, Any] = {"size_bytes": size}
        if key_was_autogenerated:
            extra["key_autogenerated_at"] = str(key_path)
        audit.append(
            action="export_evidence",
            args={"run_id": run_id, "output_path": str(out)},
            cli_equivalent=nova_command(
                "nova export-evidence", cdir,
                options=[("--output", output_path), ("--key", key_path)],
            ),
            actor_token_fp=actor_fp,
            extra=extra,
        )
        return {
            "ok": True,
            "bundle_path": shown_path(out, full=full_paths(request)),
            "size_bytes": size,
            "key_autogenerated": key_was_autogenerated,
            # What `nova export-evidence` prints: a check the export skipped, files
            # the seal does not cover.
            "seal_notes": builder.seal_notes
            if full_paths(request)
            else HiddenNames().seal_notes(builder.run_predicates),
        }

    # ---------- Layer B: Promote ----------

    @app.post("/api/assets/{asset_id}/promote", responses=documented_refusals(422))
    @record_refusal("promote_asset", about_refusal.promote, confirmed=True)
    @off_loop.writes_registry
    async def promote_asset_by_id_endpoint(
        asset_id: str,
        body: PromoteRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Promote by UUID — resolves name+version from the registry then delegates (same ADR-0312 gate)."""  # noqa: E501
        if not body.confirmed:
            raise HTTPException(
                status_code=400, detail="confirmation required (set confirmed=true)"
            )
        from novafabric.registry.store import get_connection, init_schema

        conn = get_connection(db_path)
        init_schema(conn)
        try:
            row = conn.execute(
                "SELECT name, version FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
        handler = inspect.unwrap(promote_asset_endpoint)  # its record is this call's
        answer: dict[str, Any] = await handler(row["name"], row["version"], body, actor_fp)
        return answer

    @app.post("/api/assets/{name:asset}/{version}/promote", responses=documented_refusals(422))
    @record_refusal("promote_asset", about_refusal.promote, confirmed=True)
    @off_loop.writes_registry
    async def promote_asset_endpoint(
        name: str,
        version: str,
        body: PromoteRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Single-actor promotion, gated exactly like `nova promote direct` (ADR-0312).

        `production` needs an explicit `promote_direct` policy allow (403 otherwise);
        `force` does not bypass it.
        """
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        from novafabric.registry.service import (
            AssetNotFoundError,
            DirectPromotionDeniedError,
            InvalidLifecycleTransitionError,
            PromotionBlockedError,
            promote_asset_direct,
        )
        from novafabric.spec.models import AssetStatus

        require_utf8(**body.model_dump())
        try:
            target = AssetStatus(body.to_status)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"invalid to_status: {body.to_status}")

        cli_equivalent = nova_command(
            "nova promote direct", f"{name}@{version}",
            options=[("--to", body.to_status), "--force" if body.force else None],
        )
        # ADR-0312 D1: this is a single-actor promotion, so it goes through the
        # same gate as `nova promote direct`. A protected stage (production)
        # needs an explicit `promote_direct` policy allow; force does not bypass
        # it. The policy subject is the authenticated credential, never the
        # caller-chosen `actor` label (which is only recorded as promoted_by).
        try:
            # In a thread: the gates read and parse capsule manifests.
            result = await off_loop.in_thread(
                promote_asset_direct,
                name=name,
                version=version,
                to_status=target,
                actor=body.actor,
                force=body.force,
                db_path=db_path,
                policy_subject=f"serve:{actor_fp}",
            )
        except (
            AssetNotFoundError,
            InvalidLifecycleTransitionError,
            PromotionBlockedError,
            StoredRecordError,
        ) as e:
            audit.append(
                action="promote_asset",
                args={"name": name, "version": version, "to_status": body.to_status},
                cli_equivalent=cli_equivalent,
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            if isinstance(e, StoredRecordError):
                raise
            if isinstance(e, AssetNotFoundError):
                code = 404
            elif isinstance(e, InvalidLifecycleTransitionError):
                code = 409
            elif isinstance(e, DirectPromotionDeniedError):
                code = 403  # policy refusal, not an unmet precondition
            else:
                code = 412
            refusal = getattr(e, "public_message", str(e))
            raise HTTPException(status_code=code, detail=refusal) from e

        audit.append(
            action="promote_asset",
            args={
                "name": name,
                "version": version,
                "to_status": body.to_status,
                "force": body.force,
            },
            cli_equivalent=cli_equivalent,
            actor_token_fp=actor_fp,
            extra={"asset_id": result.get("id")},
        )
        return {"ok": True, "asset": _strip_spec(result)}

    # ---------- Layer B: Rollback ----------

    @app.post(
        "/api/assets/{name:asset}/rollback",
        response_model=dict[str, Any],
        responses=documented_refusals(422),
    )
    @record_refusal("rollback_asset", about_refusal.rollback, confirmed=True)
    @off_loop.writes_registry
    async def rollback_asset_endpoint(
        name: str,
        body: RollbackRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> Any:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        require_utf8(**body.model_dump())
        from novafabric.registry.service import (
            AssetNotFoundError,
            DirectPromotionDeniedError,
            InvalidLifecycleTransitionError,
            PromotionBlockedError,
            RollbackError,
            rollback_asset,
        )

        args = {"name": name, "reason": body.reason}
        if body.to_version is not None:
            args["to_version"] = body.to_version
        asset_type = None if body.asset_type is None else body.asset_type.value
        if asset_type is not None:
            args["asset_type"] = asset_type
        cli_equivalent = nova_command(
            "nova rollback", name,
            options=[
                None if asset_type is None else ("--type", asset_type),
                None if body.to_version is None else ("--to", body.to_version),
            ],
        )
        try:
            # ADR-0312 D1: only a version with production history is restored
            # without a policy decision; anything else is gated like a direct
            # promote, with the authenticated credential as the policy subject.
            result = await off_loop.in_thread(
                rollback_asset,
                name=name,
                target_version=body.to_version,
                actor=body.actor,
                db_path=db_path,
                policy_subject=f"serve:{actor_fp}",
                asset_type=asset_type,
            )
        except (InvalidLifecycleTransitionError, PromotionBlockedError, StoredRecordError) as e:
            audit.append(
                action="rollback_asset",
                args=args,
                cli_equivalent=cli_equivalent,
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            if isinstance(e, StoredRecordError):
                raise
            if isinstance(e, DirectPromotionDeniedError):
                code = 403
            elif isinstance(e, InvalidLifecycleTransitionError):
                code = 409
            else:
                code = 412
            refusal = getattr(e, "public_message", str(e))
            raise HTTPException(status_code=code, detail=refusal) from e
        except AssetNotFoundError as e:
            audit.append(
                action="rollback_asset",
                args=args,
                cli_equivalent=cli_equivalent,
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            raise HTTPException(status_code=404, detail=str(e))
        except RollbackError as e:
            audit.append(
                action="rollback_asset",
                args=args,
                cli_equivalent=cli_equivalent,
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            return JSONResponse(
                status_code=409, content={"detail": str(e), "versions": e.versions}
            )

        audit.append(
            action="rollback_asset",
            args=args,
            cli_equivalent=cli_equivalent,
            actor_token_fp=actor_fp,
            extra={"result": result},
        )
        return {"ok": True, "result": result}

    # ---------- Layer B: Approvals ----------

    @app.post("/api/assets/{asset_id}/approve")
    @record_refusal("approve_asset", about_refusal.approve, confirmed=True)
    @off_loop.writes_registry
    async def approve_asset_endpoint(
        asset_id: str,
        body: ApproveRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        require_utf8(**body.model_dump())
        from novafabric.registry.service import (
            ApprovalNoteTooLongError,
            AssetNotFoundError,
            InvalidLifecycleTransitionError,
            approve_asset,
        )
        from novafabric.registry.store import get_connection, init_schema

        def refused(status_code: int, reason: str, target: str) -> HTTPException:
            audit.append(
                action="approve_asset",
                args={"asset_id": asset_id, "role": body.role, "actor": body.actor},
                cli_equivalent=nova_command(
                    "nova approve", target, options=[("--approver", body.actor)]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=reason,
            )
            return HTTPException(status_code=status_code, detail=reason)

        # Resolve UUID to name+version
        conn = get_connection(db_path)
        init_schema(conn)
        try:
            row = conn.execute(
                "SELECT name, version FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
        finally:
            conn.close()

        if not row:
            raise refused(404, f"Asset '{asset_id}' not found.", asset_id)

        name, version = row["name"], row["version"]
        warnings: list[str] = []

        try:
            result = approve_asset(
                name=name,
                version=version,
                approver=body.actor,
                note=body.note,
                db_path=db_path,
                # body.actor is a label anyone with the token can choose; the
                # evidence entry names the credential (review serve-07).
                authenticated_as=f"serve:{actor_fp}",
                warn=warnings.append,
            )
        except AssetNotFoundError as e:
            raise refused(404, str(e), f"{name}@{version}") from e
        except InvalidLifecycleTransitionError as e:
            raise refused(409, str(e), f"{name}@{version}") from e
        except ApprovalNoteTooLongError as e:
            raise refused(400, str(e), f"{name}@{version}") from e

        audit.append(
            action="approve_asset",
            args={"asset_id": asset_id, "role": body.role, "actor": body.actor},
            cli_equivalent=nova_command(
                "nova approve", f"{name}@{version}", options=[("--approver", body.actor)]
            ),
            actor_token_fp=actor_fp,
        )
        approved = {"ok": True, "asset_id": asset_id, "role": body.role, "result": result}
        return {**approved, "warnings": warnings} if warnings else approved

    # ---------- Layer B: Forensic replay ----------

    @app.post("/api/runs/{run_id}/replay/forensic")
    @record_refusal(
        "forensic_replay",
        about_refusal.replay("forensic"),
        confirmed=True,
    )
    async def forensic_replay_endpoint(
        request: Request,
        run_id: str,
        body: ForensicReplayRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cdir, request)
        try:
            from novafabric.replay._engine import ReplayEngine
            from novafabric.replay._flags import ReplayFlags
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/runs/{run_id}/replay/forensic"),
            )

        flags = ReplayFlags(mode="forensic")
        engine = ReplayEngine(
            capsule_dir=cdir, flags=flags, base_dir=cdir.parent, evaluate_regex_schemas=False
        )
        try:
            result = await _run_replay(engine)
        except Exception as e:  # noqa: BLE001
            audit.append(
                action="forensic_replay",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "forensic")]),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
            )
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="forensic replay")
            )

        if hasattr(result, "model_dump"):
            report = result.model_dump(mode="json")
        else:
            report = dict(result.__dict__)
        audit.append(
            action="forensic_replay",
            args={"run_id": run_id},
            cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "forensic")]),
            actor_token_fp=actor_fp,
            extra={"replay_id": report.get("replay_id"), "status": report.get("status")},
        )
        return {"ok": True, "result": report}

    @app.post("/api/runs/{run_id}/replay/dry-run")
    @record_refusal(
        "dry_run_replay",
        about_refusal.replay("forensic", "--dry-run"),
        confirmed=True,
    )
    async def dry_run_replay_endpoint(
        request: Request,
        run_id: str,
        body: DryRunReplayRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cdir, request)
        try:
            from novafabric.replay._engine import ReplayEngine
            from novafabric.replay._flags import ReplayFlags
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/runs/{run_id}/replay/dry-run"),
            )

        flags = ReplayFlags(mode="forensic", dry_run=True)
        engine = ReplayEngine(
            capsule_dir=cdir, flags=flags, base_dir=cdir.parent, evaluate_regex_schemas=False
        )
        try:
            result = await _run_replay(engine)
        except Exception as e:  # noqa: BLE001
            audit.append(
                action="dry_run_replay",
                args={"run_id": run_id},
                cli_equivalent=nova_command(
                    "nova replay", cdir, options=[("--mode", "forensic"), "--dry-run"]
                ),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
            )
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="dry-run replay")
            )

        if hasattr(result, "model_dump"):
            report = result.model_dump(mode="json")
        else:
            report = dict(result.__dict__)

        # Include the policy report text if written
        from novafabric.capture._ulid import new_ulid as _noop  # noqa: F401 (ensures path)
        report_path = cdir.parent / report.get("replay_id", "") / "dry_run_report.txt"
        most = _byte_limit(
            read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        )
        try:
            report_text = (
                await off_loop.in_thread(
                    read_capsule_text,
                    report_path.parent,
                    report_path.name,
                    operation="nova serve",
                    max_bytes=most,
                )
                if report.get("replay_id") else None
            )
        except CapsuleFileTooLargeError:
            # The replay is done and recorded, so its result is still answered.
            report_text = None
            report["dry_run_report_omitted"] = whole_file_detail(
                "bytes", most or 0, report_path.name
            )
        except UnicodeDecodeError:
            report_text = None
            report["dry_run_report_omitted"] = f"{report_path.name} is not UTF-8 text"
        except (OSError, CapsuleEntryError):
            report_text = None
        if report_text is not None:
            report["dry_run_report"] = report_text

        audit.append(
            action="dry_run_replay",
            args={"run_id": run_id},
            cli_equivalent=nova_command(
                "nova replay", cdir, options=[("--mode", "forensic"), "--dry-run"]
            ),
            actor_token_fp=actor_fp,
            extra={"replay_id": report.get("replay_id"), "status": report.get("status")},
        )
        return {"ok": True, "result": report}

    @app.post("/api/runs/{run_id}/replay/semantic")
    @record_refusal(
        "semantic_replay",
        about_refusal.replay("semantic"),
        confirmed=True,
    )
    async def semantic_replay_endpoint(
        request: Request,
        run_id: str,
        body: SemanticReplayRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cdir, request)
        try:
            from novafabric.replay._engine import ReplayEngine
            from novafabric.replay._flags import ReplayFlags
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/runs/{run_id}/replay/semantic"),
            )

        flags = ReplayFlags(mode="semantic")
        engine = ReplayEngine(
            capsule_dir=cdir, flags=flags, base_dir=cdir.parent, evaluate_regex_schemas=False
        )
        try:
            result = await _run_replay(engine)
        except Exception as e:  # noqa: BLE001
            audit.append(
                action="semantic_replay",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "semantic")]),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
            )
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="semantic replay")
            )

        if hasattr(result, "model_dump"):
            report = result.model_dump(mode="json")
        else:
            report = dict(result.__dict__)
        audit.append(
            action="semantic_replay",
            args={"run_id": run_id},
            cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "semantic")]),
            actor_token_fp=actor_fp,
            extra={
                "replay_id": report.get("replay_id"),
                "similarity_score": report.get("similarity_score"),
            },
        )
        return {"ok": True, "result": report}

    @app.post("/api/runs/{run_id}/replay/exact")
    @record_refusal(
        "exact_replay",
        about_refusal.replay("exact"),
        confirmed=True,
    )
    async def exact_replay_endpoint(
        request: Request,
        run_id: str,
        body: ExactReplayRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cdir, request)
        try:
            from novafabric.replay._engine import ReplayEngine
            from novafabric.replay._flags import ReplayFlags
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/runs/{run_id}/replay/exact"),
            )

        flags = ReplayFlags(mode="exact")
        engine = ReplayEngine(
            capsule_dir=cdir, flags=flags, base_dir=cdir.parent, evaluate_regex_schemas=False
        )
        try:
            result = await _run_replay(engine)
        except Exception as e:  # noqa: BLE001
            audit.append(
                action="exact_replay",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "exact")]),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
            )
            raise HTTPException(status_code=500, detail=client_error_text(e, where="exact replay"))

        if hasattr(result, "model_dump"):
            report = result.model_dump(mode="json")
        else:
            report = dict(result.__dict__)
        audit.append(
            action="exact_replay",
            args={"run_id": run_id},
            cli_equivalent=nova_command("nova replay", cdir, options=[("--mode", "exact")]),
            actor_token_fp=actor_fp,
            extra={
                "replay_id": report.get("replay_id"),
                "exact_eligible": report.get("exact_eligible"),
            },
        )
        return {"ok": True, "result": report}

    # ---------- Layer B: Redact ----------

    @app.get("/api/runs/{run_id}/redaction-proof")
    async def get_redaction_proof_endpoint(
        run_id: str,
        request: Request,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        proof_path = cdir / "redaction-proof.json"
        if not proof_path.exists():
            raise HTTPException(
                status_code=404,
                detail="redaction proof not found — run `nova redact <capsule_dir>` first",
            )
        try:
            data = await _proof_within_limits(cdir, request)
            _require_ranked_findings(data.get("findings"))
            from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
                redaction_proof_not_covered,
            )

            # Set last, so a proof cannot claim it for itself.
            data["proof_not_covered_by_seal"] = await asyncio.to_thread(
                redaction_proof_not_covered, cdir
            )
            data.pop("seal_status", None)
            data.pop("seal_reason", None)
            seal = await asyncio.to_thread(broken_seal, cdir)
            data.update(seal.fields())
            return data
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="reading the redaction proof")
            )

    @app.post("/api/runs/{run_id}/redact")
    @record_refusal(
        "redact",
        about_refusal.on("nova redact <capsule_dir>", "run_id"),
        confirmed=True,
    )
    async def redact_endpoint(
        request: Request,
        run_id: str,
        body: RedactRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        try:
            from novafabric.capsule._manifest_write import is_sealed
            from novafabric.capsule._relist import (
                RelistError,
                carried_forward,
                explained_by_redaction,
                matching_entries,
                moved_by_redaction,
                relist,
                relist_lock,
                shown_names,
                shown_skips,
            )
            from novafabric.capsule._unseal import has_unfinished_unseal
            from novafabric.capture._redaction_limit import (
                ENV_TIME_LIMIT,
                CapsuleChangedError,
                RedactionTimeLimitError,
                StagedRedaction,
                UnreadableFolderError,
                time_limit,
            )
            from novafabric.capture.finalize import settle_redacted_media
            from novafabric.capture.secrets import STREAMS_READ_WHOLE, SecretScannerV0
            from novafabric.cli.redact import (
                SEALED_REFUSAL,
                _proof_as_it_is,
                _read_proof,
                _run_id_for_capsule,
                _write_proof,
            )
            from novafabric.registry.redaction_purge import (  # noqa: PLC0415
                forget_redacted_text,
            )
        except ImportError as e:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(e, where="POST /api/runs/{run_id}/redact"),
            )

        # A rescan replaces redaction-proof.json (and any file it redacts), which
        # the seal binds. No override here: unsealing is a deliberate CLI step.
        if is_sealed(cdir):
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error="refused: capsule is sealed",
            )
            raise HTTPException(status_code=409, detail=SEALED_REFUSAL)

        # Holds and WORM locks keep the bytes as they are, as in the delete routes.
        from novafabric.server.capsule_delete import (  # noqa: PLC0415
            DeleteBlockedError,
            check_rewritable,
            rewrite_guard,
        )

        try:
            await asyncio.to_thread(check_rewritable, cdir, locations=hold_locations)
        except DeleteBlockedError as e:
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error=f"refused: {e.code}",
            )
            text = change_refusal(e, where="POST /api/runs/{run_id}/redact")
            raise HTTPException(
                status_code=409, detail=f"{text} Nothing was changed."
            ) from e

        # Digests of the sealed bytes are still in capsule.yaml; only the CLI
        # finishes that, so nothing is redacted over them here.
        if await off_loop.in_thread(has_unfinished_unseal, cdir):
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error="refused: an earlier unseal did not finish",
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    "an earlier unseal did not finish; run `nova redact` on this "
                    "capsule to finish it"
                ),
            )

        # The scanner reads these whole; of any other file at most 64 MiB at a time.
        await _hold_files_to_limits(cdir, request, STREAMS_READ_WHOLE)
        await _hold_proof_to_limits(cdir, request)

        # The proof is bound to the capsule's own run id, as `nova redact` does:
        # the URL segment is the directory name, which may have been renamed.
        try:
            proof_run_id = await off_loop.one_at_a_time(_run_id_for_capsule, cdir)
        except Exception as e:  # noqa: BLE001 — no usable manifest: keep the old binding
            logger.warning(
                "redact: %s has no usable run_id (%s); binding the proof to the directory name",
                cdir.name,
                type(e).__name__,
            )
            proof_run_id = run_id

        proof_path = cdir / "redaction-proof.json"

        class _PriorProofUnusableError(Exception):
            """The capsule's earlier proof cannot be used; the scan did not start."""

        class _NotWrittenError(Exception):
            """Failed after the scan and before the first write: the run is as it was."""

        class _WritesUnfinishedError(Exception):
            """The writes after the scan stopped: the run may be partly redacted."""

        #: Databases that may still hold the text the redaction took out.
        copies_left: list[str] = []
        #: ``derived_copies_cleared`` for the audit entry of a failure; empty when no
        #: write was started, so nothing was to be cleared.
        purge_record: dict[str, Any] = {}

        def _redact_and_write() -> tuple[dict[str, Any], dict[str, Any]]:
            """The new proof, and what was accepted on the earlier proof's word."""
            # A prior proof is read before the scan: if it cannot be used, nothing is
            # written, so what it recorded (unsafe_skips included) is not dropped.
            prior: dict[str, Any] = {}
            proof_before = _proof_as_it_is(proof_path)  # taken before it is read below
            if os.path.lexists(proof_path):
                try:
                    prior = _read_proof(proof_path)
                except Exception as e:  # noqa: BLE001 — typer.Exit from the CLI helper
                    raise _PriorProofUnusableError(repr(e)) from e
            with StagedRedaction(cdir) as staged, ExitStack() as held:
                scanner = SecretScannerV0(
                    capsule_dir=cdir,
                    run_id=proof_run_id,
                    strategy_overrides=None,
                    staged=staged,
                )
                with time_limit(redact_time_limit):
                    proof = scanner.scan_and_redact()
                # The scan can be long: a hold or a writer may have come since. Holds
                # are kept out from here until the copies are cleared.
                held.enter_context(rewrite_guard(cdir, locations=hold_locations))
                staged.check_unchanged()
                if _proof_as_it_is(proof_path) != proof_before:
                    raise CapsuleChangedError("the redaction proof changed during the scan")
                if is_sealed(cdir):
                    raise CapsuleChangedError("the capsule was sealed while it was scanned")
                # Preserve any prior unsafe_skips
                if prior.get("unsafe_skips"):
                    proof["unsafe_skips"] = prior["unsafe_skips"]
                accepted_answer: dict[str, Any] = {}
                # As in `nova redact`, the databases are cleared after the lock is
                # released and the files are listed again: a registry writer may be
                # waiting for the lock, and the search index has to see the final
                # capsule.yaml.
                writing = False
                try:
                    with relist_lock(cdir):
                        try:
                            # Asked before the writes, as `nova redact` does.
                            listed = matching_entries(
                                cdir, [*staged.refs, proof_path.name, "model-calls.jsonl"]
                            )
                            accepted = explained_by_redaction(cdir, prior)
                            moved = moved_by_redaction(cdir, prior)
                        except Exception as e:
                            raise _NotWrittenError(type(e).__name__) from e
                        writing = True
                        try:
                            staged.commit(operation="nova serve")
                            proof, new_blobs = settle_redacted_media(
                                cdir,
                                SecretScannerV0(capsule_dir=cdir, run_id=proof_run_id),
                                proof,
                            )
                            proof = carried_forward(
                                proof, prior, accepted | dict.fromkeys(moved, "")
                            )
                            _write_proof(proof_path, proof)
                        except Exception as e:
                            raise _WritesUnfinishedError(type(e).__name__) from e
                        try:
                            relist(cdir, listed | accepted, created=new_blobs + moved)
                        except RelistError as e:
                            # Redacted all the same; a `nova redact` run lists what the
                            # proof accounts for and names any other file.
                            logger.warning(
                                "redact: evidence_digests of %s not updated (%s)", cdir.name, e
                            )
                        else:
                            if accepted or moved:
                                accepted_answer = {
                                    "accepted_through_proof": shown_names([*accepted, *moved]),
                                    "unsafe_skips": shown_skips(prior),
                                }
                                logger.warning(
                                    "redact: %s: %s accepted on the word of the earlier "
                                    "redaction proof, which is not signed (%d unsafe_skips)",
                                    cdir.name,
                                    ", ".join(accepted_answer["accepted_through_proof"]),
                                    len(accepted_answer["unsafe_skips"]),
                                )
                finally:
                    # Also when the writes stop part way: what was rewritten is taken out
                    # of the search index and cache entries too.
                    if writing:
                        purge_record["derived_copies_cleared"] = False
                        copies_left.extend(
                            forget_redacted_text(cdir, proof_run_id, registry_path=db_path)
                        )
                        purge_record["derived_copies_cleared"] = not copies_left
            return proof, accepted_answer

        # The scan reads and rewrites every file of the run: one at a time per capsule,
        # held from the read of the prior proof to the write of the new one, and off the
        # event loop so a large run does not hold every other request.
        capsule_key = str(cdir.resolve())
        with _redactions_lock:
            if capsule_key in _redactions_running:
                busy = True
            else:
                busy = False
                _redactions_running.add(capsule_key)
        if busy:
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error="refused: a redaction of this capsule is already running",
            )
            raise HTTPException(
                status_code=409,
                detail="a redaction of this run is already running; try again when it has ended",
            )

        def _refused(reason: str, extra: dict[str, Any] | None = None) -> None:
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error=f"refused: {reason}",
                extra=extra,
            )

        try:
            proof, accepted_answer = await asyncio.to_thread(_redact_and_write)
        except RedactionTimeLimitError as e:
            _refused("time limit")
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Not done: the redaction reached its time limit of {e.seconds} s. "
                    "Nothing was redacted or rewritten, so treat this run as not redacted. "
                    f"Set a larger {ENV_TIME_LIMIT} and restart the server, or run "
                    "`nova redact --time-limit` on its machine."
                ),
            ) from e
        except UnreadableFolderError as e:
            _refused("a folder of the capsule cannot be read")
            raise HTTPException(
                status_code=409,
                detail=(
                    "a folder of the run cannot be read, so nothing was redacted or "
                    "rewritten. Make it readable on the server's machine and redact again."
                ),
            ) from e
        except CapsuleChangedError as e:
            _refused("the capsule changed during the scan")
            raise HTTPException(
                status_code=409,
                detail=(
                    "the run was changed or sealed while it was scanned. "
                    "Nothing was redacted or rewritten."
                ),
            ) from e
        except _NotWrittenError as e:
            logger.warning("redact: nothing of %s was written (%s)", cdir.name, e)
            _refused("the files could not be checked; nothing was written")
            raise HTTPException(
                status_code=500,
                detail=(
                    "the run's files could not be checked before the writes. Nothing was "
                    "redacted or rewritten, so treat this run as not redacted."
                ),
            ) from e
        except _WritesUnfinishedError as e:
            logger.warning("redact: the writes of %s did not finish (%s)", cdir.name, e)
            _refused("the writes did not finish; the run may be partly redacted", purge_record)
            # The databases were read again from files that may still hold the text.
            copies = (
                "Earlier text may also remain in the server's registry or query cache."
                if copies_left
                else "The server's registry and query cache were updated to match the "
                "files as they are now."
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    "the writes did not finish: this run may be partly redacted and has "
                    f"no new redaction proof. {copies} Treat it as not redacted, fix the "
                    "cause and redact it again."
                ),
            ) from e
        except DeleteBlockedError as e:
            _refused(e.code)
            text = change_refusal(e, where="POST /api/runs/{run_id}/redact")
            raise HTTPException(
                status_code=409, detail=f"{text} Nothing was changed."
            ) from e
        except _PriorProofUnusableError as e:
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    "redaction-proof.json cannot be used: expected a regular file "
                    "holding a redaction proof with a findings list"
                ),
            ) from e
        except Exception as e:  # noqa: BLE001
            audit.append(
                action="redact",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova redact", cdir),
                actor_token_fp=actor_fp,
                result="error",
                error=repr(e),
                extra=purge_record or None,
            )
            raise HTTPException(
                status_code=500, detail=client_error_text(e, where="redaction")
            ) from e
        finally:
            with _redactions_lock:
                _redactions_running.discard(capsule_key)

        findings = len(proof.get("findings", []))
        audit.append(
            action="redact",
            args={"run_id": run_id},
            cli_equivalent=nova_command("nova redact", cdir),
            actor_token_fp=actor_fp,
            extra={
                "findings_count": findings,
                "derived_copies_cleared": not copies_left,
                **{k: v for k, v in accepted_answer.items() if k == "accepted_through_proof"},
            },
        )
        return {
            "ok": True,
            "findings_count": findings,
            "proof_path": str(proof_path),
            **accepted_answer,
            # False: the run is redacted, but its copies could not be rewritten;
            # redact it again once nothing else uses the databases. True does not
            # promise that no byte of the earlier text is left in their files.
            "derived_copies_cleared": not copies_left,
        }

    # ---------- Layer B: Validate capsule ----------

    @app.post("/api/runs/{run_id}/validate", dependencies=[Depends(verify_token)])
    async def validate_capsule_endpoint(request: Request, run_id: str) -> dict[str, Any]:
        """Validate a capsule's schema and required files.

        Replicates the logic of `nova validate <capsule_dir>` without
        calling the CLI function (which calls typer.Exit).  Returns
        ``{"valid": bool, "errors": list[str], "run_id": str}``.
        """
        import json as _json

        import jsonschema  # type: ignore[import-untyped]
        import yaml

        from novafabric import _bounded_yaml  # noqa: PLC0415
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_proof_to_limits(cdir, request)
        await _hold_to_run_limits(cdir, request)

        # Reading and schema checks are slow: off the event loop, one at a time.
        def _validate() -> dict[str, Any]:
            _CAPSULE_SCHEMAS = {
                "capsule.yaml": "run-capsule.schema.json",
                "env.lock": "environment.schema.json",
                "redaction-proof.json": "secret-redaction.schema.json",
            }

            schema_dir = Path(__file__).parents[1] / "schemas"

            def _load_schema(name: str) -> dict[str, object]:
                return _json.loads((schema_dir / name).read_text())  # type: ignore[no-any-return]

            errors: list[str] = []

            # Validate schema-governed files
            for filename, schema_name in _CAPSULE_SCHEMAS.items():
                artifact = cdir / filename
                if not artifact.exists():
                    errors.append(f"missing: {filename}")
                    continue
                try:
                    schema = _load_schema(schema_name)
                    text = read_capsule_text(cdir, filename, operation="nova serve")
                    if filename.endswith(".json"):
                        data = _json.loads(text)
                    else:
                        data = _bounded_yaml.safe_load(text)
                    jsonschema.validate(data, schema, format_checker=jsonschema.FormatChecker())
                except jsonschema.ValidationError as exc:
                    errors.append(f"{filename}: {exc.message}")
                except (ValueError, yaml.YAMLError, YamlLimitError) as exc:
                    # What is wrong inside the caller's own file.
                    errors.append(f"{filename}: {exc}")
                except Exception as exc:  # noqa: BLE001 — an OS error names server paths
                    errors.append(
                        f"{filename}: "
                        + client_error_text(
                            exc, where=f"reading {filename}", message="cannot be read"
                        )
                    )

            # Required JSONL files
            for fname in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
                if not (cdir / fname).exists():
                    errors.append(f"missing: {fname}")

            # Optional lineage.jsonl — validate if present
            lineage_path = cdir / "lineage.jsonl"
            if lineage_path.exists():
                lineage_schema = _load_schema("lineage-edge.schema.json")
                try:
                    lineage_text = read_capsule_text(
                        cdir,
                        "lineage.jsonl",
                        operation="nova serve",
                        max_bytes=MAX_VALIDATE_LINEAGE_BYTES,
                    )
                except CapsuleFileTooLargeError as exc:
                    raise HTTPException(
                        status_code=413,
                        detail="Not validated: lineage.jsonl is over "
                        f"{MAX_VALIDATE_LINEAGE_BYTES:,} bytes, the API limit. "
                        "`nova validate <capsule_dir>` has no such limit.",
                    ) from exc
                # "\n" only: str.splitlines would cut a record at a U+2028 in a string.
                for i, line in enumerate(lineage_text.split("\n"), 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = _json.loads(line)
                        jsonschema.validate(record, lineage_schema,
                                           format_checker=jsonschema.FormatChecker())
                    except _json.JSONDecodeError as exc:
                        errors.append(f"lineage.jsonl line {i}: invalid JSON: {exc}")
                    except jsonschema.ValidationError as exc:
                        errors.append(f"lineage.jsonl line {i}: {exc.message}")

            # Required subdirectories
            for dname in ("inputs", "outputs"):
                if not (cdir / dname).is_dir():
                    errors.append(f"missing directory: {dname}")

            # Well-formed files that are not the signed ones are not a valid capsule.
            seal = broken_seal(cdir)
            if seal.broken:
                errors.append(f"seal: the capsule's seal does not verify (reason: {seal.reason})")

            return {"valid": len(errors) == 0, "errors": errors, "run_id": run_id, **seal.fields()}

        return await asyncio.get_running_loop().run_in_executor(validations, _validate)

    # ---------- Layer B: External score submission (ADR-0119, experimental) ----------

    @app.post("/api/runs/{run_id}/scores", status_code=201)
    @record_refusal(
        "score_submit",
        about_refusal.score,
        say=lambda status, reason: "malformed score submission" if status == 400 else reason,
    )
    async def submit_score_endpoint(
        run_id: str,
        http_request: Request,
        body: dict = Body(...),  # type: ignore[type-arg]
        actor_fp: str = Depends(verify_token),
    ) -> JSONResponse:
        """Append one externally-computed score to the run.

        It goes to ``scores.jsonl``, or to the score store when the capsule is sealed.

        The ADR-0119 ingest surface over the shared validation core
        (``novafabric.eval.score_submission``): fail-closed (a rejection writes
        nothing), append-only (corrections are new ``supersedes`` records, never
        edits), idempotent by ``score_id`` (identical replay → 200, no second
        line). Mirrors ``nova score submit``.
        """
        from datetime import datetime, timezone  # noqa: PLC0415

        from pydantic import ValidationError as _PydanticValidationError  # noqa: PLC0415

        from novafabric.eval.score_config import ScoreConfigViolation  # noqa: PLC0415
        from novafabric.eval.score_store import stored_score_files  # noqa: PLC0415
        from novafabric.eval.score_submission import (  # noqa: PLC0415
            HTTP_TURN_WAIT_S,
            RETRY_AFTER_S,
            CapsuleNotFoundError,
            CapsuleSealBrokenError,
            CapsuleUnusableError,
            IdempotencyConflictError,
            ScoresStreamBusyError,
            ScoreSubmissionRequest,
            SubjectNotFoundError,
            SubmissionInvalidError,
            SupersedesNotFoundError,
            evidence_files,
            submit_request,
        )

        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        try:
            request = ScoreSubmissionRequest.model_validate(body)
        except _PydanticValidationError as exc:
            raise HTTPException(status_code=400, detail=f"malformed score submission: {exc}")

        def _audit(result: str, error: str | None = None, **extra: Any) -> None:
            audit.append(
                action="score_submit",
                args={"run_id": run_id, "name": request.name,
                      "evaluator_id": request.evaluator_id},
                cli_equivalent=nova_command(
                    "nova score submit",
                    options=[
                        ("--capsule", cdir),
                        ("--name", request.name),
                        ("--value", gap("value")),
                        ("--evaluator", request.evaluator_id),
                        ("--subject", gap("subject")),
                        ("--eval-card", gap("eval_card")),
                    ],
                ),
                actor_token_fp=actor_fp,
                result=result,
                error=error,
                extra=extra or None,
            )

        try:
            await _hold_files_to_limits(cdir, http_request, lambda: evidence_files(cdir))
            # The scores of a sealed capsule are kept outside it.
            home, stored = await asyncio.to_thread(stored_score_files, cdir)
            await _hold_files_to_limits(home, http_request, stored)
        except HTTPException as exc:
            _audit("error", error=str(exc.detail))
            raise
        try:
            # Off the event loop: the append may wait (bounded) for the stream lock.
            result = await asyncio.to_thread(
                submit_request,
                cdir,
                request,
                db_path=db_path,
                turn_wait_s=HTTP_TURN_WAIT_S,
            )
        except SubmissionInvalidError as exc:
            # The text quotes the submitted values, which stay out of the audit log.
            _audit("error", error=type(exc).__name__)
            raise HTTPException(status_code=400, detail=str(exc))
        except (CapsuleNotFoundError, SubjectNotFoundError) as exc:
            _audit("error", error=str(exc))
            raise HTTPException(status_code=404, detail=score_refusal(exc, run_id=run_id))
        except IdempotencyConflictError as exc:
            _audit("error", error=str(exc))
            raise HTTPException(status_code=409, detail=str(exc))
        except (SupersedesNotFoundError, ScoreConfigViolation) as exc:
            # A config violation quotes the score's value, which can be free text.
            quotes = isinstance(exc, ScoreConfigViolation)
            _audit("error", error=type(exc).__name__ if quotes else str(exc))
            raise HTTPException(status_code=422, detail=score_refusal(exc, run_id=run_id))
        except ScoresStreamBusyError as exc:  # temporary: retry
            _audit("error", error=str(exc))
            raise HTTPException(
                status_code=503,
                detail=score_refusal(exc, run_id=run_id),
                headers={"Retry-After": str(RETRY_AFTER_S)},
            )
        except CapsuleSealBrokenError as exc:  # names the directory and reason only
            _audit("error", error=str(exc))
            raise HTTPException(status_code=409, detail=str(exc))
        except CapsuleUnusableError as exc:
            _audit("error", error=str(exc))
            raise HTTPException(status_code=422, detail=score_refusal(exc, run_id=run_id))

        _audit("ok", score_id=result.score.score_id,
               idempotent_replay=result.idempotent_replay)
        return JSONResponse(
            status_code=200 if result.idempotent_replay else 201,
            content={
                "score": json.loads(result.score.model_dump_json(exclude_none=True)),
                "idempotent_replay": result.idempotent_replay,
                "config_bound": result.config_bound,
                "submission": {
                    "principal": f"token:{actor_fp}",
                    "scope": "scores:write",
                    "received_at": datetime.now(timezone.utc).isoformat(),
                },
            },
        )

    # ---------- Policy check (DC-5) ----------

    @app.post(
        "/api/policy/check",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(400, 401, 403, 413, 422),
    )
    async def policy_check_endpoint(
        request: Request,
        body: dict = Body(...),  # type: ignore[type-arg]
    ) -> dict[str, Any]:
        """Evaluate a policy check interactively.

        Body: PolicyInput JSON, optionally with ``explain`` and ``policy_source``.
        Response: PolicyDecision JSON

        The packaged policies are evaluated for any ``read`` credential. A
        non-blank ``policy_source`` (the caller's own Rego) needs ``admin``
        (403 otherwise). Either way ``opa`` runs sandboxed — no server
        environment, no ``opa.runtime``/``http.send``/``net.lookup_ip_addr``,
        no network — in a worker thread with a timeout.
        """
        # serve-01: this route was read-scoped and evaluated caller Rego with
        # the server's environment, so opa.runtime().env returned the admin
        # session token to a read token.
        import uuid as _uuid

        from novafabric.policy import OpaEngine, OpaNotFoundError, PolicyInput
        from novafabric.serve.authz import Scope, require_held_scope

        require_types(body, booleans=("explain",))
        explain = bool(body.pop("explain", False))
        raw_source = body.pop("policy_source", None)
        if raw_source is not None and not isinstance(raw_source, str):
            raise HTTPException(status_code=422, detail="policy_source must be a string")
        policy_source: str | None = raw_source if raw_source and raw_source.strip() else None
        if policy_source is not None:
            # Checked before anything else touches the body: a refused caller
            # learns nothing about how its Rego or input would have fared.
            require_held_scope(
                request, Scope.admin, capability="evaluate caller-supplied Rego (policy_source)"
            )

        try:
            policy_input = PolicyInput.model_validate(body)
        except ValueError as exc:  # pydantic.ValidationError: the caller's input
            detail = client_error_text(
                exc, where="policy check", message="invalid policy input"
            )
            raise HTTPException(status_code=422, detail=detail)

        resource = policy_input.resource
        if (
            policy_input.action == "replay_attestation"
            and policy_source is None
            and (resource.replay_evidence is not None or resource.replay_exception is not None)
        ):
            # The gate allows an equivalence claim on verification facts. A caller typing
            # them would be asserting their own evidence; the gate builds them from the
            # signed artifacts (novafabric.evidence.replay_gate), so this route refuses them.
            raise HTTPException(
                status_code=422,
                detail=(
                    "replay_evidence and replay_exception are computed from the signed "
                    "artifacts, not supplied by a caller"
                ),
            )

        try:
            engine = OpaEngine(timeout_s=_POLICY_OPA_TIMEOUT_S)
            decision = await asyncio.to_thread(
                engine.evaluate, policy_input, explain=explain, policy_source=policy_source
            )
        except OpaNotFoundError:
            from novafabric.policy import PolicyDecision
            decision = PolicyDecision(
                allow=False,
                reason="opa binary not found — install OPA to evaluate policies",
                decision_id=str(_uuid.uuid4()),
                policy_path="",
            )

        return decision.model_dump(mode="json", exclude={"input_snapshot"})

    # ---------- DD-7: Object Capsule Store browser ----------

    @app.get("/api/storage/stats", dependencies=[Depends(verify_token)])
    async def storage_stats_endpoint() -> dict[str, Any]:
        """Return object capsule store statistics."""
        return await asyncio.to_thread(read_storage_stats)

    chain_slots = DiffSlots()

    @app.get("/api/storage/manifest-chain", dependencies=[Depends(verify_token)])
    async def manifest_chain_endpoint(
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        """Return the newest record of each of up to N manifest chains, newest first."""
        slot = chain_slots.take(MAX_CHAIN_READS)
        if slot is None:
            logger.warning("refused a manifest chain read: %d are running", MAX_CHAIN_READS)
            raise HTTPException(
                status_code=429,
                detail=f"Not read: {MAX_CHAIN_READS} reads of the manifest chain are already "
                "running. Try again in a few seconds.",
                headers={"Retry-After": "5"},
            )
        # The place is kept until the thread ends, also when its answer is no longer waited
        # for, here or by the client.
        return await answer_manifest_chain(limit, slot)

    # ---------- DD-2: Collector status ----------

    @app.get(
        "/api/infra/collector",
        dependencies=[Depends(verify_token)],
        response_model=None,  # the model below documents the body; it must not filter it
        responses={200: {"model": CollectorStatusResponse}},
    )
    async def collector_status_endpoint(request: Request) -> dict[str, Any]:
        """Return collector health. Returns {detected: false} if no health file is found.

        Nothing in NovaFabric writes the health file and the collector binary
        exports no metrics endpoint, so this reports only what an external writer
        put in the file (``spool_lag``, ``signing_p99_ms``, ``events_per_sec``,
        ``last_heartbeat``, ``version``). ``events_processed_total`` is deprecated
        and always ``null``.

        ``stale: true`` means the only source is a health file that has not been
        updated recently (``age_seconds`` says for how long); ``stale: null``
        means its age cannot be told. Only ``false`` is a current report.
        """
        import json as _json

        _warn_collector_metrics_url_ignored()
        stale_report: dict[str, Any] | None = None
        for health_path in _collector_health_paths():
            # The /tmp fallback lives in a world-writable directory: only
            # trust it when the file belongs to the user running the server,
            # so another local user cannot spoof collector health.
            if health_path == Path(
                _DEFAULT_COLLECTOR_HEALTH
            ) and not _owned_by_current_user(health_path):
                continue
            if health_path.exists():
                try:
                    data = _json.loads(health_path.read_text())
                    stale, age = _collector_health_freshness(
                        health_path, data.get("last_heartbeat")
                    )
                    report = {
                        "detected": True,
                        "stale": stale,
                        "age_seconds": age,
                        "spool_lag": data.get("spool_lag"),
                        "signing_p99_ms": data.get("signing_p99_ms"),
                        "events_per_sec": data.get("events_per_sec"),
                        # Deprecated: always null, never read from the file.
                        "events_processed_total": None,
                        "last_heartbeat": data.get("last_heartbeat"),
                        "collector_version": data.get("version", "unknown"),
                        "source": shown_path(health_path, full=full_paths(request)),
                    }
                    if stale is False:
                        return report
                    # A live source may still answer; keep the old report for when none does.
                    stale_report = stale_report or report
                except Exception:  # noqa: BLE001
                    pass

        return stale_report or {"detected": False, "events_processed_total": None}

    # ---------- Admin: token + role management (DD-8) ----------

    @app.get("/api/admin/tokens", dependencies=[Depends(verify_token)])
    async def list_tokens_endpoint(
        limit: int = Query(default=200, ge=1, le=2000),
        cursor: int | None = Query(
            default=None,
            ge=0,
            description="Byte-offset cursor from a previous response's next_cursor",
        ),
    ) -> dict[str, Any]:
        """List issued local tokens (stored in ~/.novafabric/tokens.jsonl).

        Bounded (ADR-0199): reads the append-only JSONL newest-first via
        ``audit.tail_lines`` (O(page) reverse scan), returning at most
        ``limit`` tokens plus an additive byte-offset ``next_cursor`` /
        ``truncated`` pair (same cursor contract as /api/audit). A revoke
        rewrites the file, which invalidates outstanding cursors — clients
        should restart from the first page after a mutation.
        """
        tokens_path = _nf_paths.tokens_path()
        tokens: list[dict[str, Any]] = []
        next_cursor: int | None = None
        for off, raw in audit.tail_lines(tokens_path, before_offset=cursor):
            try:
                t = token_store.record_of(raw.decode("utf-8"))
                if t is None:
                    continue
                # A field of another type reads as empty: nested deeply, it broke the list.
                shown = {k: v if isinstance(v, str) else "" for k, v in t.items()}
                # Never return the raw token value — only fingerprint + metadata
                tokens.append({
                    "label": shown.get("label", ""),
                    "fingerprint": shown.get("fingerprint", ""),
                    "created_at": shown.get("created_at", ""),
                    "revoked": bool(t.get("revoked", False)),
                    **(
                        {"expires_at": shown["expires_at"] if t["expires_at"] else None}
                        if "expires_at" in t
                        else {}
                    ),
                    # Report what is *enforced*, not the raw field: a record
                    # predating ADR-0228 (no scope key) is admin, and one whose
                    # scope is not recognised holds nothing ("none").
                    "scope": _effective_scope_label(t),
                })
            except Exception:  # noqa: BLE001
                pass
            if len(tokens) >= limit:
                if off > 0:
                    next_cursor = off
                break
        return {
            "tokens": tokens,
            "session_token_fingerprint": server_token_fp,
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
        }

    @app.post("/api/admin/tokens")
    @record_refusal("issue_token", about_refusal.issue_token, confirmed=True)
    async def issue_token_endpoint(
        body: IssueTokenRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Issue a new local session token."""
        import secrets as _secrets

        if not body.confirmed:
            raise HTTPException(
                status_code=400, detail="confirmation required (set confirmed=true)"
            )
        if body.label in RESERVED_LABELS:
            raise HTTPException(
                status_code=422,
                detail=f"the label {body.label} is reserved: "
                "`nova serve --end-sessions` revokes every token that has it",
            )
        new_token = _secrets.token_urlsafe(32)
        # ADR-0252: the store keeps a digest, not the token, and writes 0600. The
        # previous record held the secret verbatim in a 0664 file — while the list
        # endpoint two functions up takes care never to return it over the wire.
        try:
            record = token_store.issue(body.label, new_token, body.scope)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        fp = record["fingerprint"]
        audit.append(
            action="issue_token",
            args={"label": body.label, "scope": record["scope"]},
            # There is no CLI that mints this kind of token. `nova server
            # issue-token` produces an unrelated offline ed25519 JWT (ADR-0018)
            # and has no --label flag; citing it made the audit trail name a
            # command that does not exist.
            cli_equivalent="",
            actor_token_fp=actor_fp,
            extra={"fingerprint": fp},
        )
        withdraw_unrecorded(record["token_digest"])
        # Return the token value ONCE — it is not recoverable from the store.
        return {
            "ok": True,
            "token": new_token,
            "fingerprint": fp,
            "label": body.label,
            "scope": record["scope"],
            "warning": (
                "Save this token — it is stored only as a digest and cannot be "
                f"shown again. It carries the '{record['scope']}' scope "
                "(ADR-0228); the default 'admin' scope grants the same full "
                "access as the dashboard token."
            ),
        }

    @app.delete("/api/admin/tokens/{fingerprint}")
    @record_refusal("revoke_token", about_refusal.revoke_token, unrecordable="act")
    async def revoke_token_endpoint(
        fingerprint: str,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Revoke a token by fingerprint."""

        if not is_safe_path_segment(fingerprint):
            raise HTTPException(status_code=400, detail="invalid fingerprint")
        # ADR-0252: revocation now takes effect, because verify_token reads this
        # store. It also rewrites at 0600 — the old rewrite created its temp file
        # at the process umask, so one revoke widened a 0600 file back to 0664.
        if not token_store.revoke(fingerprint):
            raise HTTPException(status_code=404, detail="token not found")
        _stream_auth.token_revoked()
        audit.append(
            action="revoke_token",
            args={"fingerprint": fingerprint},
            # No command revokes a dashboard token: `nova server revoke-token` takes a
            # `nova server` token id, from another store.
            cli_equivalent="",
            actor_token_fp=actor_fp,
        )
        return {"ok": True, "fingerprint": fingerprint, "revoked": True}

    def _role_command_options() -> tuple[tuple[str, Path], ...]:
        """``--db-path`` for a ``nova server`` role command, when it needs one.

        The command takes the server config's ``db_path``, else the default registry.
        Without the option it would change another file than this dashboard does.
        """
        used = db_path or _nf_paths.registry_db_path()
        try:
            from novafabric.server.config import load_config  # noqa: PLC0415

            configured = load_config().db_path
        except Exception:  # noqa: BLE001 — unknown, so name the file
            return (("--db-path", used.absolute()),)
        taken = Path(configured) if configured else _nf_paths.registry_db_path()
        return () if taken.absolute() == used.absolute() else (("--db-path", used.absolute()),)

    def _assign_role_command(subject: str, role: str) -> str:
        return nova_command(
            "nova server assign-role", subject, role, options=_role_command_options()
        )

    def _revoke_role_command(subject: str, role: str) -> str:
        return nova_command(
            "nova server revoke-role", subject, role, options=_role_command_options()
        )

    @app.get("/api/admin/roles", dependencies=[Depends(verify_token)])
    async def list_roles_endpoint(
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """List role assignments (local mode).

        ADR-0060: local experimental mode exposes the same role surface as
        production /v0/admin/roles, sharing the rbac_store backend. The shared
        token in serve mode is implicitly admin.
        """
        from novafabric.registry.store import get_db_path
        from novafabric.server import rbac_store, workspace_store

        oidc = oidc_configured()
        most = _reports.MAX_REPORT_ROWS
        assignments = rbac_store.list_assignments(
            db_path=db_path, limit=most + 1, for_display=True
        )
        # The gate GET /v0/admin/roles applies. A registry that is not there holds no
        # membership, and asking it would create the file on a read.
        in_force = (db_path or get_db_path()).exists() and (
            workspace_store.role_assignments_in_force(db_path=db_path)
        )
        enriched = [{**row, "effective_now": in_force} for row in assignments[:most]]
        notes = []
        if not oidc:
            notes.append(
                "Role management requires server mode: the shared dashboard token is"
                " unconditionally admin, whatever these rows say."
            )
        if not in_force:
            notes.append(
                "Assignments are not in force:"
                f" {workspace_store.NOT_IN_FORCE_EXPLANATION}"
            )
        return {
            "server_mode": oidc,
            "roles": enriched,
            "truncated": len(assignments) > most,
            "message": " ".join(notes),
        }

    @app.post("/api/admin/roles", status_code=201)
    @record_refusal(
        "assign_role",
        functools.partial(about_refusal.assign_role, options=_role_command_options),
        say=lambda status, reason: "invalid role" if status == 422 else reason,
    )
    @off_loop.writes_registry
    async def assign_role_endpoint(
        body: AssignRoleRequest,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Assign a role to a subject (idempotent). Local-mode admin shortcut."""
        from novafabric.server import rbac_store
        from novafabric.server.rbac import Role

        try:
            role_enum = Role(body.role)
        except ValueError as e:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"invalid role {body.role!r}; "
                    f"must be one of {[r.value for r in Role]}"
                ),
            ) from e

        # ADR-0231 D2: capture the state AT the mutation site, before and after.
        # Re-reading after the fact races concurrent writers and would record a
        # transition that never occurred. "alice was granted admin" is the fact
        # an auditor needs; "someone asked for admin for alice" is what the
        # request args alone record.
        prior_roles = sorted(rbac_store.get_roles(body.subject, db_path=db_path))
        rbac_store.assign_role(
            body.subject, role_enum.value, f"local:{actor_fp}", db_path=db_path
        )
        current_roles = sorted(rbac_store.get_roles(body.subject, db_path=db_path))
        audit.append(
            action="assign_role",
            args={"subject": body.subject, "role": role_enum.value},
            cli_equivalent=_assign_role_command(body.subject, role_enum.value),
            actor_token_fp=actor_fp,
            result="ok",
            resource=f"role_assignment:{body.subject}",
            prior={"roles": prior_roles},
            current={"roles": current_roles},
        )
        return {
            "ok": True,
            "subject": body.subject,
            "role": role_enum.value,
            "assigned_by": f"local:{actor_fp}",
        }

    @app.delete("/api/admin/roles/{subject:name}/{role:last}")
    @record_refusal(
        "revoke_role",
        functools.partial(about_refusal.revoke_role, options=_role_command_options),
        unrecordable="act",
    )
    @off_loop.writes_registry
    async def revoke_role_endpoint(
        subject: str,
        role: str,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Revoke a role from a subject. 404 if not found, 409 if lockout would occur."""
        from novafabric.server import rbac_store
        from novafabric.server.rbac_store import LastAdminError

        prior_roles = sorted(rbac_store.get_roles(subject, db_path=db_path))
        try:
            # L15: `nova serve` has no OIDC, so the ADR-0060 guard always applies
            # here (a stray NOVA_OIDC_ISSUER env var used to switch it off).
            deleted = rbac_store.revoke_role(
                subject, role, db_path=db_path, oidc_configured=False
            )
        except LastAdminError as e:
            audit.append(
                action="revoke_role",
                args={"subject": subject, "role": role},
                cli_equivalent=_revoke_role_command(subject, role),
                actor_token_fp=actor_fp,
                result="error",
                error=str(e),
            )
            raise HTTPException(status_code=409, detail=str(e)) from e

        if not deleted:
            audit.append(
                action="revoke_role",
                args={"subject": subject, "role": role},
                cli_equivalent=_revoke_role_command(subject, role),
                actor_token_fp=actor_fp,
                result="error",
                error="not found",
            )
            raise HTTPException(
                status_code=404,
                detail=f"no assignment of role {role!r} to {subject!r}",
            )

        audit.append(
            action="revoke_role",
            args={"subject": subject, "role": role},
            cli_equivalent=_revoke_role_command(subject, role),
            actor_token_fp=actor_fp,
            result="ok",
            resource=f"role_assignment:{subject}",
            prior={"roles": prior_roles},
            current={"roles": sorted(rbac_store.get_roles(subject, db_path=db_path))},
        )
        return {"ok": True, "subject": subject, "role": role}

    # ---------- Tool permission events (ComplianceTab / cap-004) ----------

    def _tool_permission_db_path() -> Path:
        env = os.environ.get("NOVAFABRIC_TOOL_PERMISSION_DB_PATH")
        if env:
            return Path(env)
        nova_data = _nf_paths.nova_home()
        return nova_data / "compliance" / "tool_permission_idx.db"

    @app.get("/api/runs/{run_id}/tool-permission-events", dependencies=[Depends(verify_token)])
    async def tool_permission_events_endpoint(run_id: str) -> dict[str, Any]:
        """Return ToolPermissionEvent records for a capsule, at most ``MAX_REPORT_ROWS``.

        ``events_total`` counts them all; ``events_truncated`` says some are left out.
        """
        from novafabric.compliance.tool_permission.index import PermissionEventIndex

        db_path = _tool_permission_db_path()
        if not db_path.exists():
            return {
                "run_id": run_id, "events": [], "events_total": 0, "events_truncated": False,
            }
        idx = PermissionEventIndex(db_path)
        try:
            idx.open()
            events = idx.query_by_capsule(run_id, limit=_reports.MAX_REPORT_ROWS)
            total = idx.count_by_capsule(run_id)
        finally:
            idx.close()
        return {
            "run_id": run_id,
            "events": [e.model_dump() for e in events],
            "events_total": total,
            "events_truncated": total > len(events),
        }

    # ---------- Compliance exports (ComplianceTab — ADR-0054/0055/0057) ----------

    @app.get("/api/compliance/annex-iv", dependencies=[Depends(verify_token)])
    async def compliance_annex_iv_endpoint(
        request: Request,
        run_id: str,
        deployment_id: str,
    ) -> dict[str, Any]:
        """Build and return an EU AI Act Annex IV document as JSON-LD."""
        try:
            from novafabric.compliance.export.annex_iv import RECORD_FILES, AnnexIVExporter
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/annex-iv"),
            ) from exc

        capsule_path = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(capsule_path, request, ["capsule.yaml", *RECORD_FILES])
        try:
            exporter = await off_loop.one_at_a_time(AnnexIVExporter)
            document = await off_loop.one_at_a_time(
                exporter.build_annex_iv_document,
                deployment_id=deployment_id,
                capsule_dir=capsule_path,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=422, detail=client_error_text(exc, where="Annex IV export")
            ) from exc

        complete_count = sum(1 for e in document.elements if e.completeness_flag == "complete")
        return encodable_answer({
            "run_id": run_id,
            "deployment_id": deployment_id,
            "complete_elements": complete_count,
            "total_elements": len(document.elements),
            "document": document.model_dump(),
        })

    @app.get("/api/compliance/nis2", dependencies=[Depends(verify_token)])
    async def compliance_nis2_endpoint(
        request: Request,
        run_id: str,
        incident_id: str,
        phase: int = 1,
    ) -> dict[str, Any]:
        """Build and return a NIS2 incident report as JSON."""
        try:
            from novafabric.compliance.export.nis2 import NIS2Exporter
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/nis2"),
            ) from exc

        if phase not in (1, 2, 3):
            raise HTTPException(status_code=422, detail="phase must be 1, 2, or 3")

        capsule_path = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(
            capsule_path,
            request,
            [
                "capsule.yaml",
                "tool-permission-events.jsonl",
                "tool_permission_events.jsonl",
            ],
        )
        try:
            exporter = NIS2Exporter(cap006_available=False)
            report = await off_loop.one_at_a_time(
                exporter.build_nis2_report,
                incident_id=incident_id,
                capsule_dir=capsule_path,
                phase=phase,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=422, detail=client_error_text(exc, where="NIS2 export")
            ) from exc

        missing_count = sum(1 for e in report.completeness_summary if e.status == "missing")
        return encodable_answer({
            "run_id": run_id,
            "incident_id": incident_id,
            "phase": phase,
            "missing_fields": missing_count,
            "report": report.model_dump(),
        })

    @app.get("/api/compliance/subject-proof", dependencies=[Depends(verify_token)])
    async def compliance_subject_proof_endpoint(subject_id: str) -> dict[str, Any]:
        """Return GDPR Art. 17 redaction proof for a data subject."""
        import hashlib
        import hmac
        from datetime import datetime, timezone

        try:
            from novafabric.compliance.pii.index import RedactionSubjectIndex
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/subject-proof"),
            ) from exc

        pepper_raw = os.environ.get("NOVA_PII_PEPPER", "")
        if not pepper_raw:
            raise HTTPException(
                status_code=503,
                detail="NOVA_PII_PEPPER env var not set — required for subject proof lookup",
            )
        pepper = pepper_raw.encode("utf-8")
        mac = hmac.new(pepper, subject_id.encode("utf-8"), hashlib.sha256)
        subject_hmac = "sha256:" + mac.hexdigest()

        nova_data = _nf_paths.nova_home()
        db_path = nova_data / "compliance" / "redaction_subject_idx.db"

        if not db_path.exists():
            return {
                "subject_id_hmac": subject_hmac,
                "records": [],
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "note": "Redaction index not found — no records for this subject.",
            }

        most = _reports.MAX_REPORT_ROWS
        idx = RedactionSubjectIndex(db_path=db_path)
        try:
            with idx:
                records = idx.lookup_subject(subject_hmac, limit=most + 1)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="subject proof lookup"),
            ) from exc

        return {
            "subject_id_hmac": subject_hmac,
            "records": [
                {
                    "capsule_id": r.capsule_id,
                    "field_path": r.field_path,
                    "legal_basis": r.legal_basis,
                    "redacted_at_utc": r.redacted_at_utc,
                }
                for r in records[:most]
            ],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            # Sent only for a cut list: a proof of some redactions is not one of all.
            **({"truncated": True} if len(records) > most else {}),
        }

    # ---------- Governance: risk classification (GovernanceTab — ADR-0056) ----------

    @app.get("/api/governance/classify", dependencies=[Depends(verify_token)])
    async def governance_classify_endpoint(
        request: Request,
        run_id: str,
        vocabulary: str = "eu-ai-act/2024.1.0",
    ) -> dict[str, Any]:
        """Classify the AI system declared in a capsule's ``asset`` block.

        ``asset.domain`` and ``asset.description`` are required, as for ``nova
        classify from-capsule``: without them the answer is a 422 that names
        them and no tier. All three bundled vocabularies are applied on every
        call; ``result.vocabulary_version`` names them. 400 when ``capsule.yaml``
        is not a YAML mapping.
        """
        try:
            from novafabric.compliance.export._seal_guard import broken_seal
            from novafabric.governance.capsule_record import (
                CapsuleSystemError,
                record_from_manifest,
            )
            from novafabric.governance.classifier import RiskTierClassifier
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/governance/classify"),
            ) from exc

        valid_vocabs = {"eu-ai-act/2024.1.0", "nist-ai-rmf/1.0.0", "omb-m-24-10/1.0.0"}
        if vocabulary not in valid_vocabs:
            raise HTTPException(
                status_code=422,
                detail=f"unknown vocabulary {vocabulary!r}; valid: {sorted(valid_vocabs)}",
            )

        capsule_path = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(capsule_path, request, ["capsule.yaml"])
        # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError
        # -> 422, never a risk tier inferred from an empty manifest.
        manifest_text = await off_loop.in_thread(
            read_required_capsule_text, capsule_path, "capsule.yaml", operation="nova serve"
        )
        import yaml as _yaml

        from novafabric import _bounded_yaml  # noqa: PLC0415

        try:
            manifest: Any = await off_loop.one_at_a_time(
                _bounded_yaml.safe_load, manifest_text or ""
            )
        except _bounded_yaml.YamlLimitError:
            raise
        except (_yaml.YAMLError, ValueError, RecursionError):  # ValueError: bad date
            manifest = None
        if not isinstance(manifest, dict):
            raise HTTPException(status_code=400, detail="capsule.yaml is not a YAML mapping")

        try:
            record = record_from_manifest(manifest, run_id_of(manifest, capsule_path.name))
        except CapsuleSystemError as exc:
            # 422 and no tier. The message names fields, never their values.
            raise HTTPException(status_code=422, detail=str(exc)) from None

        try:
            classifier = await off_loop.one_at_a_time(RiskTierClassifier)
            result = classifier.classify(record)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="classification"),
            ) from exc

        seal = await asyncio.to_thread(broken_seal, capsule_path)
        warning = (
            "The capsule's seal does not verify, so the asset block this was classified "
            "from cannot be trusted. "
            if seal.broken
            else ""
        )
        return encodable_answer({
            **seal.fields(),
            "run_id": run_id,
            "vocabulary": vocabulary,
            "result": result.model_copy(
                update={"classification_capsule_id": capsule_path.name}
            ).model_dump(),
            "note": (
                f"{warning}"
                "Classified from the capsule's asset block with all bundled vocabularies. "
                "To describe the system in full, run `nova classify run --input "
                "<system.yaml>`."
            ),
        })

    # ---------- Compliance audit (ComplianceTab — ADR-0061) ----------

    @app.get("/api/compliance/audit/map", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def compliance_audit_map_endpoint(
        profile: str = "nist-ai-rmf",
    ) -> dict[str, Any]:
        """List evidence checkers for a compliance profile."""
        try:
            from novafabric.compliance.audit.loader import load_profile_confined
            from novafabric.compliance.audit.models import COVERED_MEANING
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/audit/map"),
            ) from exc

        try:
            ctrl_profile = load_profile_confined(_profile_arg(profile), capsule_dir=capsule_dir)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=_profile_refusal_text(exc)) from exc

        checkers: list[dict[str, Any]] = []
        for ctrl in ctrl_profile.controls:
            for req in ctrl.evidence_requirements:
                checkers.append({
                    "control_id": ctrl.id,
                    "control_title": ctrl.title,
                    "evidence_type": req.evidence_type,
                    "required": req.required,
                    "description": req.description,
                })

        return {
            "profile": profile,
            "profile_name": ctrl_profile.name,
            "framework": ctrl_profile.framework,
            "control_count": len(ctrl_profile.controls),
            "checkers": checkers,
            "status_meaning": COVERED_MEANING,
        }

    @app.post("/api/compliance/audit/report", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def compliance_audit_report_endpoint(
        request: Request, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Run compliance audit against a capsule and return a coverage report."""
        try:
            from novafabric.compliance.audit.loader import load_profile_confined
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/audit/report"),
            ) from exc

        require_types(body, strings=("profile",))
        run_id = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        profile = body.get("profile", "nist-ai-rmf")

        capsule_path = _resolve_capsule(run_id, capsule_dir)

        try:
            ctrl_profile = load_profile_confined(_profile_arg(profile), capsule_dir=capsule_dir)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=_profile_refusal_text(exc)) from exc

        # Exactly the requested capsule (review serve-05: data_dir=capsule.parent
        # made the engine look in <store>/capsules and report 0 capsules).
        try:
            report = _audit_scan(
                {"data_dir": capsule_dir, "profile": ctrl_profile,
                 "capsule_paths": [capsule_path]},
                request,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="audit scan"),
            ) from exc

        return {
            "run_id": run_id,
            "profile": profile,
            **shown_fields(
                report.model_dump(by_alias=True), "data_dir", full=full_paths(request)
            ),
            # The same decision as the exit code of `nova audit map` for this capsule.
            "gate_passed": report.map_gate_passed,
        }

    # ---------- Examiner exports (ComplianceTab — ADR-0061/0062) ----------

    @app.post("/api/compliance/examiner/{format}", dependencies=[Depends(verify_token)])
    @record_call(
        "export_examiner",
        lambda call: (
            {
                **named(call, "format"),
                **named(call.get("body"), "run_id", "baseline_run_id", "allow_unsafe_skips"),
            },
            _examiner_argv(call),
        ),
    )
    async def compliance_examiner_endpoint(
        request: Request,
        format: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Export a capsule in examiner format (bagit | pccp | iso42001)."""
        valid_formats = {"bagit", "pccp", "iso42001"}
        if format not in valid_formats:
            raise HTTPException(
                status_code=422,
                detail=f"unknown examiner format {format!r}; valid: {sorted(valid_formats)}",
            )

        try:
            from novafabric.compliance.export._redaction_gate import UnsafeSkipsExportError
            from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
            from novafabric.compliance.export.examiner import (
                BagItExporter,
                CapsuleIndexTooLargeError,
                ISO42001Exporter,
                NoCapsulesInPeriodError,
                PCCPExporter,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/examiner/{format}"),
            ) from exc

        require_types(
            body, strings=("baseline_run_id",), booleans=("allow_unsafe_skips",)
        )
        if format == "bagit":  # the one format that reads the waiver
            _require_waiver_scope(request, body)
        run_id = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")

        capsule_path = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        import tempfile

        try:
            if format == "bagit":
                await _hold_files_to_limits(
                    capsule_path,
                    request,
                    ["capsule.yaml", "capsule-manifest.json", "redaction-proof.json"],
                )
                with tempfile.TemporaryDirectory() as tmp:
                    bagit_exp = BagItExporter(capsule_id=run_id, data_dir=capsule_path)
                    out = await off_loop.one_at_a_time(
                        bagit_exp.export,
                        output_dir=Path(tmp),
                        allow_unsafe_skips=bool(body.get("allow_unsafe_skips")),
                    )
                    size = out.stat().st_size
                return {
                    "ok": True,
                    "format": "bagit",
                    "run_id": run_id,
                    "output_path": f"{run_id}-bag.zip",
                    "size_bytes": size,
                    "note": "BagIt ZIP generated in-memory. Use "
                            "`nova export-examiner bagit` to write to disk.",
                }

            elif format == "pccp":
                # PCCP requires baseline + proposed capsule IDs; for dashboard
                # use the same capsule as both, indicating single-capsule report.
                # The baseline is found exactly like run_id: one name (400 otherwise),
                # a run in this server's capsule dir (404 if absent, 403 for a link
                # resolving outside the read roots), and only that directory is read.
                baseline = _require_path_segment(
                    body.get("baseline_run_id") or run_id, "baseline_run_id"
                )
                baseline_path = await off_loop.in_thread(_resolve_capsule, baseline, capsule_dir)
                for side in (baseline_path, capsule_path):
                    await _hold_files_to_limits(side, request, ["capsule.yaml"])
                with tempfile.TemporaryDirectory() as tmp:
                    pccp_exp = PCCPExporter(
                        baseline_capsule_id=baseline,
                        proposed_capsule_id=run_id,
                        data_dir=capsule_path.parent,
                        baseline_dir=baseline_path,
                        proposed_dir=capsule_path,
                    )
                    out = await off_loop.one_at_a_time(
                        pccp_exp.export, output_path=Path(tmp) / "pccp.json"
                    )
                    size = out.stat().st_size
                return {
                    "ok": True,
                    "format": "pccp",
                    "run_id": run_id,
                    "output_path": "pccp.json",
                    "size_bytes": size,
                    "note": "PCCP document generated. "
                            "Use `nova export-examiner pccp` to write to disk.",
                }

            else:  # iso42001
                # The audit period asked for (CLI form YYYY-MM-DD/YYYY-MM-DD),
                # else the trailing year — never a fixed start date (serve-16).
                period_start, period_end = _iso_period(body.get("period"))
                bounds = read_bounds(
                    diff_configured, shared=diff_shared, headers=request.headers
                )
                with tempfile.TemporaryDirectory() as tmp:
                    iso_exp = ISO42001Exporter(
                        data_dir=capsule_path.parent,
                        period_start=period_start,
                        period_end=period_end,
                        # One run over it is named in omitted_capsules, not a 413.
                        max_manifest_bytes=(
                            None if bounds is None or bounds[4] == sys.maxsize else bounds[4]
                        ),
                        max_index_bytes=_byte_limit(bounds),
                    )
                    try:
                        out = await off_loop.one_at_a_time(
                            iso_exp.export, output_path=Path(tmp) / "iso42001.zip"
                        )
                    except NoCapsulesInPeriodError as exc:
                        left_out = iso_exp.omission_summary()
                        raise HTTPException(
                            status_code=422,
                            detail=(
                                "Not done: no capsule in the audit period "
                                f"{period_start.date()} to {period_end.date()}, so there is "
                                "nothing to give as evidence. "
                                + (f"{left_out}. " if left_out else "")
                                + "For another period, send `period` or run "
                                "`nova export-examiner iso42001 --period`."
                            ),
                        ) from exc
                    size = out.stat().st_size
                note = (
                    "ISO 42001 evidence package generated. "
                    "Use `nova export-examiner iso42001` to write to disk."
                )
                omissions: dict[str, Any] = {}
                if iso_exp.omitted:
                    omissions["omitted_capsules"] = iso_exp.omitted
                    note += f" {iso_exp.omission_summary()}."
                return {
                    "ok": True,
                    "format": "iso42001",
                    "run_id": run_id,
                    "period": f"{period_start.date()}/{period_end.date()}",
                    "output_path": "iso42001.zip",
                    "size_bytes": size,
                    "note": note,
                    **omissions,
                }

        except HTTPException:
            raise
        except UnsafeSkipsExportError as exc:
            detail = client_error_text(
                exc, where="examiner export", run_id=run_id, message=_UNREDACTED_REFUSAL
            )
            raise HTTPException(status_code=409, detail=detail) from exc
        except CapsuleIndexTooLargeError as exc:
            over = whole_file_detail("bytes", exc.limit, "the list of runs in the period")
            raise HTTPException(status_code=413, detail=f"Not done: {over}") from exc
        except CapsuleSealInvalidError as exc:
            # A capsule whose .seal fails verification is refused: the request conflicts
            # with the capsule's state, it is not a server fault.
            raise HTTPException(
                status_code=409,
                detail=f"examiner export failed: {_seal_refusal_text(exc, 'examiner export')}",
            ) from exc
        except FileNotFoundError as exc:
            # PCCPExporter raises it for a run or baseline with no manifest.
            if format != "pccp":
                raise HTTPException(
                    status_code=500,
                    detail=client_error_text(exc, where="examiner export"),
                ) from exc
            raise HTTPException(
                status_code=404,
                detail=client_error_text(
                    exc,
                    where="examiner export",
                    message="no capsule manifest (capsule.yaml) for the run or its baseline",
                ),
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="examiner export"),
            ) from exc

    # ---------- NovaSeal maker-checker (SealTab) ----------

    def _seal_db_path() -> Path:
        from novafabric.trust.novaseal.config import resolve_merkle_db_path
        return resolve_merkle_db_path()

    def _policy_bypass_limit() -> float | None:
        """The latest policy's bypass limit in hours, or None when none can be read.

        Reads the store the verify route reads, and does not create a missing one.
        """
        from novafabric.promote.exceptions import PolicyNotFoundError  # noqa: PLC0415
        from novafabric.promote.policy_store import PolicyStore  # noqa: PLC0415
        from novafabric.promote.predicates import stored_bypass_limit_hours  # noqa: PLC0415
        from novafabric.trust.novaseal.config import SealConfigError  # noqa: PLC0415

        try:
            path = _seal_db_path()
            if not path.is_file():
                return None
            store = PolicyStore(path)
            try:
                return stored_bypass_limit_hours(store.get_latest())
            finally:
                store.close()
        except (SealConfigError, PolicyNotFoundError, ValueError, OSError, sqlite3.Error) as exc:
            logging.getLogger(__name__).warning(
                "bypass duration not checked: no promotion policy could be read (%s)",
                type(exc).__name__,
            )
            return None

    def _default_policy_db_or_http() -> Path:
        """The default promotion-policy store (the resolved NovaSeal log), or 422."""
        from novafabric.promote.policy_location import (  # noqa: PLC0415
            PolicyDbLocationError,
            default_policy_db,
        )

        try:
            return default_policy_db()
        except PolicyDbLocationError as exc:
            # The message names server configuration (seal config paths, a redacted DSN).
            raise HTTPException(
                status_code=422,
                detail=withheld_text(str(exc), where="locating the promotion-policy store"),
            ) from exc

    def _novaseal_db_check(full: bool) -> dict[str, Any]:
        """The /api/doctor ``novaseal_db`` row: the log capture seals into (audit M2).

        A Postgres log is reported, never connected to here, and its DSN is shown
        with the password redacted (audit H2).
        """
        from novafabric.trust.novaseal.config import SealConfigError, resolve_merkle_db_uri
        from novafabric.trust.novaseal.log_location import (
            is_postgres_dsn,
            redact_location,
            shown_location,
        )

        try:
            location = resolve_merkle_db_uri()
        except SealConfigError as exc:
            detail = client_error_text(exc, where="reading the seal configuration")
            return {"name": "novaseal_db", "ok": False, "detail": detail}
        if is_postgres_dsn(location):
            return {
                "name": "novaseal_db",
                "ok": True,
                "detail": f"{redact_location(location)} (Postgres; not connected by this check)",
            }
        return {
            "name": "novaseal_db",
            "ok": Path(location).exists(),
            "detail": shown_path(shown_location(location), full=full),
        }

    @app.get(
        "/api/seal/policy",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(401, 403, 422),
    )
    async def seal_policy_endpoint() -> dict[str, Any]:
        """Return the latest promotion policy predicate.

        When no policy has been signed yet, this returns 200 with
        ``configured: false`` (rather than 404) so the read-only dashboard can
        render a clean "no policy yet" empty state without logging a browser
        console error on every load. ``nova policy sign`` creates one.
        """
        from novafabric.promote.exceptions import PolicyNotFoundError
        from novafabric.promote.policy_store import PolicyStore
        from novafabric.promote.predicates import stored_policy_predicate

        db_path = _default_policy_db_or_http()
        # Inside a sealed capsule the store is read without writing anything.
        policy_store = PolicyStore(
            db_path, read_only=sealed_capsule_containing(db_path) is not None
        )
        try:
            try:
                version = policy_store.get_latest_version()
                bundle_json = policy_store.get_latest()
            except PolicyNotFoundError:
                return {
                    "configured": False,
                    "version": None,
                    "predicate": None,
                    "created_at": None,
                    "detail": "No promotion policy — run `nova policy sign` to create one.",
                }
            created_at = policy_store.get_latest_created_at()
        finally:
            policy_store.close()

        try:
            predicate = stored_policy_predicate(bundle_json)
        except ValueError as exc:
            detail = client_error_text(
                exc,
                where="reading the promotion policy",
                message="the stored promotion policy cannot be read",
            )
            raise HTTPException(status_code=422, detail=detail) from exc

        return {
            "configured": True,
            "version": version,
            "predicate": predicate,
            "created_at": created_at,
        }

    @app.get("/api/seal/{capsule_id}/proposals", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def seal_list_proposals_endpoint(capsule_id: str) -> list[dict[str, Any]]:
        """List all proposals for a capsule with their approval status."""
        capsule_id = _require_path_segment(capsule_id, "capsule_id")

        from novafabric.promote.bundle_store import PromoteBundleStore
        from novafabric.promote.service_data_dir import service_seal_data_dir
        from novafabric.promote.verifier import stored_decision, stored_proposal

        data_dir = service_seal_data_dir()
        bundle_store = PromoteBundleStore(
            data_dir, fallback_dirs=_nf_paths.seal_fallback_data_dirs(data_dir)
        )
        summaries: list[dict[str, Any]] = []

        proposal_uuids = bundle_store.list_proposals(capsule_id)
        _whole_or_413(proposal_uuids, "proposals")
        for proposal_uuid in proposal_uuids:
            proposal = stored_proposal(capsule_id, proposal_uuid, bundle_store)
            # A signed "rejected" is stored in the same place and is not an approval.
            stored = stored_decision(capsule_id, proposal_uuid, bundle_store)

            summaries.append({
                "uuid": proposal_uuid,
                "capsule_id": capsule_id,
                "proposer_subject": proposal.proposer_subject,
                "justification": proposal.justification,
                "timestamp": proposal.timestamp,
                "policy_version": proposal.policy_version,
                "has_approval": stored.decision == "approved",
                "approver_subject": stored.approver_subject,
                "approval_timestamp": stored.timestamp,
                # approved, rejected, unreadable, or null when no approval is stored
                "decision": stored.decision,
            })

        return summaries

    _SEAL_CHECK_NAMES = [
        "Proposal signature + proposer in policy",
        "Approval signature + approver in policy",
        "proposal_digest match",
        "No self-approval",
        "Timestamp ordering (approval > proposal)",
    ]
    _SEAL_EXIT_TO_CHECK: dict[int, int] = {3: 0, 4: 1, 5: 2, 6: 3, 7: 4}

    # ---------- v0.44.0: Sigstore keyless signing / verification routes ----------
    # IMPORTANT: these static-path routes MUST be registered before the parametric
    # /api/seal/{capsule_id}/verify route so FastAPI routes them correctly.

    @app.post("/api/seal/sigstore/sign", dependencies=[Depends(verify_token)])
    @record_call(
        "sigstore_sign",
        lambda call: (
            named(call.get("body"), "capsule_id"),
            nova_argv(
                "nova seal sign", gap("capsule_manifest"),
                options=[("--backend", "sigstore"), ("--capsule-id", sent(call, "capsule_id"))],
            ),
        ),
        keep=("log_index",),
    )
    async def seal_sigstore_sign_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        """Sign a capsule artifact using Sigstore keyless signing (ADR-0071).

        Requires novafabric[sigstore] to be installed.  Uses the ambient OIDC
        provider (GitHub Actions, Google Workload Identity, interactive browser
        flow) to obtain a Fulcio certificate and Rekor inclusion proof.
        The resulting Sigstore bundle v0.3 is persisted to disk alongside
        capsule metadata.
        """
        require_types(body, strings=("capsule_id",))
        capsule_id = str(body.get("capsule_id") or "").strip()
        if not capsule_id:
            raise HTTPException(status_code=422, detail="capsule_id is required")
        # Joined into <home>/<bundle dir>/<capsule_id>.bundle.json: one segment only.
        capsule_id = _require_path_segment(capsule_id, "capsule_id")
        try:
            from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
                AirGappedError,
                NoAmbientCredentialError,
                SigstoreBundleStore,
                SigstoreSigner,
            )
        except ImportError:
            raise HTTPException(
                status_code=501,
                detail=(
                    "novafabric[sigstore] not installed; "
                    "run: pip install novafabric[sigstore]"
                ),
            )

        # The capsule's own manifest, never caller-supplied bytes: what is signed
        # must be bound to the capsule, and verify must read the same thing
        # (review serve-12).
        if body.get("manifest_json") is not None:
            raise HTTPException(
                status_code=422,
                detail="manifest_json is not accepted: the route signs the capsule's own "
                "manifest (manifest.json, capsule.json or capsule.yaml)",
            )
        from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
            sigstore_signing_payload,
        )

        cdir = await off_loop.in_thread(_resolve_capsule, capsule_id, capsule_dir)
        payload = sigstore_signing_payload(cdir)
        if payload is None:
            raise HTTPException(status_code=422, detail="the capsule has no manifest to sign")
        signed_file, artifact_bytes = payload

        # Refused, as the export routes refuse: a public log entry for a capsule
        # its own seal contradicts could not be taken back.
        from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
            CapsuleSealInvalidError,
            seal_is_valid_or_refuse,
        )

        try:
            await asyncio.to_thread(seal_is_valid_or_refuse, cdir)
        except CapsuleSealInvalidError as exc:
            raise HTTPException(
                status_code=409,
                detail=_seal_refusal_text(exc, "Sigstore signing", outcome="signed"),
            ) from exc

        home = _nf_paths.nova_home()
        signer = SigstoreSigner()

        def sign_and_store() -> tuple[dict[str, Any], Path]:
            # One piece of work: a signature that arrives after the time limit is
            # already in Rekor, so its bundle is still kept.
            signed = signer.sign_artifact(artifact_bytes, interactive=False)
            return signed, SigstoreBundleStore.store_bundle(capsule_id, signed, home)

        nonlocal sigstore_signing, sigstore_signing_capsule
        # In progress until the thread ends, a request that got a 504 included.
        if sigstore_signing is not None and not sigstore_signing.done():
            if sigstore_signing_capsule == cdir.resolve():
                raise HTTPException(
                    status_code=409,
                    detail="Not signed: a signing of this capsule is still in progress on "
                    "this server, and another would add a second public Rekor entry. "
                    "Check the capsule's seal status when it has ended.",
                )
            raise HTTPException(
                status_code=503,
                detail="Not signed: another Sigstore signing is still running on this "
                "server. Try again when it has ended.",
            )
        sigstore_signing = asyncio.get_running_loop().run_in_executor(
            sigstore_signers, sign_and_store
        )
        sigstore_signing_capsule = cdir.resolve()
        sigstore_signing.add_done_callback(_log_sigstore_failure)
        try:
            # Shielded: the thread cannot be stopped, and stays the one in progress.
            bundle, bundle_path = await asyncio.wait_for(
                asyncio.shield(sigstore_signing), timeout=SIGSTORE_SIGN_TIMEOUT_S
            )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"Signing did not finish within {SIGSTORE_SIGN_TIMEOUT_S:g} seconds. "
                "Signing may still complete: the bundle is then stored and Rekor holds a "
                "public entry. Check the capsule's seal status before retrying: "
                f"`{_sigstore_verify_command(capsule_id)}`.",
            ) from exc
        except AirGappedError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except NoAmbientCredentialError as exc:
            command = nova_command(
                "nova seal sign", gap("capsule_dir", f"/{signed_file}"),
                options=[("--backend", "sigstore"), ("--capsule-id", capsule_id)],
            )
            raise HTTPException(
                status_code=503,
                detail="This server has no ambient OIDC credential (a CI or workload identity), "
                "so nothing was signed. It never starts a browser sign-in. Sign from the "
                f"command line, which does: `{command}`",
            ) from exc
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail="novafabric[sigstore] not installed; "
                "run: pip install novafabric[sigstore]",
            ) from exc
        except RuntimeError as exc:
            # Sigstore client text can carry identity-provider URLs and token errors.
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="Sigstore signing")
            ) from exc

        from novafabric.trust.trust_flags import capsule_trust_flags  # noqa: PLC0415

        flags = await asyncio.to_thread(capsule_trust_flags, cdir)

        log_index: int | None = None
        try:
            tlog_entries = bundle.get("verificationMaterial", {}).get("tlogEntries", [])
            if tlog_entries:
                raw_idx = tlog_entries[0].get("logIndex")
                if raw_idx is not None:
                    log_index = int(raw_idx)
        except Exception:
            pass

        identity: str | None = None
        try:
            cert_b64 = (
                bundle.get("verificationMaterial", {})
                .get("certificate", {})
                .get("rawBytes")
            )
            if cert_b64:
                import base64  # noqa: PLC0415

                from cryptography.x509 import load_der_x509_certificate  # noqa: PLC0415

                cert = load_der_x509_certificate(base64.b64decode(cert_b64))
                for ext in cert.extensions:
                    val = ext.value
                    if hasattr(val, "value") and "@" in str(val.value):
                        identity = str(val.value)
                        break
        except Exception:
            pass

        return {
            "ok": True,
            "capsule_id": capsule_id,
            "bundle_path": str(bundle_path),
            "log_index": log_index,
            "identity": identity,
            "signed_file": signed_file,
            **flags.fields(),
            "note": (
                "Sigstore Bundle v0.3 stored; "
                "verify with nova verify --backend sigstore"
            ),
        }

    @app.post("/api/seal/sigstore/verify", dependencies=[Depends(verify_token)])
    async def seal_sigstore_verify_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        """Verify a stored Sigstore bundle for a capsule (ADR-0071).

        Loads the bundle written by ``/api/seal/sigstore/sign`` and verifies it
        against the stored inclusion proof with the cached Sigstore trust root,
        fetching one only if there is none, never with NOVA_CAPTURE_LEVEL=air_gapped;
        with neither it answers 503 and does not judge the signature. Fetch and
        verification run off the event loop, each with a time limit.
        Requires novafabric[sigstore] to be installed.
        """
        require_types(body, strings=("capsule_id",))
        capsule_id = str(body.get("capsule_id") or "").strip()
        if not capsule_id:
            raise HTTPException(status_code=422, detail="capsule_id is required")
        # Joined into <home>/<bundle dir>/<capsule_id>.bundle.json: one segment only.
        capsule_id = _require_path_segment(capsule_id, "capsule_id")
        try:
            from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
                SigstoreBundleStore,
                SigstoreSigner,
            )
        except ImportError:
            raise HTTPException(
                status_code=501,
                detail=(
                    "novafabric[sigstore] not installed; "
                    "run: pip install novafabric[sigstore]"
                ),
            )

        from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
            TrustRootUnavailableError,
            air_gapped,
            air_gapped_reason,
            fetch_trust_root,
            has_cached_trust_root,
        )

        home = _nf_paths.nova_home()
        bundle = SigstoreBundleStore.load_bundle(capsule_id, home)
        if bundle is None:
            return {
                "ok": False,
                "capsule_id": capsule_id,
                "valid": False,
                "identity": None,
                "rekor_log_index": None,
                "error": f"No Sigstore bundle found for capsule_id={capsule_id!r}",
            }

        # The same bytes the sign route signed: the capsule's own manifest.
        from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
            sigstore_signing_payload,
        )

        cdir = await off_loop.in_thread(_resolve_capsule, capsule_id, capsule_dir)
        payload = sigstore_signing_payload(cdir)
        if payload is None:
            return {
                "ok": False, "capsule_id": capsule_id, "valid": False, "identity": None,
                "rekor_log_index": None, "error": "the capsule has no manifest to verify",
            }
        _, artifact_bytes = payload

        signer = SigstoreSigner()
        nonlocal sigstore_fetching, sigstore_verifying
        loop = asyncio.get_running_loop()
        unavailable = HTTPException(
            status_code=503,
            detail="Not verified: this server has no usable cached Sigstore trust root "
            "and could not fetch one, so the signature was not judged. Give it network "
            "access, or run "
            f"`{_sigstore_verify_command(capsule_id)}` "
            "once as the server's user while it is online.",
        )
        fetched = False
        try:
            if not has_cached_trust_root():
                if air_gapped():
                    raise HTTPException(
                        status_code=503,
                        detail="Not verified: trust root unavailable, so the signature was "
                        "not judged. There is no cached one, and this server fetches none: "
                        f"{air_gapped_reason()}.",
                    )
                if sigstore_fetching is None or sigstore_fetching.done():
                    sigstore_fetching = loop.run_in_executor(sigstore_fetchers, fetch_trust_root)
                    sigstore_fetching.add_done_callback(_log_sigstore_failure)
                await asyncio.wait_for(
                    asyncio.shield(sigstore_fetching), timeout=SIGSTORE_VERIFY_TIMEOUT_S
                )
                fetched = True
            # Those who waited for one fetch queue here; others are not queued.
            if not fetched and sigstore_verifying is not None and not sigstore_verifying.done():
                raise HTTPException(
                    status_code=503,
                    detail="Not verified: another Sigstore verification is still running on "
                    "this server. Try again when it has ended.",
                )
            sigstore_verifying = loop.run_in_executor(
                sigstore_verifiers,
                functools.partial(
                    signer.verify_bundle, bundle, artifact_bytes, cached_only=True
                ),
            )
            sigstore_verifying.add_done_callback(_log_sigstore_failure)
            # Shielded: a thread cannot be stopped, and stays the one in progress.
            result = await asyncio.wait_for(
                asyncio.shield(sigstore_verifying), timeout=SIGSTORE_VERIFY_TIMEOUT_S
            )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail="Not verified: Sigstore verification did not finish within "
                f"{SIGSTORE_VERIFY_TIMEOUT_S:g} seconds, so the signature was not judged. "
                "Try again, or run "
                f"`{_sigstore_verify_command(capsule_id)}`.",
            ) from exc
        except TrustRootUnavailableError as exc:
            raise unavailable from exc

        from novafabric.trust.trust_flags import capsule_trust_flags  # noqa: PLC0415

        flags = await asyncio.to_thread(capsule_trust_flags, cdir)
        problems = flags.problems()
        error = result.error
        if result.public_error is not None:
            error = withheld_text(
                error or "no reason given",
                where=f"Sigstore verification of capsule {capsule_id!r}",
                message=result.public_error,
            )
        return {
            "ok": True,
            "capsule_id": capsule_id,
            # As `nova verify`: a good signature over a flagged capsule does not pass.
            "valid": result.valid and not problems,
            "signature_valid": result.valid,
            **flags.fields(),
            "identity": result.identity,
            "rekor_log_index": result.rekor_log_index,
            "error": "; ".join([error] if error else problems) or None,
        }

    @app.post(
        "/api/seal/{capsule_id}/verify",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    @off_loop.whole_handler
    def seal_verify_endpoint(capsule_id: str) -> dict[str, Any]:
        """Run the five-check SoD verifier for a capsule's promote bundles."""
        capsule_id = _require_path_segment(capsule_id, "capsule_id")
        from novafabric.promote.bundle_store import PromoteBundleStore
        from novafabric.promote.policy_store import PolicyStore
        from novafabric.promote.service_data_dir import service_seal_data_dir
        from novafabric.promote.verifier import verify_sod

        data_dir = service_seal_data_dir()
        bundle_store = PromoteBundleStore(
            data_dir, fallback_dirs=_nf_paths.seal_fallback_data_dirs(data_dir)
        )
        policy_store = PolicyStore(_default_policy_db_or_http(), read_only=True)
        try:
            result = verify_sod(
                capsule_id, policy_store, bundle_store,
                capsule_dir=_seal_capsule_dir(capsule_id),
            )
        finally:
            policy_store.close()

        message = result.message
        if result.public_message is not None:
            message = withheld_text(
                result.message,
                where=f"approval check of capsule {capsule_id!r}",
                message=result.public_message,
            )

        check_results: list[dict[str, Any]]
        if result.bypass_used:
            check_results = []  # the five checks did not run
        elif result.passed:
            check_results = [
                {"check": i + 1, "name": name, "passed": True, "message": "ok"}
                for i, name in enumerate(_SEAL_CHECK_NAMES)
            ]
        else:
            failed_idx = _SEAL_EXIT_TO_CHECK.get(result.exit_code, -1)
            check_results = []
            for i, name in enumerate(_SEAL_CHECK_NAMES):
                if i < failed_idx:
                    check_results.append(
                        {"check": i + 1, "name": name, "passed": True, "message": "ok"}
                    )
                elif i == failed_idx:
                    check_results.append(
                        {
                            "check": i + 1,
                            "name": name,
                            "passed": False,
                            "message": message,
                        }
                    )
                else:
                    break

        return {
            "capsule_id": capsule_id,
            "passed": result.passed,
            "exit_code": result.exit_code,
            "message": message,
            # True when an active bypass decided `passed`; no check ran.
            "bypass_used": result.bypass_used,
            "check_results": check_results,
            # cli-b-01: whether the signed capsule digest was recomputed from the capsule.
            "content_checked": result.content_checked,
            # The environment that was signed for (null unless it passed); not checked.
            "target_environment": result.target_environment,
        }

    def _seal_capsule_dir(capsule_id: str) -> Path:
        """The served capsule for *capsule_id*, or a path that does not exist (exit 10)."""
        try:
            return _resolve_capsule(capsule_id, capsule_dir)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return capsule_dir / capsule_id

    @app.post("/api/seal/{capsule_id}/bypass")
    @record_refusal("seal_bypass", about_refusal.seal_bypass, unrecordable="handler")
    async def seal_bypass_endpoint(
        capsule_id: str,
        body: dict[str, Any],
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Create a time-limited SoD bypass, DSSE-signed and permanently logged (ADR-0059).

        Fail closed (review r6): the bypass is stored only after its
        ``seal.bypass.create`` entry is in the hash-chained audit log; if that
        entry cannot be written the route answers 503 and stores nothing; if the
        bundle cannot be stored after the entry was written, a ``seal.bypass.abort``
        entry withdraws it and the route answers 503 (review r8). Each
        attempt that reaches the store is also recorded in the dashboard audit
        log, as the CLI's is in the chained log.
        """
        capsule_id = _require_path_segment(capsule_id, "capsule_id")
        from datetime import UTC, datetime, timedelta

        from cryptography.x509 import NameOID, load_pem_x509_certificate

        from novafabric.promote.bundle_store import PromoteBundleStore
        from novafabric.promote.exceptions import BypassRefusedError, PredicateValidationError
        from novafabric.promote.predicates import (
            BYPASS_PAYLOAD_TYPE,
            UnusableSigningPairError,
            build_bypass_predicate,
            bypass_notification_fields,
            sign_promote_envelope,
            validate_predicate,
        )
        from novafabric.promote.service_data_dir import service_seal_data_dir

        require_types(body, strings=("reason", "key_pem", "cert_pem", "target_env"))
        reason: str = body.get("reason") or ""
        duration_hours: int = _number_field(body, "duration_hours", 24, int)
        key_pem: str = body.get("key_pem") or ""
        cert_pem: str = body.get("cert_pem") or ""
        target_env: str = body.get("target_env", "production")

        if len(reason) < 50:
            raise HTTPException(status_code=422, detail="reason must be at least 50 characters")
        if not (1 <= duration_hours <= 168):
            raise HTTPException(status_code=422, detail="duration_hours must be between 1 and 168")
        if not key_pem.strip():
            raise HTTPException(status_code=422, detail="key_pem is required")
        if not cert_pem.strip():
            raise HTTPException(status_code=422, detail="cert_pem is required")
        max_hours = _policy_bypass_limit()
        if max_hours is not None and duration_hours > max_hours:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"duration_hours is {duration_hours} but the latest promotion policy "
                    f"allows a bypass of at most {max_hours}h"
                ),
            )

        import json as _json
        import tempfile
        from pathlib import Path as _Path

        try:
            cert_obj = load_pem_x509_certificate(cert_pem.strip().encode())
            attrs = cert_obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
            authorized_by = (
                str(attrs[0].value) if attrs else cert_obj.subject.rfc4514_string()
            )
        except ValueError as exc:  # the caller's PEM did not parse
            detail = client_error_text(
                exc, where="seal bypass", message="Failed to parse certificate"
            )
            raise HTTPException(status_code=422, detail=detail) from exc

        now = datetime.now(UTC)
        valid_until = now + timedelta(hours=duration_hours)
        valid_until_str = valid_until.isoformat()
        # Review cli-b-01: the capsule's real content digest, never a hash of its id.
        from novafabric.promote.capsule_digest import (  # noqa: PLC0415
            CapsuleDigestError,
            capsule_content_digest,
        )

        try:
            cdir_digest = await off_loop.in_thread(_resolve_capsule, capsule_id, capsule_dir)
            capsule_digest_hex = await off_loop.one_at_a_time(capsule_content_digest, cdir_digest)
        except CapsuleDigestError as exc:
            detail = client_error_text(
                exc,
                where="seal bypass",
                message="the capsule has no usable capsule.yaml to digest",
                run_id=capsule_id,
            )
            raise HTTPException(status_code=422, detail=detail) from exc

        # Sign the channels put_bypass will deliver to (pending / not_configured);
        # the delivery outcome is audited afterwards (review r6).
        data_dir = service_seal_data_dir()
        bundle_store = PromoteBundleStore(
            data_dir, fallback_dirs=_nf_paths.seal_fallback_data_dirs(data_dir)
        )
        notification = bypass_notification_fields(bundle_store.notification_channels())

        predicate = build_bypass_predicate(
            capsule_id=capsule_id,
            capsule_digest_hex=capsule_digest_hex,
            target_environment=target_env,
            bypass_reason=reason,
            bypass_authorized_by=authorized_by,
            valid_until=valid_until_str,
            notification_sent_to=notification["notification_sent_to"],
            notification_status=notification["notification_status"],
            issued_at=now.isoformat(),
        )

        try:
            validate_predicate("promote_bypass_v1.json", predicate)
        except PredicateValidationError as exc:
            detail = client_error_text(
                exc, where="seal bypass", message="Schema validation error"
            )
            raise HTTPException(status_code=422, detail=detail) from exc

        with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as kf:
            kf.write(key_pem.strip().encode())
            key_path = _Path(kf.name)
        with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as cf:
            cf.write(cert_pem.strip().encode())
            cert_path = _Path(cf.name)
        try:
            payload_bytes = _json.dumps(predicate).encode()
            envelope = sign_promote_envelope(
                payload_bytes, BYPASS_PAYLOAD_TYPE, key_path, cert_path
            )
        except UnusableSigningPairError as exc:
            detail = client_error_text(
                exc, where="seal bypass", message=UnusableSigningPairError.public_message
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=422, detail=client_error_text(exc, where="signing")
            ) from exc
        finally:
            key_path.unlink(missing_ok=True)
            cert_path.unlink(missing_ok=True)

        audit_args: dict[str, Any] = {
            "capsule_id": capsule_id,
            "authorized_by": authorized_by,
            "valid_until": valid_until_str,
            "target_env": target_env,
            "duration_hours": duration_hours,
        }
        cli_equivalent = nova_command(
            "nova seal bypass", capsule_id,
            options=[
                ("--duration", f"{duration_hours}h"),
                ("--key", gap("pem")), ("--cert", gap("pem")), ("--reason", gap("reason")),
            ],
        )
        # Off the event loop: put_bypass notifies synchronously, and a
        # NOVA_BYPASS_NOTIFY_WEBHOOK POST may block for up to its 5 s deadline.
        # Inline, that froze every other request on this server meanwhile.
        try:
            bypass_uuid = await asyncio.to_thread(
                bundle_store.put_bypass,
                capsule_id,
                envelope,
                valid_until_str,
                actor=f"serve:{actor_fp}",
                surface="serve",
                authorized_by=authorized_by,
            )
        except BypassRefusedError as exc:
            # Audit log unwritable or damaged, or the bundle could not be stored (then a
            # seal.bypass.abort entry withdraws the create, review r8). Either way
            # nothing was stored: record the attempt and answer 503.
            _record_bypass_attempt(audit_args, cli_equivalent, actor_fp, error=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from None

        recorded = _record_bypass_attempt(
            {**audit_args, "bypass_uuid": bypass_uuid}, cli_equivalent, actor_fp
        )
        stored = {
            "bypass_uuid": bypass_uuid,
            "capsule_id": capsule_id,
            "authorized_by": authorized_by,
            "valid_until": valid_until_str,
            "target_env": target_env,
            "notification_status": notification["notification_status"],
            "notification_sent_to": notification["notification_sent_to"],
        }
        return stored if recorded else unrecorded(stored)

    def _record_bypass_attempt(
        args: dict[str, Any], cli_equivalent: str, actor_fp: str, error: str | None = None
    ) -> bool:
        """Dashboard-audit one bypass attempt; False when the record was not written.

        The chained ``seal.bypass.create`` entry (written by ``put_bypass``, fail
        closed) is the control; this record is the dashboard's own trail.
        """
        return write_record(
            action="seal_bypass",
            args=args,
            cli_equivalent=cli_equivalent,
            actor_token_fp=actor_fp,
            result="error" if error else "ok",
            error=error,
        )

    @app.get("/api/seal/log/verify", dependencies=[Depends(verify_token)])
    async def seal_log_verify_endpoint(
        capsule_id: str | None = Query(default=None, max_length=256),
    ) -> dict[str, Any]:
        """Verify internal consistency of the local Merkle log (ADR-0041).

        Recomputes all leaf hashes and checks the stored root hash against the
        recomputed root. Returns consistent=true when the log is intact.

        The log is the one capture seals into (``NOVAFABRIC_SEAL_DB_PATH``, then
        ``merkle_db`` in novaseal.yaml, then ``$NOVAFABRIC_HOME/novaseal-merkle.db``)
        and is opened read-only: verification creates, migrates and writes nothing
        (ADR-0297 S2). A cleanly closed log is opened ``immutable=1``, so not even
        SQLite's ``-wal``/``-shm`` side files appear; while a writer holds them, the
        open uses normal locking and adds no file (review r8). 404 when no log
        exists there; 501 when it is a Postgres log (verify that with ``nova seal
        log verify``; the DSN is shown without its password); 422 when the file is
        not a NovaSeal log.

        ``capsule_included`` (with ``capsule_id``): whether a seal entry's
        ``capsule_id`` equals the given value exactly — never a pattern match. ``null``
        when no entry that can be read does and one cannot be read: it may be that one.
        """
        return await asyncio.to_thread(_verify_seal_log_read_only, capsule_id)

    def _verify_seal_log_read_only(capsule_id: str | None) -> dict[str, Any]:
        """The seal-log verify route's work, off the event loop (it reads every leaf)."""
        from novafabric.trust.novaseal.config import (  # noqa: PLC0415
            SealConfigError,
            resolve_merkle_db_uri,
        )
        from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
            MerkleLocationError,
            is_postgres_dsn,
            redact_location,
        )
        from novafabric.trust.novaseal.merkle import (  # noqa: PLC0415
            MerkleError,
            UnreadableEntryError,
            open_existing_merkle_log,
        )

        try:
            location = resolve_merkle_db_uri()
        except (SealConfigError, MerkleLocationError) as exc:
            detail = client_error_text(
                exc,
                where="seal log check",
                message="NovaSeal log location is not usable; check the seal configuration",
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        if is_postgres_dsn(location):
            raise HTTPException(
                status_code=501,
                detail=(
                    f"The NovaSeal Merkle log is a Postgres database "
                    f"({redact_location(location)}); this route verifies a local SQLite "
                    "log read-only. Run `nova seal log verify` against it instead."
                ),
            )
        try:
            log = open_existing_merkle_log(location, read_only=True)
        except (MerkleError, sqlite3.DatabaseError) as exc:
            raise HTTPException(
                status_code=422, detail=withheld_text(
                    f"{location} is not a readable NovaSeal Merkle log: {exc}",
                    where="reading the NovaSeal Merkle log",
                )
            ) from exc
        if log is None:
            # Where the server looked is its own business: the log has it.
            logger.warning(
                "seal_log_verify_no_log", extra={"location": redact_location(location)}
            )
            raise HTTPException(
                status_code=404,
                detail=(
                    "No NovaSeal Merkle log at the configured location; nothing to verify "
                    "(verification creates no log)."
                ),
            )
        try:
            result = log.verify_consistency()
            included: bool | None = None
            if capsule_id:
                try:
                    included = log.has_entry_for_capsule_id(capsule_id)
                except UnreadableEntryError as exc:
                    logger.warning("seal_log_verify_unreadable_entry", extra={"reason": str(exc)})
        except sqlite3.DatabaseError as exc:
            raise HTTPException(
                status_code=422, detail=withheld_text(
                    f"{location} is not a readable NovaSeal Merkle log: {exc}",
                    where="reading the NovaSeal Merkle log",
                )
            ) from exc
        finally:
            log.close()

        response: dict[str, Any] = {
            "consistent": result.consistent,
            "entry_count": result.leaf_count,
            "message": "log is consistent" if result.consistent else (
                f"{len(result.errors)} error(s) found"
            ),
        }
        if capsule_id:
            response["capsule_included"] = included
        if result.errors:
            response["errors"] = result.errors
        return response

    # ---------- DB-KG-1: Capsule Knowledge Graph routes (v0.18.0) ----------

    def _kg_db_path() -> Path:
        return _server_kg_path(capsule_dir)

    def _kg_ingest_tracker_path() -> Path:
        return _kg_db_path().parent / "ingest_tracker.db"

    # ---- KG auto-ingest: SQLite-backed tracking of already-ingested dirs ----
    # Keyed by the resolved string path of the capsule directory.
    # IngestTracker persists across serve restarts so idempotent re-ingest is
    # only triggered for directories not yet seen (rather than all on every boot).
    from novafabric.kg.ingest_tracker import IngestTracker as _IngestTracker  # noqa: PLC0415

    _kg_ingest_tracker: _IngestTracker | None = None

    def _get_kg_ingest_tracker() -> _IngestTracker:
        nonlocal _kg_ingest_tracker
        if _kg_ingest_tracker is None:
            _kg_ingest_tracker = _IngestTracker(_kg_ingest_tracker_path())
        return _kg_ingest_tracker

    # ---- TTL cache for /api/kg/topology ----
    # Avoids hammering KuzuDB with repeated graph serialisation queries from the
    # dashboard on every panel mount.  30-second TTL matches the stats cache.
    _topology_cache_data: dict[str, Any] | None = None
    _topology_cache_at: float | None = None
    _TOPOLOGY_CACHE_TTL = 30.0  # seconds

    # Kuzu is a native library: a damaged store ends the process that opens it.
    # The server never does; every operation runs in a worker process.
    from novafabric.kg.isolated import (  # noqa: PLC0415
        IsolatedGraphQuery,
        IsolatedKG,
        KGBusyError,
        KGCapsuleError,
        KGOpError,
        KGUnavailableError,
    )

    _kg = IsolatedKG()
    app.state.kg_worker = _kg
    # Temporary graphs (attack path, blast radius): their failures do not pause _kg.
    _spkg = IsolatedGraphQuery()
    app.state.spkg_worker = _spkg
    #: Capsules per worker process, so requests get a turn during a long ingest.
    _KG_INGEST_BATCH = 200
    #: Capsules left out of the graph that one answer names; it always counts them all.
    _KG_LEFT_OUT_SHOWN = 100

    async def _kg_call(op: str, args: dict[str, Any] | None = None) -> Any:
        return await asyncio.get_running_loop().run_in_executor(
            graph_reads, _kg.call, _kg_db_path(), op, args
        )

    async def _kg_unavailable(_request: Request, exc: Exception) -> JSONResponse:
        # Both texts are written by the gateway; neither quotes an exception.
        return JSONResponse(status_code=503, content={"detail": f"KG unavailable: {exc}"})

    app.add_exception_handler(KGUnavailableError, _kg_unavailable)
    app.add_exception_handler(KGBusyError, _kg_unavailable)

    def _kg_leave_out(tracker: Any, cdir: Path, reason: str) -> None:
        """Record and name a capsule whose ingest ended the worker: it is not tried again."""
        tracker.leave_out(str(cdir.resolve()), reason)
        logger.warning(
            "KG ingest: %s is left out of the graph: %s while ingesting it. The other "
            "capsules are not affected. To try it again, run `%s`, "
            "which has no memory or time limit.",
            cdir.name, reason,
            nova_command("nova kg ingest", cdir, options=[("--path", _kg_db_path())]),
        )

    def _kg_left_out_fields() -> dict[str, Any]:
        """The capsules missing from the graph for that reason; empty when there are none."""
        from novafabric.kg.ingest_tracker import read_left_out  # noqa: PLC0415

        rows = read_left_out(_kg_db_path())
        if not rows:
            return {}
        return {
            "left_out_count": len(rows),
            "left_out": [
                {"capsule": Path(r.capsule_path).name, "reason": r.reason, "since": r.since}
                for r in rows[:_KG_LEFT_OUT_SHOWN]
            ],
        }

    async def _kg_ingest_dirs(
        dirs: list[Path],
        tracker: Any,
        outcomes: list[tuple[Path, dict[str, Any]]],
    ) -> bool:
        """Ingest *dirs* in batches, appending one ``(dir, item)`` to *outcomes* each.

        Returns False when the worker was told to stop before the end.

        A batch is marked in *tracker* only after its worker closed the store
        cleanly, or a new one could write to it. A failed batch raises with the earlier
        outcomes kept. A capsule that ended its worker is left out, and the rest goes on.
        """
        pending = dirs
        while True:
            batch = {str(d): d for d in pending[:_KG_INGEST_BATCH]}
            # The worker opens each by name: it is told which directory was meant.
            pins = {key: held_identity(d) for key, d in batch.items()}
            keys = {key: str(d.resolve()) for key, d in batch.items()}
            reply = await _kg_call("ingest", {"dirs": list(batch), "pins": pins})
            for item in reply["items"]:
                cdir = batch[item["dir"]]
                if item.get("left_out"):
                    _kg_leave_out(tracker, cdir, item["error"])
                elif "error" not in item:
                    tracker.mark(keys[item["dir"]])
                    if item["result"]["tampered"]:
                        # Ingested as unverified (like an unsealed capsule) but not
                        # silently: the seal exists and fails, which is evidence the
                        # capsule was edited.
                        logger.warning(
                            "KG ingest: the .seal of %s failed seal verification, does "
                            "not cover its event streams (a stream edited or added after "
                            "sealing, a seal made before evidence digests, or a damaged "
                            "seal) or was removed (reason: %s); ingested as unverified",
                            cdir.name,
                            item["result"]["seal_reason"],
                        )
                outcomes.append((cdir, item))
            if reply["stopped"]:
                return False
            # A worker can answer for fewer capsules, to free its memory: a new one goes on.
            pending = pending[len(reply["items"]) or len(batch):]
            if not pending:
                return True

    def _log_kg_outcomes(outcomes: list[tuple[Path, dict[str, Any]]]) -> None:
        for cdir, item in outcomes:
            if item.get("left_out"):
                continue  # logged when it happened
            if "error" in item:
                logger.warning(
                    "KG auto-ingest: failed to ingest %s — %s", cdir.name, item["error"]
                )
            elif item["result"]["ingested"] > 0 or item["result"]["written"] > 0:
                logger.info(
                    "KG auto-ingest: %s — ingested=%d skipped=%d written=%d",
                    cdir.name,
                    item["result"]["ingested"],
                    item["result"]["skipped"],
                    item["result"]["written"],
                )

    async def _kg_auto_ingest_batch(dirs: list[Path], tracker: Any) -> bool:
        """Ingest the new ones of *dirs*; False when the worker was told to stop."""
        from novafabric.kg.capsule_ingest import files_read_whole  # noqa: PLC0415

        pending = await asyncio.to_thread(
            lambda: [
                d for d in dirs
                if not tracker.contains(p := str(d.resolve())) and not tracker.is_left_out(p)
            ]
        )
        # The limits of a request that no proxy forwarded: none on a local server.
        bounds = read_bounds(diff_configured, shared=diff_shared, headers={})
        outcomes: list[tuple[Path, dict[str, Any]]] = []
        readable: list[Path] = []
        try:
            for cdir in pending:
                try:
                    await _hold_files_to_bounds(
                        cdir, bounds, functools.partial(files_read_whole, cdir)
                    )
                    readable.append(cdir)
                except HTTPException as exc:
                    outcomes.append((cdir, {"error": exc.detail}))
            return not readable or await _kg_ingest_dirs(readable, tracker, outcomes)
        finally:
            _log_kg_outcomes(outcomes)

    async def _kg_auto_ingest_loop() -> None:
        """Background asyncio task: auto-ingest new capsules into the KG.

        Behaviour:
        - Runs only when the KG store file exists (schema must have been
          initialised first via ``nova kg init`` or the /api/kg/init endpoint).
        - Scans *capsule_dir* for all capsule directories on each tick, off the event
          loop, and handles them ``_KG_INGEST_BATCH`` at a time: only their paths are
          held for the whole tick, never the results of a backlog.
        - A capsule over a read limit (ADR-0339) is a failed ingest, as it is for
          POST /api/kg/ingest.
        - Skips directories already tracked in the SQLite IngestTracker (persists
          across serve restarts — see IngestTracker in kg/ingest_tracker.py).
        - Each failed ingest is logged as a warning; it does not stop other
          capsules from being processed.
        - Ingests in a worker process. If that dies, or the store cannot be
          opened, the knowledge graph is disabled and the server keeps serving.
        - Poll interval controlled by NOVA_KG_INGEST_INTERVAL env var (default 60s).
        - Uses asyncio.sleep so the event loop is never blocked.
        """
        interval_seconds = _kg_ingest_interval()  # once: a bad value is logged once
        while True:
            await asyncio.sleep(interval_seconds)
            if _kg.disabled_reason is not None or not _kg_db_path().exists():
                # Disabled (already logged) or not yet initialised.
                continue
            try:
                tracker = _get_kg_ingest_tracker()
                dirs = await asyncio.to_thread(discover_capsule_dirs, capsule_dir)
                for start in range(0, len(dirs), _KG_INGEST_BATCH):
                    batch = dirs[start : start + _KG_INGEST_BATCH]
                    if not await _kg_auto_ingest_batch(batch, tracker):
                        break
            except ImportError:
                continue  # kuzu not installed — task becomes a quiet no-op
            except KGUnavailableError:
                pass  # logged once by the worker gateway
            except KGBusyError as exc:
                logger.debug("KG auto-ingest: skipped this tick: %s", exc)
            except Exception as exc:  # noqa: BLE001
                logger.warning("KG auto-ingest tick error: %s", exc)

    @app.get("/api/kg/status", dependencies=[Depends(verify_token)])
    async def kg_status_endpoint(request: Request) -> dict[str, Any]:
        """Return Capsule KG store health + entity counts (DB-KG-1, ADR-0067)."""
        path = _kg_db_path()
        if not path.exists():
            return {
                "store": "kuzu",
                "store_health": "not_initialised",
                "db_path": shown_path(path, full=full_paths(request)),
                "edge_count": 0,
                "note": _kg_init_note(path, full=full_paths(request)),
            }
        try:
            public = _kg_status_public(await _kg_call("status"))
            return {**_shown_db_path(public, full=full_paths(request)), **_kg_left_out_fields()}
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=(
                    "Capsule KG not available: install with "
                    "`pip install 'novafabric[scale-kg]'`. "
                    + client_error_text(exc, where="GET /api/kg/status")
                ),
            ) from exc

    @app.get("/api/kg/agents/{agent_id}/edges", dependencies=[Depends(verify_token)])
    async def kg_agent_edges_endpoint(agent_id: str) -> dict[str, Any]:
        """Return models, tools, and MCP servers called by an agent (DB-KG-1)."""
        if not _kg_db_path().exists():
            return {"agent_id": agent_id, "models": [], "tools": [], "mcp_servers": []}
        try:
            edges = await _kg_call(
                "agent_edges", {"agent_id": agent_id, "limit": _reports.MAX_REPORT_ROWS}
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/kg/agents/{agent_id}/edges"),
            ) from exc
        return {"agent_id": agent_id, **edges}

    # ---------- DB-CAP-1: Capture-level policy routes (v0.18.0) ----------

    @app.get(
        "/api/policy/capture-level",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(401, 403),
    )
    async def capture_level_get_endpoint() -> dict[str, Any]:
        """Return the current capture level, each tier's field allowlist, and
        whether selecting the tier changes capture today (DB-CAP-1, cap-004).

        ``tiers`` is the *designed* per-field allowlist; no capture path applies it
        (``allowlist_enforced: false``). ``enforcement[level].enforced`` says whether
        choosing that level changes what capture records — today only ``forensic``
        and ``air_gapped`` do (ADR-0066 Amendment 1).
        """
        try:
            from novafabric.policies.capture_level import (
                ALLOWLIST_ENFORCED,
                CAPTURE_LEVEL_ALLOWLIST,
                CaptureLevel,
                CaptureLevelPolicy,
                level_enforcement,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/policy/capture-level"),
            ) from exc
        policy = CaptureLevelPolicy.from_env()
        tiers = {
            level.value: sorted(CAPTURE_LEVEL_ALLOWLIST[level]) or ["(all fields)"]
            for level in CaptureLevel
        }
        return {
            "current_level": policy.level.value,
            "env_var": "NOVA_CAPTURE_LEVEL",
            "tiers": tiers,
            "allowlist_enforced": ALLOWLIST_ENFORCED,
            "enforcement": level_enforcement(),
            "note": (
                "Capture level is read at process start from NOVA_CAPTURE_LEVEL; "
                "restart required to change. The per-tier field allowlist in "
                "`tiers` is not applied by any capture path: minimal and standard "
                "do not reduce what is captured, and wire-level model calls store "
                "full prompts and responses at every level. Only forensic and "
                "air_gapped change behaviour (they also keep payloads); see "
                "`enforcement`."
            ),
        }

    @app.post(
        "/api/policy/capture-level",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(400, 401, 403, 413, 422),
    )
    async def capture_level_set_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        """Validate a capture-level value and return restart instructions (DB-CAP-1)."""
        try:
            from novafabric.policies.capture_level import CaptureLevel
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/policy/capture-level"),
            ) from exc
        level = body.get("level")
        if not isinstance(level, str):
            raise HTTPException(status_code=422, detail="body must include {level: str}")
        try:
            CaptureLevel(level)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"unknown level {level!r}; valid: {[lvl.value for lvl in CaptureLevel]}",
            ) from exc
        return {
            "ok": True,
            "level": level,
            "instruction": (
                f"Set NOVA_CAPTURE_LEVEL={level} in the server env and restart "
                "`nova serve`."
            ),
            "note": (
                "Server-side state is not mutated; this matches "
                "`nova policy capture-level set` CLI semantics."
            ),
        }

    # ---------- DB-ERA-1: GDPR erasure routes (real execution per ADR-0210) ----------
    # v0.18.0 shipped these as silent no-op stubs (always-PENDING / always-[]).
    # ADR-0210 P1 wires them to the real ADR-0069 crypto-shred machinery via a
    # persisted queue in $NOVAFABRIC_HOME/erasure.db. Experimental.

    def _cap003_enabled() -> bool:
        # Default false — cap-003's own OQ-01 (BLAKE3-hash-as-erasure) awaits EU-GDPR
        # legal-counsel review (SCALE-ADR-003, mandatory safety gate). ADR-0069's
        # "OQ-01 resolved" citation is for the unrelated cap-001 DEK-crypto-shredding
        # capability. Corrected 2026-07-30 — previously defaulted true on that
        # mis-citation.
        return os.environ.get("NOVA_CAP003_ENABLED", "false").lower() == "true"

    def _crypto_shred_unavailable() -> str | None:
        """Why ADR-0069 crypto-shredding cannot run here, or ``None`` if it can.

        Crypto-shredding (cap-001) and the dual-object split (cap-003) are
        **separate capabilities**. This route destroys a subject's DEK through
        ``DEKStore.erase_subject`` — the same call as ``nova pii erase``, which
        has never consulted ``NOVA_CAP003_ENABLED`` — so its gate is the DEK
        store's own prerequisite (the module and its imports), not cap-003's
        legal-review flag. Gating it on cap-003 (ADR-0210 D6 as first written)
        made the REST surface refuse an erasure the CLI performs, on a flag
        whose default is pinned to false.
        """
        try:
            import novafabric.pii.dek.store  # noqa: F401, PLC0415
        except ImportError as exc:
            return client_error_text(
                exc, where="importing the DEK store (novafabric.pii.dek.store)"
            )
        return None

    def _shown_erasure(value: Any, request: Request) -> Any:
        """An answer with an erasure receipt: server paths in full to ``admin`` only."""
        from novafabric._paths import default_capsule_dir, nova_home  # noqa: PLC0415

        if full_paths(request):
            return value
        # Where the capsules, the keys and the hold ledgers are: what a receipt can name.
        roots = [
            *hold_locations, *hold_locations.stores(), capsule_dir, default_capsule_dir(),
            nova_home(),
        ]
        return shown_erasure(value, roots, full=False)

    @app.post("/api/compliance/erasure/request")
    @record_refusal("erasure_request", about_refusal.erasure, confirmed=True)
    @_off_the_loop
    def erasure_request_endpoint(
        request: Request,
        body: ErasureRequestBody = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> Any:
        """Execute a GDPR Art.17 erasure request via DEK crypto-shredding (ADR-0210).

        Persists a PENDING row in $NOVAFABRIC_HOME/erasure.db *before* execution,
        then executes synchronously through the same code path as `nova pii erase`
        (DEKStore.erase_subject) and returns the terminal state with a receipt +
        receipt_sha256. Safe-mutations gated: requires `confirmed: true`.
        A duplicate POST while a request is PENDING re-attaches to it (idempotency
        + crash recovery, ADR-0210 D4). Experimental.
        """
        from novafabric._paths import nova_home
        from novafabric.audit import AuditEventType, AuditLog
        from novafabric.pii import erasure_queue as eq

        if not body.confirmed:
            raise HTTPException(
                status_code=400,
                detail="confirmation required (set confirmed=true)",
            )
        require_utf8(
            subject_id=body.subject_id, reason=body.reason, capsule_ids=body.capsule_ids
        )
        unavailable = _crypto_shred_unavailable()
        if unavailable is not None:
            # Fail-closed (ADR-0210 D6): an unavailable compliance surface is a
            # structured 409, never a success envelope. The gate is crypto-
            # shredding's own prerequisite — not cap-003 (see the helper).
            return JSONResponse(
                status_code=409,
                content={
                    "error": "crypto_shred_unavailable",
                    "crypto_shred_available": False,
                    "reason": unavailable,
                },
            )
        if not body.subject_id.strip():
            raise HTTPException(
                status_code=422,
                detail="subject_id must be a non-empty string",
            )

        home = nova_home()
        queue = eq.open_erasure_queue(home)
        try:
            record = queue.find_pending(body.subject_id)
            reattached = record is not None
            if record is None:
                capsule_ids = body.capsule_ids
                if capsule_ids is None:
                    # Manifest scan by subject HMAC — CLI parity; none without
                    # NOVA_PII_PEPPER. Clients SHOULD pass explicit capsule_ids
                    # (see spec rest-erasure-v0).
                    from novafabric.cli.pii_erase import (
                        _find_capsule_ids_for_subject,
                    )

                    capsule_ids = (
                        _find_capsule_ids_for_subject(body.subject_id, capsule_dir) or []
                    )
                record = queue.create_request(
                    subject_id=body.subject_id,
                    capsule_ids=capsule_ids,
                    reason=body.reason,
                    requested_by=actor_fp,
                )
            from novafabric.pii.erasure_audit import (  # noqa: PLC0415
                NoteErasure,
                drop_erasure_note,
                settle_erasure_notes,
            )

            settle_erasure_notes(home)  # those that an earlier erasure left
            noted = NoteErasure(
                actor=f"dashboard:{actor_fp}", via="POST /api/compliance/erasure/request"
            )
            record = eq.execute_request(
                queue,
                record,
                home=home,
                hold_roots=hold_locations,
                noted=noted,  # until the entry below is written, the note in dek.db stays
            )
        finally:
            queue.close()

        # Keyed reference, never a bare hash of the subject (compliance-privacy-15).
        from novafabric.pii.erasure_audit import subject_audit_ref  # noqa: PLC0415

        subject_ref = subject_audit_ref(body.subject_id)
        # Keys that stay, and may be further keys of this subject.
        unreadable_keys = (record.receipt or {}).get("unreadable_keys")
        more = {"unreadable_keys": unreadable_keys} if unreadable_keys else {}
        if eq.key_text_may_remain(record):
            more["key_text_may_remain"] = True
        if copies := eq.key_copies_may_remain(record):
            more["key_copies_may_remain"] = copies
        audit.append(
            action="erasure_request",
            args={
                "subject_ref": subject_ref,
                "request_id": record.request_id,
                "state": record.state,
            },
            cli_equivalent="nova pii erase <subject>",
            actor_token_fp=actor_fp,
            result="ok" if record.state != eq.STATE_FAILED else "error",
            error=record.error_class,
        )
        try:
            AuditLog(eq.erasure_audit_log_path()).append(
                event_type=AuditEventType.ERASURE_REQUEST,
                actor=f"dashboard:{actor_fp}",
                resource_id=record.request_id,
                details={
                    "request_id": record.request_id,
                    "subject_ref": subject_ref,
                    "state": record.state,
                    "receipt_sha256": record.receipt_sha256,
                    "error_class": record.error_class,
                    # The destroyed key's fingerprint, never the subject: a restore
                    # re-destroys a key a backup brings back (ADR-0181 D4).
                    **(
                        {
                            name: record.receipt[name]
                            for name in ("dek_fingerprint", "other_dek_fingerprints")
                            if record.receipt.get(name)
                        }
                        if record.state == eq.STATE_COMPLETED
                        and isinstance(record.receipt, dict)
                        else {}
                    ),
                    # Which note this entry settles.
                    **(
                        {"record_id": noted.record_id}
                        if record.state == eq.STATE_COMPLETED and noted.record_id
                        else {}
                    ),
                    **more,
                },
            )
        except Exception as exc:  # noqa: BLE001 — the erasure already happened;
            # the queue row and the note in dek.db are the record. Never 500 after a real erase.
            logger.warning("erasure audit-log append failed (non-fatal): %s", exc)
        else:
            if record.state == eq.STATE_COMPLETED:
                drop_erasure_note(home, noted.record_id)
        view = _shown_erasure(record.api_view(), request)
        if record.state == eq.STATE_HELD:
            # GDPR Art.17(3)(e): a legal hold keeps the DEK. Not a success and not
            # a machinery failure -- a refusal the caller can retry after release.
            return JSONResponse(
                status_code=409,
                content=_shown_erasure(
                    {
                        "ok": False,
                        "error": "legal_hold_active",
                        "erased": False,
                        "detail": (
                            f"erasure request {record.request_id} HELD: "
                            + str((record.receipt or {}).get("reason", "active legal hold"))
                        ),
                        "cap003_enabled": _cap003_enabled(),
                        "crypto_shred_available": True,
                        "reattached": reattached,
                        "request": view,
                    },
                    request,
                ),
            )
        if record.state == eq.STATE_FAILED:
            # A GDPR erasure that did not happen must never read as success.
            # Unknown subject -> 404 (nothing to erase); a stored record that cannot
            # be read -> 422, as everywhere; any other failure of the shredding
            # machinery -> 500. The row is persisted either way
            # and the FAILED view rides along. ``detail`` is the string the
            # dashboard client surfaces.
            reason = view.get("error_detail") or "no detail recorded"
            return JSONResponse(
                status_code={
                    "subject_not_found": 404, StoredRecordError.__name__: 422,
                    "row_copies_unchecked": 422,
                }.get(record.error_class or "", 500),
                content=_shown_erasure(
                    {
                        "ok": False,
                        "error": "erasure_failed",
                        "erased": False,
                        "detail": (
                            f"erasure request {record.request_id} FAILED "
                            f"({record.error_class}): {reason}"
                        ),
                        "cap003_enabled": _cap003_enabled(),
                        "crypto_shred_available": True,
                        "reattached": reattached,
                        "request": view,
                    },
                    request,
                ),
            )
        left: list[str] = []
        if record.state == eq.STATE_COMPLETED:
            from novafabric.retention.derived import not_erased  # noqa: PLC0415

            left = not_erased()
        return {
            "ok": True,
            # Destroying the key removes nothing from these stores.
            **({"not_erased": left} if left else {}),
            **more,
            # True only when the DEK was actually destroyed (or already was).
            # DEFERRED (retention window) is accepted but erases nothing yet.
            "erased": record.state == eq.STATE_COMPLETED,
            # Informational: cap-003 (dual-object split) is a separate capability
            # and does not gate this crypto-shred erasure.
            "cap003_enabled": _cap003_enabled(),
            "crypto_shred_available": True,
            "reattached": reattached,
            "request": view,
        }

    @app.get(
        "/api/compliance/erasure/status",
        dependencies=[Depends(verify_token)],
    )
    async def erasure_status_endpoint(
        request: Request,
        subject_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        """List persisted GDPR erasure requests from erasure.db (ADR-0210, read-only).

        A request that cannot be read is listed in the state `UNKNOWN`: it may be in any
        state, and `unreadable` counts all of them. With `subject_id`, each one that may be
        of that subject is among them.
        """
        from novafabric.pii import erasure_queue as eq

        def _read() -> dict[str, Any]:
            db_path = eq.erasure_db_path()
            if not db_path.exists():
                # Honest empty: the queue has never been created. Never a 500.
                return {
                    "cap003_enabled": _cap003_enabled(),
                    "crypto_shred_available": _crypto_shred_unavailable() is None,
                    "requests": [],
                    "unreadable": 0,
                }
            queue = eq.ErasureQueue(db_path)
            try:
                listing = queue.listing(subject_id=subject_id, limit=limit)
            finally:
                queue.close()
            left: list[str] = []
            if any(r.state == eq.STATE_COMPLETED for r in listing.requests):
                from novafabric.retention.derived import not_erased  # noqa: PLC0415

                left = not_erased()
            return {
                "cap003_enabled": _cap003_enabled(),
                "crypto_shred_available": _crypto_shred_unavailable() is None,
                "requests": [
                    _shown_erasure(
                        shown_erasure_row(
                            r.api_view(), r.subject_id, full=full_paths(request)
                        ),
                        request,
                    )
                    for r in listing.requests
                ],
                "unreadable": listing.unreadable,
                **({"not_erased": left} if left else {}),
            }

        # Off the loop: every row is read and hashed, whatever the limit, to count the
        # damaged ones.
        return await asyncio.to_thread(_read)

    # ---------- DB-STG-1: Storage operations routes (v0.18.0) ----------

    @app.get(
        "/api/storage/validate",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(403),
    )
    async def storage_validate_endpoint(
        request: Request,
        endpoint: str | None = Query(default=None),
        bucket: str = Query(default="nova-capsules"),
    ) -> dict[str, Any]:
        """Validate S3 backend supports Object Lock COMPLIANCE (DB-STG-1, cap-009)."""
        try:
            from novafabric.storage.nova_object_store import (
                NovaObjectStore,
                ObjectLockNotSupportedError,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/storage/validate"),
            ) from exc
        configured = os.environ.get("NOVA_S3_ENDPOINT_URL")
        if endpoint is not None and endpoint != configured:
            # The client is built with the server's S3 credentials: a caller-chosen
            # host would receive their SigV4 Authorization header (review serve-13).
            return {
                "ok": False,
                "endpoint": endpoint,
                "bucket": bucket,
                "error": "only the configured S3 endpoint (NOVA_S3_ENDPOINT_URL) can be "
                "validated; the server's credentials are never sent to another host",
                "error_class": "EndpointNotAllowed",
            }
        if bucket not in ("nova-capsules", os.environ.get("NOVA_S3_BUCKET")):
            # The server's credentials can reach buckets it does not use.
            from novafabric.serve.authz import Scope, require_held_scope  # noqa: PLC0415

            require_held_scope(request, Scope.admin, capability="validate another S3 bucket")
        endpoint_url = configured
        # The configured endpoint may hold credentials; the client gets it as it is.
        shown = redacted_url(endpoint_url) if endpoint_url else None

        def _validate() -> dict[str, Any]:
            return NovaObjectStore(endpoint_url=endpoint_url, bucket=bucket).validate()

        try:
            info = await asyncio.to_thread(_validate)  # boto3 is blocking IO
            return {"ok": True, "endpoint": shown, "bucket": bucket, "result": info}
        except ObjectLockNotSupportedError as exc:
            return {
                "ok": False,
                "endpoint": shown,
                "bucket": bucket,
                "error": str(exc),
                "error_class": "ObjectLockNotSupportedError",
            }
        except Exception as exc:
            return {
                "ok": False,
                "endpoint": shown,
                "bucket": bucket,
                "error": client_error_text(exc, where="storage validation"),
                "error_class": type(exc).__name__,
            }

    @app.get("/api/storage/inspect/{run_id}", dependencies=[Depends(verify_token)])
    async def storage_inspect_endpoint(run_id: str) -> dict[str, Any]:
        """Show dual-object split for a run (DB-STG-1, cap-003).

        Keys come from the writer's own helpers in ``storage.dual_object_store``.
        This route previously hardcoded ``<run_id>_audit.json`` as the S3 key while
        the writer used ``audit/<run_id>/audit.json`` — so a lifecycle or Object
        Lock policy scoped to the reported prefix would have matched no object.
        """
        from novafabric.storage.dual_object_store import (
            local_audit_filename,
            local_pii_filename,
            s3_audit_key,
            s3_pii_key,
        )

        s3 = bool(os.getenv("NOVA_S3_ENDPOINT_URL") or os.getenv("NOVA_S3_BUCKET"))
        audit = s3_audit_key(run_id) if s3 else local_audit_filename(run_id)
        pii = s3_pii_key(run_id) if s3 else local_pii_filename(run_id)
        return {
            "run_id": run_id,
            "layout": "s3" if s3 else "local",
            "audit_object_key": audit,
            "pii_object_key": pii if _cap003_enabled() else None,
            "cap003_enabled": _cap003_enabled(),
            "existence_checked": False,
            "note": (
                "Object names are computed from the run_id and the layout in effect; "
                "the store was not contacted, so this is a location, not an existence "
                "claim. `nova storage inspect --run-id <id>` reports the same names."
            ),
        }

    # ---------- DB-COST-1: Cost report routes (v0.19.0, cap-002) ----------

    @app.get("/api/cost/pricing", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def cost_pricing_endpoint() -> dict[str, Any]:
        """Return the per-1k-token prices the cost reports charge (DB-COST-1).

        The built-in table merged with the local price catalogs of the server
        process.  A price type an entry does not set is charged as 0.0, except
        ``cached``, shown as null.  Cache writes are not priced.
        """
        from novafabric.cost.pricing_catalog import (  # noqa: PLC0415
            load_merged_catalog,
            price_usage,
            resolve_entry,
        )

        catalog = load_merged_catalog()
        rows: list[dict[str, Any]] = []
        non_usd: list[str] = []
        for model in sorted(catalog.entries):
            resolved = resolve_entry(catalog, model)
            if resolved is None:  # only a future-dated price: unpriced today
                continue
            if resolved.entry.currency != "USD":
                non_usd.append(model)
                continue
            rows.append(
                {
                    "model": model,
                    "input_price_per_1k_usd": price_usage(resolved.entry, {"input": 1000}),
                    "output_price_per_1k_usd": price_usage(resolved.entry, {"output": 1000}),
                    "cached_price_per_1k_usd": (
                        None
                        if resolved.entry.pricing.cached is None
                        else price_usage(resolved.entry, {"cached": 1000})
                    ),
                    "layer": resolved.layer,
                }
            )
        return {
            "pricing": rows,
            "non_usd_models": non_usd,
            "source": "merged price catalog (built-in PRICE_TABLE and local pricing files)",
            "note": "All prices are estimates; actual billing may differ.",
        }

    _cost_gaps = CaptureGapCounter()

    def _cost_gap_fields(run_id: str | None, days: int) -> dict[str, int]:
        """How many runs of a cost window may lack the call records a total is made of."""
        try:
            dirs = capsule_dirs_with_entry(capsule_dir, "capsule.yaml")
        except OSError:
            return {}  # the report itself says that the capsules cannot be read
        if run_id:
            # One named run is read, so it is held, as by every route that reads one run.
            dirs = [hold_capsule(d) for d in dirs if d.name == run_id]
        since = time.time() - days * 86400
        return _cost_gaps.fields(capsule_dirs_written_since(dirs, since))

    @app.get("/api/cost/report", dependencies=[Depends(verify_token)])
    async def cost_report_endpoint(
        request: Request,
        run_id: str | None = Query(default=None),
        days: int = Query(default=7, ge=1, le=365),
    ) -> dict[str, Any]:
        """Return aggregated LLM cost (DB-COST-1 / cap-002).

        When ``NOVA_CLICKHOUSE_URL`` is set, queries ClickHouse.  Otherwise
        falls back to the local DuckDB accumulator (Evidence Fabric self-contained
        mode) and, when that is empty or unavailable, to the capsules on disk —
        so cost data is always available without external infrastructure.

        ``backend`` names which of the three answered.  ``unpriced_models`` lists
        models with at least one call that is not priced in ``cost_usd``.  In the
        ClickHouse store that is a recorded amount that is not USD, is negative
        or is not finite, or no recorded amount and no USD price for the model;
        other calls of the same model may be priced.  The DuckDB accumulator and
        the capsule fallback price each call as ``nova cost estimate`` does
        (recorded ``nova.cost``, else the merged price catalog) and apply the
        same rule.  Token and
        call counts are real; an unpriced call adds 0.0 to ``cost_usd``, which
        does not mean it was free.
        """
        report = await _cost_report(request, run_id, days)
        report.update(await asyncio.to_thread(_cost_gap_fields, run_id, days))
        return report

    async def _cost_report(request: Request, run_id: str | None, days: int) -> dict[str, Any]:
        """The report of the first cost backend that answers."""
        import datetime as _dt  # noqa: PLC0415

        from novafabric.cost.pricing_catalog import UNNAMED_MODEL  # noqa: PLC0415

        clickhouse_url = os.environ.get("NOVA_CLICKHOUSE_URL")
        if clickhouse_url:
            try:
                from novafabric.cost.clickhouse_store import (
                    cost_report as _ch_report,  # noqa: PLC0415
                )

                ch = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: _ch_report(run_id=run_id, days=days)
                )
                ch_notes: dict[str, Any] = {"backend": "clickhouse"}
                checked = bool(ch.get("pricing_coverage_checked"))
                ch_notes["pricing_coverage_checked"] = checked
                if len(ch.get("by_model") or []) >= 50:
                    # The per-model list is LIMIT 50; the totals are not.
                    ch_notes["by_model_truncated_at"] = 50
                ch_unpriced = list(ch.get("unpriced_models") or [])
                ch_unpriced_calls = int(ch.get("unpriced_calls") or 0)
                ch_left_out: dict[str, Any] = {}
                if ch.get("unreadable_runs"):
                    ch_left_out = {"unreadable_runs": ch["unreadable_runs"]}
                elif ch.get("unreadable_runs", 0) is None:
                    ch_notes["unreadable_runs_checked"] = False
                if ch_left_out and not ch.get("priced_calls"):
                    # A total without those runs is not the total (ADR-0234 D2).
                    if ch.get("totals"):
                        ch["totals"]["cost_usd"] = None
                    ch["aggregate"] = refuse(
                        AggregateCondition.ABSENT_CONTRIBUTOR,
                        reason=(
                            f"the model-calls.jsonl of {ch['unreadable_runs']} run(s) "
                            "could not be read, and no other call has a cost, so no "
                            "total can be stated"
                        ),
                        remedy=(
                            "make the file a regular file this server may read; "
                            "the server log names the runs"
                        ),
                        unpriced_models=ch_unpriced,
                        backend="clickhouse",
                        **ch_left_out,
                    ).as_dict()
                elif checked and ch_unpriced_calls and not ch.get("priced_calls"):
                    # ADR-0234 D2: nothing priced => no cost can be stated.
                    ch["aggregate"] = refuse(
                        AggregateCondition.ABSENT_CONTRIBUTOR,
                        reason=(
                            f"none of the {ch_unpriced_calls} model call(s) in this "
                            "window has an established USD cost "
                            f"({', '.join(ch_unpriced)}), so no cost can be stated"
                        ),
                        remedy=(
                            "a call is unpriced when its recorded amount is not USD, "
                            "is negative or is not finite, or when it has no recorded "
                            "amount and its model has no USD price; adding a price "
                            "does not rewrite ingested rows. Read token counts — "
                            "which are exact — instead of cost"
                        ),
                        unpriced_models=ch_unpriced,
                        backend="clickhouse",
                    ).as_dict()
                else:
                    if ch_unpriced_calls:
                        ch_notes["unpriced_models"] = ch_unpriced
                        ch_notes["unpriced_calls"] = ch_unpriced_calls
                        ch_notes["cost_is_lower_bound"] = True
                    if ch_left_out:
                        ch_notes.update(ch_left_out, cost_is_lower_bound=True)
                    ch["aggregate"] = computable(
                        (ch.get("totals") or {}).get("cost_usd"), **ch_notes
                    ).as_dict()
                return ch
            except Exception as exc:
                return {
                    "ok": False,
                    "backend": "clickhouse",
                    "error": client_error_text(exc, where="ClickHouse cost report"),
                    "run_id": run_id,
                    "days": days,
                    # ADR-0234 D2: unavailable is not zero.
                    "totals": None,
                    "by_model": [],
                    "aggregate": refuse(
                        AggregateCondition.SOURCE_UNAVAILABLE,
                        reason="the ClickHouse cost store is configured but did not answer",
                        remedy=(
                            "check NOVA_CLICKHOUSE_URL and that the instance is reachable, "
                            "or unset it to report from the local capsules"
                        ),
                    ).as_dict(),
                }

        # Self-contained fallback: query the DuckDB accumulator, then the
        # capsules themselves.  The accumulator is the cluster-scale projection
        # and is only ever fed by the NATS consumer and the collector app, both
        # of which open it at ``:memory:`` — so in local mode it is always empty
        # and this endpoint reported $0.00 for runs whose capsules carried exact
        # ``gen_ai.usage.*`` counts.  Reading the capsules keeps the documented
        # promise that cost data needs no external infrastructure.
        _by_model_raw: dict[str, Any] = {}
        _unreadable: list[str] = []  # runs the capsule scan could not read
        # DuckDB calls under a name that is not this deployment's tenant. They can be
        # another tenant's, so they are said and never added.
        _set_apart: dict[str, int] = {}
        _backend = "duckdb"
        try:
            from novafabric.evidence_fabric._event_fields import (
                UNKNOWN_TENANT,  # noqa: PLC0415
            )
            from novafabric.evidence_fabric._ingest_tenant import (  # noqa: PLC0415
                DEFAULT_TENANT,
                deployment_tenant,
            )
            from novafabric.evidence_fabric.duckdb_accumulator import (
                DuckDBAccumulator,  # noqa: PLC0415
            )

            _duckdb_path = Path(
                os.environ.get(
                    "NOVA_EVIDENCE_DUCKDB_PATH",
                    str(_nf_paths.nova_home() / "evidence.duckdb"),
                )
            )
            _end = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
            _start = _end - _dt.timedelta(days=days)

            def _duckdb_query() -> tuple[dict[str, Any], dict[str, int]]:
                mine = deployment_tenant()
                with DuckDBAccumulator(_duckdb_path) as _acc:
                    found = {
                        tenant: _acc.query_cost_report(
                            tenant=tenant,
                            start=_start,
                            end=_end,
                            run_id=run_id or None,  # "?run_id=" means every run
                        )
                        for tenant in (mine, DEFAULT_TENANT, UNKNOWN_TENANT)
                    }
                    apart = {
                        note: sum(int(v["calls"]) for v in found[tenant].values())
                        for note, tenant in (
                            # Up to v0.122.0 every event without a tenant went here.
                            ("default_tenant_calls", DEFAULT_TENANT),
                            ("unknown_tenant_calls", UNKNOWN_TENANT),
                        )
                        if tenant != mine
                    }
                    return found[mine], {note: calls for note, calls in apart.items() if calls}

            _by_model_raw, _set_apart = (
                await asyncio.get_event_loop().run_in_executor(None, _duckdb_query)
            )
        except Exception as exc:  # noqa: BLE001 — duckdb is an optional extra
            logger.debug("cost/report: DuckDB backend unavailable: %s", exc)
            _by_model_raw = {}

        if not _by_model_raw:
            from novafabric.diff._engine import ComparisonTooLargeError  # noqa: PLC0415

            bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
            try:
                # Bounded reads one at a time, so that their memory does not add up.
                _by_model_raw = await asyncio.get_event_loop().run_in_executor(
                    None if bounds is None else run_reads,
                    lambda: _cost_report_from_capsules(
                        capsule_dir, days, run_id, bounds, _unreadable, query_reads.dates
                    ),
                )
                _backend = "capsules"
            except ComparisonTooLargeError as exc:
                # A total without that run is not the total (ADR-0234 D2).
                over = whole_file_detail(exc.measure, exc.limit, "model-calls.jsonl")
                return {
                    "ok": True,
                    "backend": "capsules",
                    "run_id": run_id,
                    "days": days,
                    "totals": None,
                    "by_model": [],
                    "unpriced_models": [],
                    "aggregate": refuse(
                        AggregateCondition.TRUNCATED_SOURCE,
                        reason=f"No total was computed: in one run of this window, {over}",
                        remedy="raise the limit, or use `nova cost estimate`",
                    ).as_dict(),
                }
            except TooManyCapsulesError as exc:
                # ADR-0234 D2: a total over some of the capsules is not the total.
                return {
                    "ok": True,
                    "backend": "capsules",
                    "run_id": run_id,
                    "days": days,
                    "totals": None,
                    "by_model": [],
                    "unpriced_models": [],
                    "aggregate": refuse(
                        AggregateCondition.TRUNCATED_SOURCE,
                        reason=(
                            f"{exc.capsules} capsules with model calls were written in "
                            f"this window and one request reads at most {exc.limit}, "
                            "so no total was computed"
                        ),
                        remedy=(
                            "choose a shorter window or one run id, or set "
                            "NOVA_CLICKHOUSE_URL and restart `nova serve`, which then "
                            "copies the costs there every two minutes"
                        ),
                        capsules=exc.capsules,
                        limit=exc.limit,
                    ).as_dict(),
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "backend": "capsules",
                    "error": client_error_text(exc, where="capsule cost report"),
                    "run_id": run_id,
                    "days": days,
                    # ADR-0234 D2: a failed read is not a zero-cost window.
                    "totals": None,
                    "by_model": [],
                    "aggregate": refuse(
                        AggregateCondition.SOURCE_UNAVAILABLE,
                        reason="the capsules could not be read for a cost report",
                        remedy="check the capsule directory is readable, then retry",
                    ).as_dict(),
                }

        by_model = [
            {
                "model_id": model,
                "provider": "unknown",
                "input_tokens": v["tokens_in"],
                "output_tokens": v["tokens_out"],
                "cost_usd": v["cost_usd"],
                "calls": v["calls"],
                "priced": bool(v["priced"]),
                "calls_without_tokens": int(v.get("calls_without_tokens", 0)),
            }
            for model, v in _by_model_raw.items()
        ]
        unpriced = sorted(r["model_id"] for r in by_model if not r["priced"])
        total_input = sum(v["tokens_in"] for v in _by_model_raw.values())
        total_output = sum(v["tokens_out"] for v in _by_model_raw.values())
        no_tokens = sum(r["calls_without_tokens"] for r in by_model)
        total_cost = sum(v["cost_usd"] for v in _by_model_raw.values())
        unpriced_calls = sum(int(v["unpriced_calls"]) for v in _by_model_raw.values())
        priced_calls = sum(int(r["calls"]) for r in by_model) - unpriced_calls
        # ADR-0234 D2: an unpriced call contributed 0.0 because no price is
        # known. If *every* call is unpriced the total is not a cost at all, so
        # it is refused (and null), never shown as $0.00. A partial total is
        # computable with the unpriced share stated.
        # ADR-0234 D2: a total that leaves runs out says so; with no priced
        # call besides them there is no total to state.
        left_out: dict[str, Any] = {}
        unread = ""
        if _unreadable:
            left_out = {"unreadable_runs": len(_unreadable)}
            unread = (
                f"the model-calls.jsonl of {len(_unreadable)} run(s) could not be read"
            )
        if _unreadable and not priced_calls:
            cost_total: float | None = None
            verdict = refuse(
                AggregateCondition.ABSENT_CONTRIBUTOR,
                reason=f"{unread}, and no other call has a cost, so no total can be stated",
                remedy=(
                    "make the file a regular file this server may read; "
                    "the server log names the runs"
                ),
                unpriced_models=unpriced,
                backend=_backend,
                **left_out,
                **_set_apart,
            )
        elif _set_apart and not by_model:
            cost_total = None
            verdict = refuse(
                AggregateCondition.ABSENT_CONTRIBUTOR,
                reason=(
                    "no model call in this window is stored for this deployment's tenant, "
                    f"but the evidence store holds {sum(_set_apart.values())} under "
                    "`default` or `(unknown)`, so no total can be stated"
                ),
                remedy=(
                    "those calls can belong to another tenant, so they are not added; check "
                    "NOVA_COLLECTOR_TENANT, and see 'Events stored up to v0.122.0' in the "
                    "collector reference"
                ),
                backend=_backend,
                **_set_apart,
            )
        elif unpriced_calls and not priced_calls:
            cost_total = None
            verdict = refuse(
                AggregateCondition.ABSENT_CONTRIBUTOR,
                reason=(
                    f"none of the {unpriced_calls} model call(s) in this window has an "
                    f"established USD cost ({', '.join(unpriced)}), so no cost can be stated"
                ),
                remedy=(
                    "add a USD price with a local pricing catalog, or read token counts — "
                    "which are exact — instead of cost"
                    + (
                        ". A call that names no model cannot be priced from a catalog"
                        if UNNAMED_MODEL in unpriced
                        else ""
                    )
                ),
                unpriced_models=unpriced,
                backend=_backend,
                **_set_apart,
            )
        else:
            cost_total = round(total_cost, 6)
            notes: dict[str, Any] = {"backend": _backend, **_set_apart}
            if unpriced_calls:
                notes["unpriced_models"] = unpriced
                notes["unpriced_calls"] = unpriced_calls
                notes["cost_is_lower_bound"] = True
            if _unreadable:
                notes.update(left_out, cost_is_lower_bound=True)
            verdict = computable(cost_total, **notes)
        return {
            "ok": True,
            "backend": _backend,
            "run_id": run_id,
            "days": days,
            "totals": {
                "input_tokens": total_input,
                "completion_tokens": total_output,
                "cost_usd": cost_total,
                # Additive: non-zero makes the token totals lower bounds.
                "calls_without_tokens": no_tokens,
                "tokens_are_lower_bound": (
                    bool(no_tokens or _unreadable) or bool(_set_apart and not by_model)
                ),
                **left_out,
            },
            "by_model": sorted(by_model, key=lambda r: r["cost_usd"], reverse=True),
            "unpriced_models": unpriced,
            "aggregate": verdict.as_dict(),
        }

    # ---------- DB-SCH-1: Schema inspection route (v0.19.0, cap-001) ----------

    @app.get("/api/schema/list", dependencies=[Depends(verify_token)])
    async def schema_list_endpoint() -> dict[str, Any]:
        """List the CapsuleEventType values + meta (DB-SCH-1, cap-001 / ADR-0066;
        extended span taxonomy ADR-0082)."""
        try:
            from novafabric.schemas.event_schema import (
                CapsuleEventType,
                CostFacet,
                RunEnvelope,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/schema/list"),
            ) from exc

        # Categorise event types by phase for the UI
        categories: dict[str, list[str]] = {
            "Run lifecycle": [],
            "Model calls": [],
            "Tool calls + permissions": [],
            "File + network": [],
            "Lineage": [],
            "Policy + governance": [],
            "Human-in-the-loop": [],
            "Privacy + security": [],
            "Agent spans": [],
            "Errors + misc": [],
        }
        category_map = {
            "RunStarted": "Run lifecycle",
            "RunCompleted": "Run lifecycle",
            "RunFailed": "Run lifecycle",
            "RunAborted": "Run lifecycle",
            "ModelCallStarted": "Model calls",
            "ModelCallCompleted": "Model calls",
            "ModelCallFailed": "Model calls",
            "ToolCallStarted": "Tool calls + permissions",
            "ToolCallCompleted": "Tool calls + permissions",
            "ToolCallFailed": "Tool calls + permissions",
            "ToolPermissionGranted": "Tool calls + permissions",
            "ToolPermissionDenied": "Tool calls + permissions",
            "FileReadEvent": "File + network",
            "FileWriteEvent": "File + network",
            "NetworkCallEvent": "File + network",
            "ArtifactProduced": "Lineage",
            "ArtifactConsumed": "Lineage",
            "EnvironmentLocked": "Lineage",
            "PolicyEvaluated": "Policy + governance",
            "HumanApprovalRequested": "Human-in-the-loop",
            "HumanApprovalGranted": "Human-in-the-loop",
            "HumanApprovalDenied": "Human-in-the-loop",
            "SecretRedacted": "Privacy + security",
            "PIIDetected": "Privacy + security",
            "StateTransition": "Agent spans",
            "MemoryOperation": "Agent spans",
            "GuardrailEvaluated": "Agent spans",
            "EvaluatorScored": "Agent spans",
            "RerankerApplied": "Agent spans",
            "VectorRetrievalStarted": "Agent spans",
            "VectorRetrievalCompleted": "Agent spans",
            "VectorRetrievalFailed": "Agent spans",
        }
        for ev in CapsuleEventType:
            cat = category_map.get(ev.value, "Errors + misc")
            categories[cat].append(ev.value)

        return {
            "schema_version": "1.0.0",
            "spec_path": "schemas/capsule-event-v1.schema.json",
            "event_types": [ev.value for ev in CapsuleEventType],
            "event_type_count": len(list(CapsuleEventType)),
            "categories": {k: v for k, v in categories.items() if v},
            "pydantic_models": [
                {
                    "name": "RunEnvelope",
                    "fields": list(RunEnvelope.model_fields.keys()),
                    "description": "Top-level envelope wrapping a capsule event.",
                },
                {
                    "name": "CostFacet",
                    "fields": list(CostFacet.model_fields.keys()),
                    "description": "LLM cost attribution facet (cap-002).",
                },
            ],
            "note": (
                "JSON Schema is shipped at "
                "schemas/capsule-event-v1.schema.json (draft 2020-12)."
            ),
        }

    # ---------- v0.19.0: KG init / ingest routes ----------

    @app.post("/api/kg/init", dependencies=[Depends(verify_token)])
    @record_call("kg_init", of_command("nova", "kg", "init"))
    async def kg_init_endpoint() -> dict[str, Any]:
        """Initialise the KG schema (idempotent) — mirrors `nova kg init`."""
        kg_path = _kg_db_path()
        try:
            await _kg_call("init")
        except ImportError as exc:
            return {
                "ok": False, "db_path": str(kg_path),
                "error": client_error_text(exc, where="KG init"),
                "note": "Install novafabric[scale-kg] to enable KG.",
            }
        except (KGUnavailableError, KGBusyError):
            raise
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "db_path": str(kg_path),
                "error": client_error_text(exc, where="KG init"), "note": "",
            }
        return {
            "ok": True, "db_path": str(kg_path),
            "note": "KG schema initialised (idempotent — safe to run again).",
        }

    @app.post("/api/kg/ingest", dependencies=[Depends(verify_token)])
    @record_call("kg_ingest", _of_capsule_path("nova kg ingest"))
    async def kg_ingest_endpoint(
        request: Request, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Ingest a capsule directory into the KG — mirrors `nova kg ingest`."""
        require_types(body, strings=("capsule_path",))
        capsule_path_str: str = body.get("capsule_path", "")
        if not capsule_path_str:
            raise HTTPException(status_code=422, detail="capsule_path is required")
        # A bare run id resolves in the capsule dir; a path is confined (serve.paths).
        target = await off_loop.in_thread(_capsule_target, str(capsule_path_str))
        # NovaSeal verification comes from the capsule's own seal, never from the
        # caller: `verified: true` let any token holder mark an unsealed capsule's
        # edges verified (review serve-09).
        from novafabric.compliance.export._seal_guard import seal_verdict_for_reading
        from novafabric.kg.capsule_ingest import capsule_event_files as _event_files
        from novafabric.kg.capsule_ingest import files_read_whole
        from novafabric.kg.ingest_tracker import note_ingested
        from novafabric.trust.novaseal.capsule_verify import seal_status_of

        await _hold_files_to_limits(
            target, request, functools.partial(files_read_whole, target)
        )
        # must_cover: a seal that does not name the streams about to be read cannot
        # vouch for them, so it is not "valid" here (a stream added after sealing, or a
        # seal made before evidence digests).
        verdict = await off_loop.one_at_a_time(
            lambda: seal_verdict_for_reading(target, _event_files(target))
        )
        seal_status = seal_status_of(verdict)
        novaseal_verified = seal_status == "valid"
        flag_note = (
            "the request's verified flag was ignored: verification is read from the "
            "capsule's NovaSeal seal, which does not verify"
            if bool(body.get("verified", False)) and not novaseal_verified
            else ""
        )
        kg_path = str(_kg_db_path())
        try:
            result = await _kg_call("ingest_capsule", {
                "dir": str(target),
                "pin": held_identity(target),
                "novaseal_valid": novaseal_verified,
                "seal_status": seal_status,
            })
            if result.get("changed"):
                raise CapsuleRootChangedError(
                    f"capsule directory {target} changed while the graph worker read it"
                )
            if result["no_events"]:
                return {
                    "ok": False, "ingested": 0, "written": 0,
                    "error": "No events file found (expected model-calls.jsonl, "
                    "tool-calls.jsonl or events.jsonl)",
                    "note": "",
                }
            unreadable = result["unreadable"]
            if unreadable and len(unreadable) == len(result["files"]):
                # Present but every one a link, FIFO or directory: an error, never
                # an empty stream that ingested cleanly.
                return {
                    "ok": False, "ingested": 0, "written": 0,
                    "error": f"{', '.join(unreadable)} unreadable (a link, FIFO "
                    "or directory); nothing was ingested",
                    "note": "",
                }
            note_ingested(_kg_db_path(), str(target.resolve()))
            notes = [flag_note] if flag_note else []
            if result["tampered"]:
                notes.append(
                    "the capsule's .seal failed seal verification, does not cover its "
                    "event streams (a stream edited or added after sealing, a seal made "
                    "before evidence digests, or a damaged seal) or was removed with no "
                    "record explaining it: ingested as unverified, which is not the same "
                    "as a capsule that was never sealed"
                )
            if unreadable:
                notes.append(f"not read: {', '.join(unreadable)}")
            return {
                "ok": True, "ingested": result["ingested"],
                "skipped": result["skipped"] + len(unreadable),
                "written": result["written"],
                "novaseal_verified": novaseal_verified,
                "seal_status": seal_status, "tampered": result["tampered"],
                "seal_reason": verdict.reason,
                "capsule_path": capsule_path_str,
                "kg_path": shown_path(kg_path, full=full_paths(request)),
                "note": "; ".join(notes),
            }
        except ImportError as exc:
            return {
                "ok": False, "error": client_error_text(exc, where="KG ingest"),
                "note": "Install novafabric[scale-kg] to enable KG.",
            }
        except (KGUnavailableError, KGBusyError, CapsuleRootChangedError):
            raise
        except KGCapsuleError as exc:
            _kg_leave_out(_get_kg_ingest_tracker(), target, str(exc))
            return {
                "ok": False, "ingested": 0, "written": 0, "error": str(exc),
                "note": "This capsule is left out of the graph; the others are not affected.",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "ingested": 0, "written": 0,
                "error": client_error_text(exc, where="KG ingest"), "note": "",
            }

    @app.post("/api/kg/detect", dependencies=[Depends(verify_token)])
    async def kg_detect_endpoint(
        request: Request, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Unsupervised SPKG anomaly scan of a capsule — mirrors `nova kg detect` (ADR-0111).

        Read-only. Ranks the most anomalous lineage edges by structural surprisal; every
        finding carries a MITRE ATT&CK technique (R2 — never a bare score). Pure-stdlib
        detector, so this needs no optional extra.
        """
        require_types(body, strings=("capsule_path",))
        capsule_path_str: str = body.get("capsule_path", "")
        top: int = _number_field(body, "top", 5, int)
        if not capsule_path_str:
            raise HTTPException(status_code=422, detail="capsule_path is required")
        # A bare run id resolves in the capsule dir; a path is confined (serve.paths).
        target = await off_loop.in_thread(_capsule_target, str(capsule_path_str))
        from novafabric.kg.spkg.detect import StructuralAnomalyDetector, to_findings
        from novafabric.kg.spkg.provo_mapping import read_lineage_edges

        await _hold_lineage_to_limits(target, request)
        edges = await off_loop.one_at_a_time(read_lineage_edges, target)
        if not edges:
            return {"ok": True, "count": 0, "findings": [], "capsule_path": capsule_path_str}
        scored = await off_loop.one_at_a_time(
            lambda: StructuralAnomalyDetector().fit(edges).top_k(edges, k=top)
        )
        findings = to_findings(scored)
        return {
            "ok": True,
            "count": len(findings),
            "findings": findings,
            "capsule_path": capsule_path_str,
        }

    def _spkg_parse_entity(spec: str) -> tuple[str, str]:
        if ":" not in spec:
            raise HTTPException(
                status_code=422,
                detail=f"entity must be 'kind:ref' (got {spec!r}), e.g. run:my-run",
            )
        kind, ref = spec.split(":", 1)
        return kind, ref

    def _spkg_max_depth(body: dict[str, Any]) -> int:
        from novafabric.kg.spkg.graph_store import MAX_DEPTH  # noqa: PLC0415

        depth: int = _number_field(body, "max_depth", 6, int)
        if not 1 <= depth <= MAX_DEPTH:
            raise HTTPException(
                status_code=422, detail=f"max_depth must be between 1 and {MAX_DEPTH}"
            )
        return depth

    # Temporary SPKG graphs are built and queried in a worker process, one at a time:
    # each open Kùzu database reserves terabytes of address space. One thread waits
    # for it, so queued requests do not occupy the default executor. Each graph has
    # its own directory, created and removed here, so no database file is opened
    # twice and a dead worker leaves nothing behind.
    spkg_graphs = ContextThreadPoolExecutor(max_workers=1, thread_name_prefix="spkg-graph")

    async def _spkg_query(
        request: Request, op: str, target: Path, args: dict[str, Any], where: str
    ) -> tuple[Any, list[dict[str, Any]]]:
        """The answer of one temporary-graph query, and the edges it ran over."""
        from novafabric.kg.spkg.provo_mapping import read_lineage_edges  # noqa: PLC0415

        def _run() -> tuple[Any, list[dict[str, Any]]]:
            edges = list(read_lineage_edges(target))
            with tempfile.TemporaryDirectory(prefix="nova-spkg-") as tmp:
                value = _spkg.call(Path(tmp) / "spkg.kuzu", op, {**args, "edges": edges})
            return value, edges

        await _hold_lineage_to_limits(target, request)
        try:
            return await asyncio.get_running_loop().run_in_executor(spkg_graphs, _run)
        except KGOpError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Knowledge graph query failed: {client_error_text(exc, where=where)}",
            ) from exc

    @app.post("/api/kg/attack-path", dependencies=[Depends(verify_token)])
    async def kg_attack_path_endpoint(
        request: Request, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Shortest attack path between two entities — mirrors `nova kg attack-path` (UC2).

        Read-only. Builds a temporary SPKG LPG from the capsule's lineage, then runs a
        bounded shortest-path query. Requires the ``[spkg]`` extra.
        """
        require_types(body, strings=("capsule_path", "from_entity", "to_entity"))
        capsule_path_str: str = body.get("capsule_path", "")
        from_entity: str = body.get("from_entity", "")
        to_entity: str = body.get("to_entity", "")
        max_depth: int = _spkg_max_depth(body)
        if not capsule_path_str or not from_entity or not to_entity:
            raise HTTPException(
                status_code=422,
                detail="capsule_path, from_entity, and to_entity are required",
            )
        target = await off_loop.in_thread(_capsule_target, str(capsule_path_str))
        from novafabric.kg.spkg.graph_store import entity_ids  # noqa: PLC0415
        from novafabric.lineage._types import node_id_for  # noqa: PLC0415
        s_kind, s_ref = _spkg_parse_entity(from_entity)
        t_kind, t_ref = _spkg_parse_entity(to_entity)
        try:
            hops, edges = await _spkg_query(
                request,
                "attack_path",
                target,
                {
                    "source_id": node_id_for(s_kind, s_ref),
                    "target_id": node_id_for(t_kind, t_ref),
                    "max_depth": max_depth,
                },
                "KG attack-path",
            )
        except ImportError as exc:
            return {
                "ok": False, "error": client_error_text(exc, where="KG attack-path"),
                "note": "Install novafabric[spkg].",
            }
        known = entity_ids(edges)
        return {
            "ok": True,
            "from_entity": from_entity,
            "to_entity": to_entity,
            "max_depth": max_depth,
            "path_found": hops is not None,
            "hops": hops,
            # A spec the lineage does not name has no path for that reason alone.
            "unknown_entities": [
                spec
                for spec, kind, ref in (
                    (from_entity, s_kind, s_ref), (to_entity, t_kind, t_ref)
                )
                if node_id_for(kind, ref) not in known
            ],
        }

    @app.post("/api/kg/blast-radius", dependencies=[Depends(verify_token)])
    async def kg_blast_radius_endpoint(
        request: Request, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Impact/blast-radius of an entity — mirrors `nova kg blast-radius` (UC3).

        Read-only. ``downstream`` (default) follows lineage edges forward, ``upstream``
        backward. On captured lineage ``upstream`` lists what depends on the entity.
        Requires the ``[spkg]`` extra.
        """
        require_types(body, strings=("capsule_path", "entity"), booleans=("upstream",))
        capsule_path_str: str = body.get("capsule_path", "")
        entity: str = body.get("entity", "")
        upstream: bool = bool(body.get("upstream", False))
        max_depth: int = _spkg_max_depth(body)
        if not capsule_path_str or not entity:
            raise HTTPException(
                status_code=422, detail="capsule_path and entity are required"
            )
        target = await off_loop.in_thread(_capsule_target, str(capsule_path_str))
        from novafabric.kg.spkg.graph_store import cut_by_depth, entity_ids  # noqa: PLC0415
        from novafabric.lineage._types import node_id_for  # noqa: PLC0415
        kind, ref = _spkg_parse_entity(entity)
        try:
            affected, edges = await _spkg_query(
                request,
                "blast_radius",
                target,
                {
                    "node_id": node_id_for(kind, ref),
                    "upstream": upstream,
                    "max_depth": max_depth,
                },
                "KG blast-radius",
            )
        except ImportError as exc:
            return {
                "ok": False, "error": client_error_text(exc, where="KG blast-radius"),
                "note": "Install novafabric[spkg].",
            }

        return {
            "ok": True,
            "entity": entity,
            "direction": "upstream" if upstream else "downstream",
            "max_depth": max_depth,
            "entity_known": node_id_for(kind, ref) in entity_ids(edges),
            "truncated": cut_by_depth(
                edges,
                {node_id_for(kind, ref), *(row[0] for row in affected)},
                upstream=upstream,
            ),
            "count": len(affected),
            "entities": [
                {"kind": k, "ref": r}
                for _nid, k, r in sorted(affected, key=lambda x: (x[1], x[2]))
            ],
        }

    @app.post("/api/kg/ingest-all", dependencies=[Depends(verify_token)])
    @record_call(
        "kg_ingest_all",
        lambda call: (named(call.get("body"), "capsule_base"), ["nova", "kg", "ingest", "--all"]),
    )
    async def kg_ingest_all_endpoint(
        request: Request, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        """Bulk-ingest all capsule directories into the KG.

        Scans *capsule_base* (defaults to the server's capsule_dir) for
        subdirectories and ingests each one.  Already-ingested directories
        tracked in the IngestTracker are skipped. One that ended its worker is left out,
        now and on later calls: it counts as failed, and ``left_out`` names it.

        Returns ``{ok, total, newly_ingested, skipped, failed, capsule_base, kg_path}``.
        ``seal_invalid_runs`` names the directories, skipped ones included, whose
        seal does not verify.
        """
        capsule_base_str: str = body.get("capsule_base", "") if body else ""
        base: Path = _confine_read(capsule_base_str) if capsule_base_str else capsule_dir
        if not base.is_dir():
            raise HTTPException(
                status_code=404,
                detail="Capsule base directory not found",
            )

        from novafabric.kg.capsule_ingest import files_read_whole

        kg_path = str(_kg_db_path())
        # KG ingest reads event files directly (not capsule.yaml), so discover
        # by ingestable event files — a strict superset of the manifest scan.
        dirs = await off_loop.in_thread(discover_ingestable_dirs, base)

        tracker = _get_kg_ingest_tracker()
        # No store: what the tracker lists was ingested into one that is gone.
        new_store = not _kg_db_path().exists()
        paths = {d: str(d.resolve()) for d in dirs}
        left_before = [d for d in dirs if not new_store and tracker.is_left_out(paths[d])]
        pending = [
            d for d in dirs
            if new_store or not (tracker.contains(paths[d]) or tracker.is_left_out(paths[d]))
        ]
        outcomes: list[tuple[Path, dict[str, Any]]] = []
        failure: dict[str, str] = {}
        readable: list[Path] = []
        for d in pending:  # one over a read limit is a failed one; the others go in
            try:
                await _hold_files_to_limits(
                    d, request, functools.partial(files_read_whole, d)
                )
                readable.append(d)
            except HTTPException as exc:
                outcomes.append((d, {"error": exc.detail}))
        try:
            await _kg_ingest_dirs(readable, tracker, outcomes)
        except ImportError as exc:
            failure = {
                "error": client_error_text(exc, where="KG ingest-all"),
                "note": "Install novafabric[scale-kg] to enable KG.",
            }
        except (KGUnavailableError, KGBusyError):
            raise
        except Exception as exc:  # noqa: BLE001
            failure = {"error": client_error_text(exc, where="KG ingest-all")}

        newly_ingested, failed = 0, len(left_before)
        skipped = len(dirs) - len(pending) - failed
        tampered: list[str] = []
        for cdir, item in outcomes:
            if "error" in item:
                if not item.get("left_out"):  # logged when it happened
                    logger.warning("kg ingest-all: failed %s — %s", cdir.name, item["error"])
                failed += 1
                continue
            if item["result"]["tampered"]:
                tampered.append(cdir.name)
            if item["result"]["ingested"] > 0 or item["result"]["written"] > 0:
                newly_ingested += 1
            else:
                skipped += 1
        # Over every directory: a skipped one is not in outcomes.
        seal_fields = await asyncio.to_thread(_seal_run_fields, dirs)
        left_out_fields = _kg_left_out_fields()
        if failure:
            return {
                "ok": False,
                **failure,
                "total": len(dirs),
                "newly_ingested": newly_ingested,
                "skipped": len(dirs) - newly_ingested - failed,
                "failed": failed,
                **left_out_fields,
                **seal_fields,
            }

        return {
            "ok": True,
            "total": len(dirs),
            "newly_ingested": newly_ingested,
            "skipped": skipped,
            "failed": failed,
            # Additive: capsules whose .seal exists but failed verification (ingested as
            # unverified, like an unsealed one, but not the same thing).
            "tampered_capsules": tampered,
            **left_out_fields,
            **seal_fields,
            "capsule_base": shown_path(base, full=full_paths(request)),
            "kg_path": shown_path(kg_path, full=full_paths(request)),
        }

    # ---------- v1/kg/ — bearer-auth REST endpoints (ADR-0067 v1.2) ----------

    @app.get("/v1/kg/status", dependencies=[Depends(verify_token)])
    async def v1_kg_status_endpoint(request: Request) -> dict[str, Any]:
        """KG store health check (Tier 2+ aware).  Alias of /api/kg/status."""
        path = _kg_db_path()
        if not path.exists():
            return {
                "ok": False,
                "store_health": "uninitialised",
                "note": _kg_init_note(path, full=full_paths(request)),
            }
        try:
            public = _kg_status_public(await _kg_call("status"))
            return {
                "ok": True,
                **_shown_db_path(public, full=full_paths(request)),
                **_kg_left_out_fields(),
            }
        except (KGUnavailableError, KGBusyError):
            raise
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="KG status")}

    @app.get("/v1/kg/query", dependencies=[Depends(verify_token)])
    async def v1_kg_query_endpoint(
        agent_id: str,
    ) -> dict[str, Any]:
        """Query models and tools for an agent.  Mirrors `nova kg query`."""
        path = _kg_db_path()
        if not path.exists():
            return {"ok": False, "agent_id": agent_id, "models": [], "tools": []}
        try:
            edges = await _kg_call(
                "agent_edges", {"agent_id": agent_id, "limit": _reports.MAX_REPORT_ROWS}
            )
        except (KGUnavailableError, KGBusyError):
            raise
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "agent_id": agent_id,
                "error": client_error_text(exc, where="KG query"),
            }
        return {
            "ok": True, "agent_id": agent_id,
            "models": edges["models"], "tools": edges["tools"],
            **({"truncated": True} if edges.get("truncated") else {}),
        }

    @app.get("/api/kg/topology", dependencies=[Depends(verify_token)])
    async def kg_topology_endpoint(
        request: Request,
        max_nodes: int = Query(default=500, ge=1, le=5000),
        max_edges: int = Query(default=8000, ge=1, le=50000),
    ) -> Response:
        """Return all KG nodes and edges for multi-layer topology visualization.

        Returns node/edge lists with type annotations and count breakdowns per layer.
        Caps at *max_nodes* nodes and *max_edges* edges (S5 graph guard, ADR-0199):
        the caps are bounded server-side so a caller cannot request an unbounded
        graph, and edges to capped-out nodes are dropped rather than dangling. The
        response's ``truncated``/``truncated_reason`` say when a guard fired.
        Response is cached for 30 seconds (TOPOLOGY_CACHE_TTL) to reduce KuzuDB
        load; conditional GET (S6) elides the transfer while the graph is stable.
        """
        nonlocal _topology_cache_data, _topology_cache_at
        # Serve from TTL cache when fresh (avoids repeated KuzuDB graph serialisation).
        if (
            _topology_cache_data is not None
            and _topology_cache_at is not None
            and time.monotonic() - _topology_cache_at < _TOPOLOGY_CACHE_TTL
        ):
            return conditional_json(request, _topology_cache_data, max_age=30)
        payload: dict[str, Any]
        path = _kg_db_path()
        if not path.exists():
            payload = {
                "ok": False,
                "note": "KG not initialised — run `nova kg init` (expected at "
                f"{shown_path(path, full=full_paths(request))})",
                "nodes": [],
                "edges": [],
                "node_counts": {},
                "edge_counts": {},
            }
        else:
            try:
                graph = await _kg_call(
                    "topology", {"max_nodes": max_nodes, "max_edges": max_edges}
                )
                payload = {"ok": True, **graph}
                _topology_cache_data = payload
                _topology_cache_at = time.monotonic()
            except ImportError as exc:
                payload = {"ok": False, "error": client_error_text(exc, where="KG topology")}
            except (KGUnavailableError, KGBusyError):
                raise
            except Exception as exc:  # noqa: BLE001
                payload = {
                    "ok": False, "error": client_error_text(exc, where="KG topology"),
                    "nodes": [], "edges": [], "node_counts": {}, "edge_counts": {},
                }
        return conditional_json(request, payload, max_age=30)

    @app.get("/v1/kg/audit", dependencies=[Depends(verify_token)])
    async def v1_kg_audit_endpoint(request: Request) -> dict[str, Any]:
        """KG health audit: node/edge counts, zero-call-count edges.

        Mirrors `nova kg audit`.  Returns 200 regardless of issue count —
        callers should check the ``issues`` field in the response body.
        """
        path = _kg_db_path()
        if not path.exists():
            return {
                "ok": False,
                "store_health": "uninitialised",
                "note": _kg_init_note(path, full=full_paths(request)),
            }
        try:
            found = await _kg_call("audit")
            return {"ok": True, **_shown_db_path(found, full=full_paths(request))}
        except (KGUnavailableError, KGBusyError):
            raise
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="KG audit")}

    # ---------- B-2: KG Tier 2/3 — alias table + entity review queue ----------

    def _alias_db_path() -> Path:
        env = os.environ.get("NOVA_KG_ALIAS_DB", "")
        return Path(env) if env else (capsule_dir / ".nova" / "kg" / "alias.db")

    def _queue_db_path() -> Path:
        env = os.environ.get("NOVA_KG_QUEUE_DB", "")
        return Path(env) if env else (capsule_dir / ".nova" / "kg" / "review_queue.db")

    @app.get("/api/kg/aliases", dependencies=[Depends(verify_token)])
    async def kg_aliases_list_endpoint(
        canonical: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """List all alias-table entries, optionally filtered by canonical entity id.

        413 when more than ``MAX_REPORT_ROWS`` entries match: no part is returned.
        """
        import sqlite3 as _sqlite3

        db_path = _alias_db_path()
        if not db_path.exists():
            return {
                "ok": True,
                "count": 0,
                "aliases": [],
                "note": "Alias DB not initialised yet.",
            }

        most = _reports.MAX_REPORT_ROWS

        def _query(conn: _sqlite3.Connection) -> list[_sqlite3.Row]:
            conn.row_factory = _sqlite3.Row
            if canonical:
                return conn.execute(
                    "SELECT alias, canonical, entity_type, confidence, source, created_at"
                    " FROM alias_table WHERE canonical = ? ORDER BY alias LIMIT ?",
                    (canonical, most + 1),
                ).fetchall()
            return conn.execute(
                "SELECT alias, canonical, entity_type, confidence, source, created_at"
                " FROM alias_table ORDER BY canonical, alias LIMIT ?",
                (most + 1,),
            ).fetchall()

        rows = read_database(db_path, _query)
        if len(rows) > most:
            raise HTTPException(
                status_code=413,
                detail=f"Not listed: more than {most:,} aliases match, the API limit of "
                "one answer. Ask for one entity with ?canonical=, or use "
                "`nova kg alias list <canonical>`, which has no such limit.",
            )
        aliases = [dict(r) for r in rows]
        return {"ok": True, "count": len(aliases), "aliases": aliases}

    @app.post("/api/kg/aliases", dependencies=[Depends(verify_token)])
    # The alias and its canonical name are graph content: only the entity type is recorded.
    @record_call(
        "kg_alias_register",
        lambda call: (
            named(call.get("body"), "entity_type"),
            nova_argv("nova kg alias register", gap("alias"), gap("canonical")),
        ),
    )
    async def kg_aliases_register_endpoint(
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Register (upsert) an alias into the Tier-2 alias table."""
        from datetime import datetime, timezone

        from novafabric.kg.alias_resolver import ENTITY_TYPES, AliasEntry, AliasTableResolver

        require_types(body, strings=("alias", "canonical", "entity_type", "registered_by"))
        confidence = _number_field(body, "confidence", 1.0, float)
        alias_val = str(body.get("alias") or "").strip()
        canonical_val = str(body.get("canonical") or "").strip()
        entity_type_val = str(body.get("entity_type") or "").strip()
        if not alias_val or not canonical_val or not entity_type_val:
            return {"ok": False, "error": "alias, canonical, and entity_type are required"}
        if entity_type_val not in ENTITY_TYPES:
            return {"ok": False, "error": f"entity_type must be one of {', '.join(ENTITY_TYPES)}"}
        resolver = AliasTableResolver(db_path=_alias_db_path())
        entry = AliasEntry(
            alias=alias_val,
            canonical=canonical_val,
            entity_type=entity_type_val,
            confidence=confidence,
            source=str(body.get("registered_by", "api") or "api"),
            created_at=datetime.now(timezone.utc),
        )
        try:
            resolver.register(entry)
        finally:
            resolver.close()
        return {
            "ok": True,
            "alias": alias_val,
            "canonical": canonical_val,
            "entity_type": entity_type_val,
        }

    @app.get(
        "/api/kg/entity-queue",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def kg_entity_queue_list_endpoint(
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        """Return pending ReviewItems from the Tier-3 human review queue.

        Bounded (ADR-0199): at most ``limit`` items (SQL-pushed-down), with the
        additive true pending ``total`` and ``truncated: true`` when the queue
        holds more pending items than were returned.
        """
        from novafabric.kg.review_queue import HumanReviewQueueWriter

        q = HumanReviewQueueWriter(db_path=_queue_db_path())
        try:
            items = q.list_pending(limit=limit)
            total = q.count_pending()
        finally:
            q.close()
        return {
            "ok": True,
            "count": len(items),
            "items": [i.model_dump(mode="json") for i in items],
            "total": total,
            "truncated": total > len(items),
        }

    @app.get("/api/kg/entity-queue/stats", dependencies=[Depends(verify_token)])
    async def kg_entity_queue_stats_endpoint() -> dict[str, Any]:
        """Return pending/approved/rejected counts for the entity review queue."""
        from novafabric.kg.review_queue import HumanReviewQueueWriter

        q = HumanReviewQueueWriter(db_path=_queue_db_path())
        try:
            stats = q.stats()
        finally:
            q.close()
        return {"ok": True, **stats}

    def _no_pending_review_item(item_id: str) -> HTTPException:
        return HTTPException(status_code=404, detail=f"no pending review item {item_id!r}")

    @app.post("/api/kg/entity-queue/{item_id}/approve")
    @record_call(
        "kg_entity_approve",
        lambda call: (
            named(call, "item_id"),
            nova_argv(
                "nova kg entity-queue approve", str(call["item_id"]),
                options=[("--canonical", gap("canonical"))],
            ),
        ),
    )
    async def kg_entity_queue_approve_endpoint(
        item_id: str,
        body: dict[str, Any] = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Approve a review item.  Body: {canonical: str}.

        ``resolved_by`` is the calling token; a value in the body is ignored.
        404 when no pending item has this id.
        """
        require_types(body, strings=("canonical",))
        canonical = body.get("canonical", "")
        if not canonical:
            raise HTTPException(status_code=422, detail="canonical is required")
        from novafabric.kg.review_queue import HumanReviewQueueWriter

        q = HumanReviewQueueWriter(db_path=_queue_db_path())
        try:
            changed = q.approve(item_id, canonical=canonical, resolved_by=f"serve:{actor_fp}")
        finally:
            q.close()
        if not changed:
            raise _no_pending_review_item(item_id)
        return {"ok": True, "item_id": item_id, "canonical": canonical}

    @app.post("/api/kg/entity-queue/{item_id}/reject")
    @record_call(
        "kg_entity_reject",
        lambda call: (
            named(call, "item_id"),
            nova_argv("nova kg entity-queue reject", str(call["item_id"])),
        ),
    )
    async def kg_entity_queue_reject_endpoint(
        item_id: str,
        body: dict[str, Any] = Body(default={}),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Reject a review item.

        ``resolved_by`` is the calling token; a request body is ignored.
        404 when no pending item has this id.
        """
        from novafabric.kg.review_queue import HumanReviewQueueWriter

        q = HumanReviewQueueWriter(db_path=_queue_db_path())
        try:
            changed = q.reject(item_id, resolved_by=f"serve:{actor_fp}")
        finally:
            q.close()
        if not changed:
            raise _no_pending_review_item(item_id)
        return {"ok": True, "item_id": item_id, "status": "rejected"}

    # ---------- v0.19.0: run utilities ----------

    @app.get("/api/admin/new-run-id", dependencies=[Depends(verify_token)])
    async def new_run_id_endpoint() -> dict[str, Any]:
        """Generate a fresh ULID for use as NOVAFABRIC_GLOBAL_RUN_ID (cap-007 FR-27)."""
        from novafabric.capsule.ulid_util import new_ulid
        run_id = new_ulid()
        return {
            "run_id": run_id,
            "env_var": "NOVAFABRIC_GLOBAL_RUN_ID",
            "cli_cmd": f"NOVAFABRIC_GLOBAL_RUN_ID={quote(run_id)} nova capture --emit-spool ...",
            "note": (
                "nova capture puts this ID on its --emit-spool events."
                " It does not record it in the capsule."
            ),
        }

    @app.get("/api/runs/{run_id}/children", dependencies=[Depends(verify_token)])
    async def get_run_children_endpoint(run_id: str, request: Request) -> dict[str, Any]:
        """Return parent capsule metadata + list of child capsule summaries."""
        parent_dir = capsule_dir / _require_path_segment(run_id, "run_id")
        if not parent_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"Capsule directory not found: {run_id}")
        parent_dir = hold_capsule(
            _refuse_top_level_links(_confine_capsule_root(parent_dir, capsule_dir))
        )
        from novafabric._capsule_manifest import (  # noqa: PLC0415
            CapsuleManifestError,
            read_capsule_manifest,
        )

        scan = _lineage_scan(request)

        def _read_parent() -> tuple[Any, Any]:
            # A sealed capsule's status is its signed payload's (ADR-0251), never an
            # unsealed capsule.yaml / capsule.json placed beside the seal.
            try:
                parent_manifest = read_capsule_manifest(parent_dir, operation="nova serve")
            except CapsuleManifestError as exc:
                detail = client_error_text(
                    exc, where="run children", message="Cannot parse manifest", run_id=run_id
                )
                raise HTTPException(status_code=422, detail=detail) from exc
            if parent_manifest is None:
                raise HTTPException(
                    status_code=422, detail=f"Cannot parse manifest: no manifest in {run_id}"
                )
            # Only these two are kept: a parsed manifest takes much memory.
            return parent_manifest.data.get("status"), parent_manifest.data.get("exit_code")

        def _find_children() -> list[tuple[Path, Any]]:
            found: list[tuple[Path, Any]] = []
            # A sibling is listed only as a real directory, and each file is read
            # without following a link (iter_capsule_dirs / read_capsule_text_or_none).
            for child_dir in iter_capsule_dirs(capsule_dir, markers=("lineage.jsonl",)):
                if child_dir.name == parent_dir.name:
                    continue
                for rec, size in scan.records(child_dir):
                    if rec.get("parent_run_id") != run_id and rec.get("parent_id") != run_id:
                        continue
                    try:
                        scan.keep(size)
                    except LineageAnswerTooLargeError as exc:
                        raise _lineage_too_large(exc, run_id) from exc
                    found.append((child_dir, rec.get("edge_type")))
                    break
            return found

        def _read_children(
            found: list[tuple[Path, Any]],
        ) -> tuple[list[dict[str, Any]], list[Path]]:
            children: list[dict[str, Any]] = []
            listed_dirs: list[Path] = []
            for child_dir, edge_type in found:
                try:
                    child = read_capsule_manifest(child_dir, operation="nova serve")
                    if child is not None:
                        children.append({
                            "run_id": child_dir.name,
                            "status": child.data.get("status"),
                            "edge_type": edge_type,
                            "exit_code": child.data.get("exit_code"),
                        })
                        listed_dirs.append(child_dir)
                except CapsuleManifestError:
                    children.append({
                        "run_id": child_dir.name,
                        "status": "unknown",
                        "edge_type": edge_type,
                        "exit_code": None,
                    })
                    listed_dirs.append(child_dir)
                except Exception:  # noqa: BLE001 - one unreadable run is not listed
                    continue
            return children, listed_dirs

        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        async with off_loop.manifest_turn(request, parent_dir):
            status, exit_code = await off_loop.in_thread(_read_parent)
            parent_seal = await off_loop.in_thread(broken_seal, parent_dir)
            found = await off_loop.in_thread(_find_children)
        children: list[dict[str, Any]] = []
        listed_dirs: list[Path] = []
        invalid: set[str] = set()
        if found:
            # A turn of its own: the children may be large where the parent is not.
            async with off_loop.manifest_turn(request, *(d for d, _ in found)):
                children, listed_dirs = await off_loop.in_thread(_read_children, found)
                invalid = await _seal_invalid_dirs(listed_dirs)
        for row, child_dir in zip(children, listed_dirs, strict=True):
            if str(child_dir) in invalid:
                row[SEAL_INVALID_FIELD] = True

        return {
            "run_id": run_id,
            "status": encodable(status),
            "exit_code": encodable(exit_code),
            "child_count": len(children),
            "children": encodable(children),
            "skipped_lines": scan.skipped_lines,
            **parent_seal.fields(),
        }

    @app.post("/api/runs/{run_id}/validate-distributed", dependencies=[Depends(verify_token)])
    async def validate_distributed_endpoint(run_id: str, request: Request) -> dict[str, Any]:
        """Validate a distributed parent capsule + its workers (nova run validate-distributed)."""
        parent_dir = capsule_dir / _require_path_segment(run_id, "run_id")
        if not parent_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"Capsule directory not found: {run_id}")
        parent_dir = hold_capsule(
            _refuse_top_level_links(_confine_capsule_root(parent_dir, capsule_dir))
        )
        try:
            from novafabric.capsule.validator import DistributedCapsuleValidator
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/runs/{run_id}/validate-distributed"),
            ) from exc
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        await _hold_files_to_limits(parent_dir, request, ["capsule.json"])
        # A read: the validator's answer stands, and says when the seal does not verify.
        seal = (await asyncio.to_thread(broken_seal, parent_dir)).fields()
        try:
            validator = DistributedCapsuleValidator(parent_dir)
            result = await off_loop.one_at_a_time(validator.validate_distributed, run_id)
            return {
                "ok": result.exit_code == 0,
                "status": result.status,
                "message": result.message,
                "exit_code": result.exit_code,
                "run_id": run_id,
                **seal,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "status": "ERROR",
                "message": client_error_text(exc, where="distributed capsule validation"),
                "exit_code": 1, "run_id": run_id, **seal,
            }

    # ---------- v0.27.0: capsule delete ----------

    @app.delete("/api/runs/{run_id}", dependencies=[Depends(verify_token)])
    @record_refusal(
        "capsule_delete",
        about_refusal.delete_run,
        also=("capsule_delete_refused", "capsule_delete_failed"),
        named_as=about_refusal.delete_outcome,
        unrecordable="handler",
    )
    async def delete_run_endpoint(
        run_id: str,
        force: bool = Query(False),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Delete a capsule directory, subject to legal holds and retention policy.

        ``force`` skips the retention-window check only, as ``nova capsule delete --force``.
        """
        # ADR-0206 P2: the governed pipeline shared with ``DELETE /v0/capsules``
        # — holds (always win, even with force), WORM, retention policy, NovaSeal
        # seal, then a recoverable capsule + runs-cache delete (see
        # capsule_delete.execute_delete).
        from novafabric.server import capsule_delete  # noqa: PLC0415

        # Off the event loop: purging the knowledge graph takes seconds.
        return await capsule_delete.in_delete_thread(
            functools.partial(_delete_run, run_id, force, actor_fp)
        )

    @contextmanager
    def _nothing_deleted_yet(run_id: str) -> Iterator[None]:
        """Name a full or read-only store while a delete has changed nothing (507 / 503)."""
        from novafabric.server.errors import StorageWriteError  # noqa: PLC0415

        try:
            yield
        except (OSError, sqlite3.Error) as exc:
            refused = StorageWriteError.of(exc, deleting=True)
            if refused is None:
                raise
            logger.warning(
                "delete of %r refused, no room or no write access: %s", run_id, exc
            )
            raise HTTPException(
                status_code=refused.status_code, detail=f"{refused.code}: {refused}"
            ) from exc

    def _refused_run_delete(
        exc: Any, run_id: str, force: bool, actor_fp: str
    ) -> HTTPException:
        """Audit the refusal *exc* (a ``DeleteBlockedError``); return the 409 to raise."""
        from novafabric.server import capsule_delete  # noqa: PLC0415

        audit.append(
            action="capsule_delete_refused",
            args={"run_id": run_id, "code": exc.code, "force": force, **exc.details},
            cli_equivalent=nova_command(
                "nova capsule delete", run_id, options=[("--registry", "default")]
            ),
            actor_token_fp=actor_fp,
            result="refused",
            error=str(exc),
        )
        capsule_delete.audit_index_event(
            True,
            actor_fp,
            run_id,
            {"requested": [run_id], "refusals": [
                {"run_id": run_id, "code": exc.code, "details": exc.details}
            ]},
        )
        # Lead with the stable refusal code, like delete_inconsistent_pending, so a
        # client can branch on it without parsing the prose.
        hold_ids = exc.details.get("hold_ids")
        message, _ = delete_refusal(exc, run_id=run_id)
        detail = f"{exc.code}: {message}"
        if hold_ids:
            detail = f"{detail} {hold_ids}"
        return HTTPException(status_code=409, detail=detail)

    def _delete_run(run_id: str, force: bool, actor_fp: str) -> dict[str, Any]:
        """The work of :func:`delete_run_endpoint`."""
        from novafabric._paths import dashboard_audit_path  # noqa: PLC0415
        from novafabric.retention.derived import (  # noqa: PLC0415
            drop_derived_rows,
            graph_entry,
            not_erased,
        )
        from novafabric.retention.external import ExternalStores  # noqa: PLC0415
        from novafabric.server import capsule_delete, capsule_index  # noqa: PLC0415
        from novafabric.server.errors import StorageWriteError  # noqa: PLC0415

        # One safe path segment, the same rule as DELETE /v0/capsules and every
        # other run route: never ``.``, ``..``, a separator, NUL or a control
        # character, so the id can only name a direct child of the capsule dir.
        if not capsule_delete.is_valid_run_id(run_id):
            raise HTTPException(status_code=400, detail="invalid run_id")
        try:
            safe_child(capsule_dir, run_id, field="run_id")  # as nova server: no linked entry
        except (UnsafePathSegmentError, PathEscapeError) as exc:
            raise HTTPException(status_code=400, detail=path_refusal(exc, field="run_id")) from exc
        with _nothing_deleted_yet(run_id):
            try:
                audit.check_openable()
            except (OSError, ValueError) as exc:
                if StorageWriteError.of(exc) is not None:
                    raise  # a full or read-only volume has its own answer
                logger.error(
                    "delete of %r refused, no audit log (%s)", run_id, type(exc).__name__
                )
                raise HTTPException(status_code=503, detail=UNWRITABLE) from None

        cap_dir = capsule_dir / run_id
        if not cap_dir.is_dir():
            stranded = capsule_delete.inconsistent_tombstones(capsule_dir, run_id)
            if stranded:
                # Same signal as DELETE /v0/capsules: a failed delete's rollback
                # failed, so the only copy is a never-reaped tombstone -- not 404.
                logger.error(
                    "capsule %r: the only copy is stranded at %s; rename it back to %s",
                    run_id, stranded[0], cap_dir,
                )
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"delete_inconsistent_pending: capsule '{run_id}' is absent from "
                        f"the store but a failed delete left its only copy as "
                        f"{stranded[0].name} in the store's tombstone directory; rename "
                        f"it back to '{run_id}' beside the other capsules."
                    ),
                )
        # A delete that was killed left the capsule aside: it is put back for the
        # checks below, and moved aside again if one refuses.
        with (
            _nothing_deleted_yet(run_id),
            capsule_delete.interrupted_delete_restored(capsule_dir, run_id),
        ):
            if not cap_dir.is_dir():
                raise HTTPException(status_code=404, detail=f"Capsule not found: {run_id}")

            try:
                with capsule_delete.held_for_delete(cap_dir) as identity:
                    capsule_delete.check_deletable(
                        capsule_dir,
                        run_id,
                        retention_window=not force,
                        locations=hold_locations,
                    )
                    graph = graph_entry(cap_dir)  # before the delete moves it
            except CapsuleRootChangedError as exc:
                logger.warning("delete of %r refused: %s", run_id, exc)
                audit.append(
                    action="capsule_delete_refused",
                    args={"run_id": run_id, "code": "run_changed", "force": force},
                    cli_equivalent=nova_command(
                        "nova capsule delete", run_id, options=[("--registry", "default")]
                    ),
                    actor_token_fp=actor_fp,
                    result="refused",
                    error=str(exc),
                )
                raise HTTPException(
                    status_code=409, detail=f"run_changed: {RUN_CHANGED}"
                ) from exc
            except capsule_delete.DeleteBlockedError as exc:
                raise _refused_run_delete(exc, run_id, force, actor_fp) from exc

        kept: list[str] = []  # local stores that keep rows of the run
        external = ExternalStores(actor=actor_fp, locations=hold_locations)
        with _nothing_deleted_yet(run_id):
            conn = capsule_index.open_index(_db_path)
        try:
            outcome = capsule_delete.execute_delete(
                capsule_dir,
                run_id,
                conn,
                actor=actor_fp,
                drop_rows=functools.partial(
                    drop_derived_rows, run_id, cap_dir, _db_path, graph=graph, left=kept,
                    external=external,
                ),
                audit_path=dashboard_audit_path(),
                identity=identity,
                locations=hold_locations,
            )
        except capsule_delete.DeleteBlockedError as exc:  # a hold placed since the checks
            raise _refused_run_delete(exc, run_id, force, actor_fp) from exc
        except capsule_delete.DeleteFailedError as exc:
            try:
                audit.append(
                    action="capsule_delete_failed",
                    args={"run_id": run_id, "code": exc.code, **exc.details},
                    cli_equivalent=nova_command(
                        "nova capsule delete", run_id, options=[("--registry", "default")]
                    ),
                    actor_token_fp=actor_fp,
                    result="error",
                    error=str(exc),
                )
            except OSError as lost:  # often what made the delete fail: a full volume
                logger.error("delete of %r failed and is not in the audit log: %s", run_id, lost)
            if exc.code == "run_changed":
                raise HTTPException(
                    status_code=409, detail=f"run_changed: {RUN_CHANGED}"
                ) from exc
            refused = StorageWriteError.of_delete(exc)
            if refused is not None:
                raise HTTPException(
                    status_code=refused.status_code, detail=f"{refused.code}: {refused}"
                ) from exc
            # The message carries server paths and the wrapped OS / index error: keep the
            # stable code a client branches on, withhold the prose (it is in the log).
            raise HTTPException(
                status_code=500,
                detail=f"{exc.code}: "
                + withheld_text(str(exc), where=f"deleting capsule {run_id!r}"),
            ) from exc
        finally:
            conn.close()
        external.purge([run_id])  # only now: nothing restores the capsule any more
        left = not_erased(
            kept=[*kept, *external.found(run_id)], cleared=external.cleared(run_id)
        )
        partly: dict[str, Any] = {"not_erased": left} if left else {}
        note = f"Capsule {run_id} deleted"
        if outcome.residue:  # name only: the path is the server's
            partly["residue"] = Path(outcome.residue).name
            note += "; some of its bytes are still on disk"
        try:
            audit.append(
                action="capsule_delete",
                args={"run_id": run_id, "force": force, **partly},
                cli_equivalent=nova_command(
                    "nova capsule delete", run_id,
                    options=[("--registry", "default"), "--force" if force else None],
                ),
                actor_token_fp=actor_fp,
            )
        except OSError as lost:  # as DELETE /v0/capsules: it is gone, so say that
            reason = client_error_text(
                lost, where=f"deleting capsule {run_id!r}: the audit log"
            )
            detail = (
                "audit_append_failed: the capsule was deleted, but its audit entry "
                f"was not written: {reason}"
            )
            if outcome.residue:
                detail += "; some of its bytes are still on disk"
            if left:
                detail += f"; these stores may still hold the run: {', '.join(left)}"
            raise HTTPException(status_code=500, detail=detail) from lost
        finally:  # in the background: a scrub takes as long as the search index is big
            deferred_scrub.request(_db_path)
        return {"ok": True, "run_id": run_id, "note": note, **partly}

    # ---------- v0.20.0: unregister, doctor, policy test/explain, audit extensions ----------

    @app.delete(
        "/api/assets/{name:asset}/{version:asset_version}",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    @record_refusal(
        "unregister_asset",
        about_refusal.unregister,
    )
    @off_loop.writes_registry
    async def unregister_asset_endpoint(
        name: str,
        version: str,
        force: bool = False,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Hard-delete an asset from the registry (nova unregister)."""
        from novafabric.registry.service import (
            AssetNotFoundError,
            UnregisterBlockedError,
            unregister_asset,
        )
        args = {"name": name, "version": version, "force": force}
        cli_equivalent = nova_command(
            "nova unregister", f"{name}@{version}", options=["--force" if force else None]
        )

        def _refused(exc: Exception) -> None:
            audit.append(
                action="unregister_asset",
                args=args,
                cli_equivalent=cli_equivalent,
                actor_token_fp=actor_fp,
                result="error",
                error=str(exc),
            )

        try:
            snapshot = unregister_asset(name, version, actor=actor_fp, force=force, db_path=db_path)
        except AssetNotFoundError as exc:
            _refused(exc)
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except UnregisterBlockedError as exc:
            _refused(exc)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            _refused(exc)
            if isinstance(exc, StoredRecordError):
                raise
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="DELETE /api/assets/{name}/{version}"),
            ) from exc
        audit.append(
            action="unregister_asset",
            args=args,
            cli_equivalent=cli_equivalent,
            actor_token_fp=actor_fp,
        )
        return {"ok": True, "name": name, "version": version, "snapshot": snapshot}

    @app.get("/api/doctor", dependencies=[Depends(verify_token)])
    async def doctor_endpoint(request: Request) -> dict[str, Any]:
        """Run diagnostic checks on the NovaFabric installation (nova doctor)."""
        import shutil
        import sys

        full = full_paths(request)
        checks: list[dict[str, Any]] = []

        checks.append({
            "name": "capsule_dir",
            "ok": capsule_dir.is_dir(),
            "detail": shown_path(capsule_dir, full=full),
        })

        try:
            from novafabric.registry.store import get_connection, init_schema
            conn = get_connection(db_path)
            init_schema(conn)
            row_count = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
            conn.close()
            checks.append({
                "name": "registry_db", "ok": True,
                "detail": f"{row_count} asset{'' if row_count == 1 else 's'}",
                "db_path": shown_path(db_path or _nf_paths.registry_db_path(), full=full),
            })
        except Exception as exc:  # noqa: BLE001
            detail = client_error_text(exc, where="the registry check")
            checks.append({"name": "registry_db", "ok": False, "detail": detail})

        try:
            from novafabric.lineage._store import LineageStore
            ls = LineageStore(db_path=db_path)
            edge_count = ls._conn.execute("SELECT COUNT(*) FROM lineage_edges").fetchone()[0]
            checks.append({
                "name": "lineage_store", "ok": True,
                "detail": f"{edge_count} edge{'' if edge_count == 1 else 's'}",
            })
        except Exception as exc:  # noqa: BLE001
            detail = client_error_text(exc, where="the lineage store check")
            checks.append({"name": "lineage_store", "ok": False, "detail": detail})

        opa_bin = shutil.which("opa")
        checks.append({
            "name": "opa_binary", "ok": opa_bin is not None,
            "detail": shown_path(opa_bin, full=full) if opa_bin else "not found",
        })

        checks.append(_novaseal_db_check(full))

        kg_path = _kg_db_path()
        if not kg_path.exists():
            checks.append({
                "name": "kg_store", "ok": False,
                "detail": "not initialised — run `nova kg init`",
            })
        else:
            try:
                status = await _kg_call("status")
                store_health = status.get("store_health", "unknown")
                edge_count_kg = status.get("edge_count", 0)
                left_out = _kg_left_out_fields().get("left_out_count", 0)
                checks.append({
                    "name": "kg_store",
                    "ok": store_health == "ok",
                    "detail": f"{store_health} · {edge_count_kg} edges"
                    + (f" · {left_out} capsule(s) left out" if left_out else ""),
                })
            except Exception as exc:  # noqa: BLE001
                detail = client_error_text(exc, where="the knowledge graph check")
                checks.append({"name": "kg_store", "ok": False, "detail": detail})

        checks.append({
            "name": "python_version",
            "ok": sys.version_info >= (3, 10),
            "detail": sys.version,
        })

        # ADR-0229 D1: the tenancy posture of every store in the read path.
        # Reported in single-tenant mode too, on purpose — that is the mode in
        # which the unsafe stores are harmless and therefore invisible, and an
        # operator deciding whether to deploy multi-tenant needs to read this
        # *before* they try. `ok` tracks the mode being honourable, not the
        # stores being scoped: single-tenant is a correct posture, and reporting
        # it as a failure would train operators to ignore the check.
        from novafabric.serve.tenancy import tenancy_posture  # noqa: PLC0415

        _posture = tenancy_posture()
        _blocking = _posture["blocking"]
        checks.append({
            "name": "tenancy_posture",
            "ok": _posture["mode"] == "single" or not _blocking,
            "detail": (
                f"mode={_posture['mode']}; multi_tenant_ready="
                f"{_posture['multi_tenant_ready']}"
                + (
                    f"; stores that cannot answer a tenant-scoped question: "
                    f"{', '.join(_blocking)}"
                    if _blocking
                    else ""
                )
            ),
            "tenancy": _posture,
        })

        # cap-003 (dual-object GDPR/WORM split, ADR-0066) compliance-posture
        # visibility. Informational only (`ok: True` either way — this check
        # never asserts the current posture is wrong, only makes it visible):
        # SCALE-ADR-003's hard blocking condition names an EU-GDPR legal-counsel
        # review before cap-003 may default active. Corrected 2026-07-30: the
        # default was flipped back to `false` (restoring that condition) after an
        # audit found it had been shipped `true` on a mis-citation — the previously
        # recorded "resolution" (ADR-0069, 2026-05-27) is a CTO/BDFL self-sign for a
        # *different* capability (cap-001's DEK crypto-shredding), whose own
        # reasoning (rejecting hash-based tombstones per EDPB 01/2025) argues
        # against, not for, cap-003's BLAKE3-hash approach. If this check reports
        # ACTIVE, an operator has explicitly set NOVA_CAP003_ENABLED=true — that is
        # still not backed by a EU-GDPR legal-counsel review of cap-003's own OQ-01.
        # Surfacing this in `nova doctor` / the dashboard's System Diagnostics panel
        # makes the actual posture visible to the operator/auditor rather than
        # buried in a source-code comment.
        cap003_enabled = os.getenv("NOVA_CAP003_ENABLED", "false").lower() == "true"
        checks.append({
            "name": "cap003_gdpr_legal_review",
            "ok": True,
            "detail": (
                "cap-003 (dual-object GDPR/WORM split) is "
                f"{'ACTIVE' if cap003_enabled else 'disabled'} on this deployment. "
                "SCALE-ADR-003 requires a EU-GDPR legal-counsel review of cap-003's "
                "own OQ-01 before this may be active; no such review has occurred. "
                "An operator has explicitly overridden the safe default "
                "(NOVA_CAP003_ENABLED=true); see SCALE-ADR-003."
                if cap003_enabled
                else "cap-003 (dual-object GDPR/WORM split) is disabled "
                "(NOVA_CAP003_ENABLED default is false — the mandatory safety gate "
                "until EU-GDPR legal counsel reviews OQ-01, SCALE-ADR-003)."
            ),
        })

        # Optional extras (`nova doctor --check-extras`, as data). The dashboard
        # reads this to show "not available here — <how to enable>" before a
        # feature fails, instead of after. Informational: it never changes `ok`
        # (a missing extra is a deliberate choice for most installs), and an
        # empty list means "not reported" (source checkout), not "missing".
        try:
            from novafabric.cli._extras import extras_status  # noqa: PLC0415

            extras = extras_status()
        except Exception:  # noqa: BLE001 — a diagnostic must not break doctor
            extras = []

        return {"ok": all(c["ok"] for c in checks), "checks": checks, "extras": extras}

    @app.post(
        "/api/policy/test",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(400, 401, 403, 413),
    )
    async def policy_test_endpoint(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        """Run the Rego test suite for the policy bundle (nova policy test).

        The packaged bundle is testable by any ``read`` credential. A
        request-chosen ``bundle_path`` is Rego the server did not ship, so it
        needs ``admin``, like ``policy_source`` on /api/policy/check.
        ``opa test`` runs sandboxed, in a worker thread, with a timeout.
        """
        import subprocess

        from novafabric.policy._bundle_tests import nothing_to_test
        from novafabric.policy._opa_sandbox import (
            OpaNotFoundError,
            OpaSandboxError,
            prepare,
            run_opa,
        )
        from novafabric.serve.authz import Scope, require_held_scope

        # A request-supplied bundle is confined to the read roots (serve.paths)
        # and passed on as an absolute resolved path, so it can never be read
        # by `opa` as a command-line flag either.
        requested = body.get("bundle_path")
        if requested:
            require_held_scope(
                request, Scope.admin, capability="run Rego tests from a chosen bundle_path"
            )
        confined_bundle = str(_confine_read(requested)) if requested else None

        try:
            from novafabric.policy._opa_engine import _get_bundle_default
            default_bundle = str(_get_bundle_default())
        except Exception:  # noqa: BLE001
            default_bundle = str(_nf_paths.nova_home() / "policy" / "bundle")

        bundle_path = confined_bundle or default_bundle
        full = full_paths(request)
        shown_bundle = shown_path(bundle_path, full=full)
        # opa exits 0 when it finds nothing to test: never answered as a pass.
        if why := await asyncio.to_thread(nothing_to_test, bundle_path):
            return {
                "ok": False, "exit_code": 2, "bundle_path": shown_bundle,
                "output": f"nothing was tested: {why} in {shown_bundle}",
            }
        try:
            sandbox = await asyncio.to_thread(prepare)
        except OpaNotFoundError:
            return {
                "ok": False, "backend": "stub",
                "reason": "OPA binary not found — install opa to run policy tests",
                "output": "",
            }
        except OpaSandboxError as exc:
            # The refusal can wrap an OSError naming the opa binary: logged, not returned.
            return {
                "ok": False, "exit_code": -1, "bundle_path": shown_bundle,
                "output": "opa sandbox unavailable, refusing to run: "
                + client_error_text(exc, where="preparing the opa sandbox"),
            }
        try:
            proc = await asyncio.to_thread(
                run_opa, sandbox, "test", [bundle_path, "--verbose"],
                timeout=_POLICY_OPA_TIMEOUT_S,
            )
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "bundle_path": shown_bundle,
                "output": shown_text(proc.stdout + proc.stderr, bundle_path, full=full),
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False, "exit_code": -1, "bundle_path": shown_bundle,
                "output": f"timed out after {_POLICY_OPA_TIMEOUT_S:g}s",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "exit_code": -1, "bundle_path": shown_bundle,
                "output": client_error_text(exc, where="opa test"),
            }

    @app.get(
        "/api/policy/recent-decisions",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(401, 403),
    )
    @off_loop.whole_handler
    def policy_recent_decisions_endpoint(
        limit: int = Query(default=50, ge=1, le=200),
        cursor: int | None = Query(
            default=None,
            ge=0,
            description="Byte-offset cursor from a previous response's next_cursor",
        ),
    ) -> dict[str, Any]:
        """Return recent decision IDs from the audit log for autocomplete.

        Bounded (ADR-0199): reads the audit log newest-first via
        ``audit.tail_lines`` — IO is O(page), never the whole file — and scans
        at most ``_POLICY_SCAN_CAP`` lines per request. ``next_cursor`` (a byte
        offset, same contract as /api/audit) resumes with strictly older lines;
        ``truncated`` is true when the scan stopped before the log start.
        """
        import json as _json

        from novafabric._paths import dashboard_audit_path  # noqa: PLC0415
        audit_path = dashboard_audit_path()
        if not audit_path.exists():
            return {"decision_ids": [], "next_cursor": None, "truncated": False}
        seen: list[str] = []
        scanned = 0
        next_cursor: int | None = None
        for off, raw in audit.tail_lines(audit_path, before_offset=cursor):
            scanned += 1
            try:
                entry = _json.loads(raw.decode("utf-8"))
                args = entry.get("args") or {}
                extra = entry.get("extra") or {}
                did = (
                    args.get("decision_id")
                    or extra.get("decision_id")
                    or entry.get("audit_id")
                )
                if did and did not in seen:
                    seen.append(did)
            except Exception:  # noqa: BLE001
                pass
            if len(seen) >= limit or scanned >= _POLICY_SCAN_CAP:
                if off > 0:
                    next_cursor = off
                break
        return {
            "decision_ids": seen,
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
        }

    @app.get(
        "/api/policy/explain",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(401, 403),
    )
    @off_loop.whole_handler
    def policy_explain_endpoint(
        request: Request,
        decision_id: str = Query(
            ...,
            pattern=_DECISION_ID_PATTERN,
            description="The exact decision id (or audit id) to look up; no prefixes",
        ),
        limit: int = Query(default=100, ge=1, le=1000),
        cursor: int | None = Query(
            default=None,
            ge=0,
            description="Byte-offset cursor from a previous response's next_cursor",
        ),
    ) -> dict[str, Any]:
        """Look up a past policy decision from the audit log (nova policy explain).

        Bounded (ADR-0199): matches are returned **newest-first** (this flipped
        from oldest-first when the whole-file scan was replaced by the O(page)
        ``audit.tail_lines`` reverse read). At most ``limit`` matches and at
        most ``_POLICY_SCAN_CAP`` scanned lines per request; resume older
        history with the byte-offset ``next_cursor`` (same contract as
        /api/audit). ``truncated`` is true when the scan stopped early.

        Requires the ``audit`` scope (it reads the audit trail). ``decision_id``
        is matched **exactly** against the entry's audit id or recorded
        decision id; an empty or wildcard id is rejected with 422.
        """
        # serve-03: a prefix match let ``?decision_id=`` return the whole log,
        # on a route that was classified ``read``.
        import json as _json

        from novafabric._paths import dashboard_audit_path  # noqa: PLC0415
        audit_path = dashboard_audit_path()
        if not audit_path.exists():
            return {
                "ok": False,
                "reason": "audit log not found",
                "entries": [],
                "count": 0,
                "next_cursor": None,
                "truncated": False,
            }
        matches: list[dict[str, Any]] = []
        scanned = 0
        next_cursor: int | None = None
        for off, raw in audit.tail_lines(audit_path, before_offset=cursor):
            scanned += 1
            try:
                entry = _json.loads(raw.decode("utf-8"))
                args = entry.get("args") or {}
                extra = entry.get("extra") or {}
                if decision_id in (
                    entry.get("audit_id"),
                    args.get("decision_id"),
                    extra.get("decision_id"),
                ):
                    matches.append(entry)
            except Exception:  # noqa: BLE001
                pass
            if len(matches) >= limit or scanned >= _POLICY_SCAN_CAP:
                if off > 0:
                    next_cursor = off
                break
        return {
            "ok": True,
            "decision_id": decision_id,
            "entries": shown_record(matches, full=full_paths(request)),
            "count": len(matches),
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
        }

    @app.get("/api/compliance/audit/coverage", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def compliance_audit_coverage_endpoint(
        request: Request,
        profile: str = "nist-ai-rmf",
        threshold: float = 0.8,
    ) -> dict[str, Any]:
        """Per-control coverage analysis for the local capsule store (nova audit coverage)."""
        try:
            from novafabric.compliance.audit.loader import load_profile_confined
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/audit/coverage"),
            ) from exc
        try:
            ctrl_profile = load_profile_confined(_profile_arg(profile), capsule_dir=capsule_dir)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=_profile_refusal_text(exc)) from exc
        try:
            # The server's own capsule store, not <its parent>/capsules (serve-05).
            report = _audit_scan(
                {"data_dir": capsule_dir.parent, "profile": ctrl_profile,
                 "capsules_dir": capsule_dir},
                request,
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="audit scan")
            ) from exc
        return {
            "profile": profile,
            "overall_score": report.overall_score,
            "threshold": threshold,
            "threshold_met": report.overall_score >= threshold,
            "capsule_count": report.capsule_count,
            "total_controls": report.total_controls,
            "covered_controls": report.covered_controls,
            "partial_controls": report.partial_controls,
            "missing_controls": report.missing_controls,
            "not_captured_controls": report.not_captured_controls,
            "coverages": [cov.model_dump(by_alias=True) for cov in report.coverages],
            "status_meaning": report.status_meaning,
            # Additive. ``threshold_met`` keeps meaning "score >= threshold"; the gate a
            # caller acts on (the CLI's exit code) is ``gate_passed``: that AND no BLOCKING
            # finding, so a capsule whose .seal fails verification does not pass. A
            # ``seal_unbound`` finding is listed here and never gates.
            "findings": [f.model_dump() for f in report.findings],
            "gate_passed": report.overall_score >= threshold and not report.blocking_findings,
        }

    @app.post("/api/compliance/audit/bundle", dependencies=[Depends(verify_token)])
    @record_call(
        "export_audit_bundle",
        lambda call: (
            named(call.get("body"), "profile", "allow_unsafe_skips"),
            nova_argv(
                "nova audit bundle",
                options=[
                    ("--profile", sent(call, "profile") or "nist-ai-rmf"),
                    _waiver_flag(call),
                ],
            ),
        ),
    )
    @off_loop.whole_handler
    def compliance_audit_bundle_endpoint(
        request: Request, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Export a compliance evidence bundle as base64-encoded ZIP (nova audit bundle)."""
        import io
        import json as _json
        import zipfile

        try:
            from novafabric.compliance.audit.bundle import (
                AuditBundleTooLargeError,
                collect_evidence,
            )
            from novafabric.compliance.audit.loader import load_profile_confined
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/audit/bundle"),
            ) from exc
        require_types(body, strings=("profile",), booleans=("allow_unsafe_skips",))
        _require_waiver_scope(request, body)
        profile = body.get("profile", "nist-ai-rmf")
        try:
            ctrl_profile = load_profile_confined(_profile_arg(profile), capsule_dir=capsule_dir)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=_profile_refusal_text(exc)) from exc
        try:
            # The server's own capsule store, not <its parent>/capsules (serve-05).
            report = _audit_scan(
                {"data_dir": capsule_dir.parent, "profile": ctrl_profile,
                 "capsules_dir": capsule_dir},
                request,
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="audit scan")
            ) from exc

        # What `nova audit bundle` would hand over, or its refusal.
        from novafabric._capsule_fs import CapsuleEntryError
        from novafabric.compliance.export._redaction_gate import UnsafeSkipsExportError
        from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError

        try:
            # The bundle is built and sent from memory, with every file it carries.
            bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
            hidden: dict[str, int] | None = None if full_paths(request) else {}
            evidence = collect_evidence(
                capsule_dir,
                report,
                max_bytes=_byte_limit(bounds),
                hidden_left_out=hidden,
                allow_unsafe_skips=bool(body.get("allow_unsafe_skips")),
            )
        except UnsafeSkipsExportError as exc:
            detail = client_error_text(
                exc,
                where="POST /api/compliance/audit/bundle",
                run_id=exc.capsule_name,  # the caller named no run: say which one
                message=_UNREDACTED_REFUSAL,
            )
            raise HTTPException(status_code=409, detail=detail) from exc
        except AuditBundleTooLargeError as exc:
            detail = audit_bundle_too_large_detail(exc.limit, exc.found)
            raise HTTPException(status_code=413, detail=detail) from exc
        except CapsuleSealInvalidError as exc:
            # The directory name and reason code only: never the server's path.
            raise HTTPException(
                status_code=409,
                detail=f"capsule {exc.capsule_dir.name}: seal does not verify "
                f"({exc.reason}); not exported",
            ) from exc
        except CapsuleEntryError as exc:
            raise HTTPException(
                status_code=409,
                detail=client_error_text(exc, where="POST /api/compliance/audit/bundle"),
            ) from exc

        note = ""
        if hidden is not None:  # below admin
            evidence, note = shown_bundle(evidence, hidden)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            shown = shown_fields(
                report.model_dump(by_alias=True, mode="json"), "data_dir", full=hidden is None
            )
            zf.writestr("audit-report.json", _json.dumps(shown, indent=2))
            if note:
                zf.writestr("LEFT-OUT.txt", note)
            for arc_name, data in evidence:
                zf.writestr(arc_name, data)
        raw = buf.getvalue()
        filename = f"nova-audit-{profile}-{report.report_id[:8]}.zip"
        return {
            "ok": True,
            "profile": profile,
            "report_id": report.report_id,
            "overall_score": report.overall_score,
            "capsule_count": report.capsule_count,
            "filename": filename,
            "content_base64": base64.b64encode(raw).decode(),
            "size_bytes": len(raw),
            "findings": [f.model_dump() for f in report.findings],
            "status_meaning": report.status_meaning,
        }

    @app.post("/api/compliance/audit/verify", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def compliance_audit_verify_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        """Validate the structure of an audit report JSON-LD (nova audit verify).

        A schema check only, like the CLI: the report is not signed, and its score
        and seal flag are the report's own claims. ``valid`` means well-formed;
        ``checked`` says what was checked and ``note`` says what was not.
        """
        import json as _json

        from pydantic import ValidationError as _PydanticValidationError  # noqa: PLC0415

        try:
            from novafabric.compliance.audit.models import COVERED_MEANING, AuditReport
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/audit/verify"),
            ) from exc
        report_data = body.get("report")
        if not report_data:
            raise HTTPException(status_code=422, detail="report field required")
        if isinstance(report_data, str):
            try:
                report_data = _json.loads(report_data)
            except (ValueError, RecursionError) as exc:  # the caller's own JSON
                detail = client_error_text(
                    exc, where="audit report check", message="report is not valid JSON"
                )
                raise HTTPException(status_code=422, detail=detail) from exc
        note = (
            "Schema check only — the report is not signed. overall_score and "
            "claimed_evidence_seal_verified are claimed by the report, not re-checked "
            "here; nova audit map recomputes them."
        )
        try:
            report = AuditReport.model_validate(report_data)
            return {
                "ok": True, "valid": True,
                "checked": "schema",
                "report_id": report.report_id,
                "profile": report.profile_id,
                "overall_score": report.overall_score,
                "claimed_evidence_seal_verified": report.evidence_seal_verified,
                "note": note,
                "status_meaning": COVERED_MEANING,
                "errors": [],
            }
        except _PydanticValidationError as exc:  # what is wrong in the caller's own report
            problem = str(exc)
        except Exception as exc:  # noqa: BLE001
            problem = client_error_text(exc, where="audit report check")
        return {
            "ok": False, "valid": False, "checked": "schema", "note": note,
            "errors": [problem],
        }

    # ---------- Assurance — OWASP LLM evidence report (E-10 / nova assure) ----------

    @app.get("/api/assure/{run_id}", dependencies=[Depends(verify_token)])
    async def api_assure(
        request: Request, run_id: str, capsule_path: str | None = None
    ) -> dict[str, Any]:
        """Run OWASP Top 10 for LLM evidence checks against a capsule.

        ``capsule_path`` is a bare run id or a directory path. A path must lie
        inside the server's read roots; anything else is refused (403) whether
        or not it exists.
        """
        # capsule_path was once read unconfined (Path(capsule_path)), an
        # existence oracle for any directory holding a capsule.yaml.
        not_found = {
            "ok": False,
            "backend": "stub",
            "reason": f"Capsule not found for run_id={run_id}",
        }
        try:
            if capsule_path:
                cap = await off_loop.in_thread(
                    _capsule_target, capsule_path, require_manifest=False
                )
            else:
                cap = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        except HTTPException as exc:
            if exc.status_code == 404:
                return not_found
            raise
        if not (cap / "capsule.yaml").is_file():
            return not_found
        await _hold_proof_to_limits(cap, request)
        await _hold_to_run_limits(cap, request)

        try:
            from novafabric.assure.checker import AssuranceChecker
            # Off the event loop: the integrity check hashes every evidence file.
            report = await asyncio.to_thread(AssuranceChecker().check_all, cap)
            full = full_paths(request)
            body = shown_fields(
                encodable(report.model_dump(mode="json")), "capsule_path", full=full
            )
            return body if full else assurance_below_admin(body)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="assurance check")}

    # ---------- MCP supply-chain risk scanner (E-9 / nova mcp scan) ----------

    async def unique_manifest_keys(request: Request) -> None:
        # The body model arrives parsed, so a repeated key is gone from it. These
        # are the bytes the framework already read and parsed (size capped).
        from novafabric.mcp_scanner.scanner import (  # noqa: PLC0415
            ManifestError,
            refuse_repeated_keys,
        )

        try:
            refuse_repeated_keys(await request.body())
        except ManifestError as exc:
            detail = client_error_text(exc, where="MCP manifest check", message=str(exc))
            raise HTTPException(status_code=422, detail=detail) from exc

    mcp_checks = [Depends(verify_token), Depends(unique_manifest_keys)]

    @app.post("/api/mcp/scan", dependencies=mcp_checks)
    async def api_mcp_scan(body: MCPScanRequest = Body(...)) -> dict[str, Any]:
        """Scan an MCP server manifest for OWASP LLM supply-chain risks."""
        try:
            from novafabric.mcp_scanner.scanner import RiskScanner
            scanner = RiskScanner()
            report = scanner.scan(body.manifest)
            return report.model_dump_report()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="MCP scan")}

    # ---------- MCP risk-report (nova mcp risk-report — structured OWASP report) ----------

    @app.post("/api/mcp/risk-report", dependencies=mcp_checks)
    @off_loop.whole_handler
    def mcp_risk_report_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Generate a structured OWASP LLM risk report for an MCP manifest.

        Mirrors ``nova mcp risk-report``.
        """
        manifest: dict[str, Any] = body.get("manifest", {})
        if not manifest:
            raise HTTPException(status_code=422, detail="manifest is required")
        try:
            import json as _json  # noqa: PLC0415
            import tempfile  # noqa: PLC0415
            from pathlib import Path as _Path  # noqa: PLC0415

            from novafabric.mcp_scanner.scanner import RiskScanner  # noqa: PLC0415
            scanner = RiskScanner()
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tf:
                _json.dump(manifest, tf)
                tmp_path = _Path(tf.name)
            try:
                report = scanner.scan_file(tmp_path)
            finally:
                tmp_path.unlink(missing_ok=True)
            return {"ok": True, **report.model_dump_report()}
        except ImportError as exc:
            return {
                "ok": False,
                "note": "MCP scanner not available: "
                + client_error_text(exc, where="MCP risk report"),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "note": client_error_text(exc, where="MCP risk report")}

    # ---------- Adapter registry (ecosystem adapters — E-5..E-8 + v0.26.0) ----------
    #
    # `extra` is a real `[project.optional-dependencies]` name or None. It used
    # to hold the framework's own PyPI name for most rows ("langgraph",
    # "crewai", ...), which the Capture tab rendered as `novafabric[<extra>]` —
    # an install hint for nine extras that do not exist. `package` is what a
    # user installs when there is no extra; `dists` are the distributions whose
    # presence means the framework is installed (checked by metadata, never by
    # importing third-party code). A guard test pins `extra` to pyproject.

    KNOWN_ADAPTERS: list[dict[str, Any]] = [
        {
            "id": "langgraph",
            "module": "novafabric.adapters.langgraph",
            "function": "wrap",
            "framework": "LangGraph",
            "extra": None,
            "package": "langgraph",
            "dists": ("langgraph",),
        },
        {
            "id": "autogen",
            "module": "novafabric.adapters.autogen",
            "function": "wrap_agent",
            "framework": "AutoGen / pyautogen",
            "extra": None,
            # The distribution that ships `import autogen` (see the adapter).
            "package": "autogen",
            "dists": ("pyautogen", "ag2", "autogen"),
        },
        {
            "id": "crewai",
            "module": "novafabric.adapters.crewai",
            "function": "wrap_crew",
            "framework": "CrewAI",
            "extra": None,
            "package": "crewai",
            "dists": ("crewai",),
        },
        {
            "id": "dspy",
            "module": "novafabric.adapters.dspy",
            "function": "wrap_program",
            "framework": "DSPy",
            "extra": None,
            "package": "dspy-ai",
            "dists": ("dspy", "dspy-ai"),
        },
        {
            "id": "openai_agents",
            "module": "novafabric.adapters.openai_agents",
            "function": "register",
            "framework": "OpenAI Agents SDK",
            "extra": "openai-agents",
            "package": "openai-agents",
            "dists": ("openai-agents",),
        },
        {
            "id": "google_adk",
            "module": "novafabric.adapters.google_adk",
            "function": "make_plugin",
            "framework": "Google ADK",
            "extra": "google-adk",
            "package": "google-adk",
            "dists": ("google-adk",),
        },
        {
            "id": "bedrock_agentcore",
            "module": "novafabric.adapters.bedrock_agentcore",
            "function": "wrap_client",
            "framework": "AWS Bedrock AgentCore",
            "extra": "bedrock-agentcore",
            "package": "boto3",
            "dists": ("boto3",),
        },
        {
            "id": "a2a",
            "module": "novafabric.adapters.a2a",
            "function": "make_interceptor",
            "framework": "A2A SDK",
            "extra": "a2a",
            "package": "a2a-sdk",
            "dists": ("a2a-sdk",),
        },
        {
            "id": "llamaindex",
            "module": "novafabric.adapters.llamaindex",
            "function": "wrap_engine",
            "framework": "LlamaIndex",
            "extra": None,
            "package": "llama-index",
            "dists": ("llama-index-core", "llama-index"),
        },
        {
            "id": "pydantic_ai",
            "module": "novafabric.adapters.pydantic_ai",
            "function": "wrap_agent",
            "framework": "Pydantic AI",
            "extra": None,
            "package": "pydantic-ai",
            "dists": ("pydantic-ai-slim", "pydantic-ai"),
        },
        {
            "id": "haystack",
            "module": "novafabric.adapters.haystack",
            "function": "wrap_pipeline",
            "framework": "Haystack",
            "extra": None,
            "package": "haystack-ai",
            "dists": ("haystack-ai",),
        },
        {
            "id": "smolagents",
            "module": "novafabric.adapters.smolagents",
            "function": "wrap_agent",
            "framework": "Hugging Face smolagents",
            "extra": None,
            "package": "smolagents",
            "dists": ("smolagents",),
        },
        {
            # ADR-0306 slice 3 (experimental): the tool seam, not a run adapter.
            "id": "langchain_tools",
            "module": "novafabric.adapters.langchain_tools",
            "function": "wrap_tools",
            "framework": "LangChain / LangGraph tools",
            "extra": None,
            "package": "langchain-core",
            "dists": ("langchain-core",),
        },
        {
            "id": "ray_core",
            "module": "novafabric.adapters.ray_core",
            "function": "capture_task",
            "framework": "Ray Core",
            "extra": None,
            "package": "ray",
            "dists": ("ray",),
        },
        {
            "id": "ray_serve",
            "module": "novafabric.adapters.ray_serve",
            "function": "capture_request",
            "framework": "Ray Serve",
            "extra": None,
            "package": "ray[serve]",
            "dists": ("ray",),
        },
        {
            "id": "ray_train",
            "module": "novafabric.adapters.ray_train",
            "function": "capture_train_worker",
            "framework": "Ray Train",
            "extra": None,
            "package": "ray",
            "dists": ("ray",),
        },
    ]

    def _any_dist_installed(dists: tuple[str, ...]) -> bool:
        for name in dists:
            try:
                importlib_metadata.distribution(name)
            except importlib_metadata.PackageNotFoundError:
                continue
            return True
        return False

    @app.get("/api/adapters", dependencies=[Depends(verify_token)])
    async def api_adapters() -> dict[str, Any]:
        """List registered Nova framework adapters with availability flags."""
        # The docstring is the OpenAPI description (api/openapi-dashboard.yaml is
        # drift-checked), so the fields are explained here: `available` means the
        # NovaFabric adapter module ships in this install; `framework_installed`
        # means the framework it wraps is installed too; `install` is the exact
        # command that installs what is missing.
        from novafabric.cli._extras import install_command  # noqa: PLC0415

        result = []
        for adapter in KNOWN_ADAPTERS:
            spec = importlib.util.find_spec(adapter["module"])
            extra = adapter["extra"]
            public = {k: v for k, v in adapter.items() if k != "dists"}
            result.append({
                **public,
                "available": spec is not None,
                "framework_installed": _any_dist_installed(adapter["dists"]),
                "install": (
                    install_command(extra) if extra else f"pip install {adapter['package']}"
                ),
            })
        return {"adapters": result, "count": len(result)}

    # ---------- EU AI Act / Regulatory export endpoints (v0.34.0) ----------

    @app.get("/api/compliance/euaiact/status", dependencies=[Depends(verify_token)])
    async def euaiact_status_endpoint() -> dict[str, Any]:
        """Return EU AI Act Art.12 compliance configuration (ADR-0076)."""
        try:
            from novafabric.compliance.euaiact import EuAiActConfig  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="GET /api/compliance/euaiact/status"),
            ) from exc
        try:
            cfg = EuAiActConfig()
            return {
                "ok": True,
                "high_risk": cfg.high_risk,
                "provider_mode": cfg.provider_mode,
                "retention_months": cfg.retention_months,
                "log_retention_floor_months": cfg.log_retention_floor_months,
                "documentation_retention_months": cfg.documentation_retention_months,
                "deadline": "2026-08-02",
                "note": "ADR-0076 — EU AI Act Art.12 compliance mode",
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="GET /api/compliance/euaiact/status"),
            ) from exc

    @app.post("/api/compliance/euaiact/export", dependencies=[Depends(verify_token)])
    @record_call(
        "export_euaiact",
        lambda call: (
            named(call.get("body"), "from_date", "to_date"),
            ["nova", "euaiact", "export"],
        ),
    )
    async def euaiact_export_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export EU AI Act Art.12 structured log records (ADR-0076)."""
        try:
            from novafabric.compliance.euaiact import (  # noqa: PLC0415
                EuAiActConfig,
                EuAiActExporter,
                skipped_summary,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/euaiact/export"),
            ) from exc
        require_types(body, strings=("from_date", "to_date"))
        cfg = EuAiActConfig()
        try:
            from_dt = _utc_bound(body.get("from_date"))
            to_dt = _utc_bound(body.get("to_date"), end_of_day=True)
        except (ValueError, OverflowError) as exc:
            detail = client_error_text(
                exc,
                where="EU AI Act export",
                message="invalid date format; use ISO 8601 (YYYY-MM-DD)",
            )
            raise HTTPException(status_code=422, detail=detail) from exc
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        try:
            from novafabric.diff._engine import ReadLimits  # noqa: PLC0415

            limits = None if bounds is None else ReadLimits(*bounds)
            exporter = EuAiActExporter(capsule_dir, limits=limits, say=whole_file_detail)
            # One at a time with the other run reads, and off the event loop.
            skipped: list[str] = []
            records = await asyncio.get_running_loop().run_in_executor(
                run_reads,
                copy_context().run,
                lambda: exporter.export(from_dt, to_dt, skipped=skipped),
            )
            partial = ("not_examined", "manifest_error", "capture_incomplete")
            incomplete = sum(1 for r in records if any(key in r for key in partial))
            return encodable_answer({
                **({"incomplete_records": incomplete} if incomplete else {}),
                **(
                    {"skipped_directories": skipped_summary(skipped, capsule_dir)}
                    if skipped
                    else {}
                ),
                "ok": True,
                "records": records,
                "count": len(records),
                "retention_months": cfg.retention_months,
                "log_retention_floor_months": cfg.log_retention_floor_months,
                "documentation_retention_months": cfg.documentation_retention_months,
                "mode": "provider" if cfg.provider_mode else "deployer",
            })
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/euaiact/export"),
            ) from exc

    @app.post("/api/compliance/export/rocrate", dependencies=[Depends(verify_token)])
    @record_call(
        "export_rocrate",
        lambda call: (
            named(call.get("body"), "run_id", "allow_unsafe_skips"),
            nova_argv(
                "nova export-rocrate",
                _folder_of(sent(call, "run_id")),
                options=[_waiver_flag(call)],
            ),
        ),
    )
    async def compliance_export_rocrate_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export a capsule as W3C RO-Crate v1.1 ZIP (base64-encoded)."""
        import tempfile  # noqa: PLC0415

        require_types(body, booleans=("allow_unsafe_skips",))
        _require_waiver_scope(request, body)
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        try:
            from novafabric.compliance.export._redaction_gate import (  # noqa: PLC0415
                UnsafeSkipsExportError,
            )
            from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
                CapsuleSealInvalidError,
            )
            from novafabric.compliance.export.ro_crate import (  # noqa: PLC0415
                RoCrateTooLargeError,
                export_ro_crate,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/rocrate"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_proof_to_limits(cap_dir, request)
        await _hold_to_run_limits(cap_dir, request)
        full = full_paths(request)
        # The crate is built and sent from memory, with every file it packs.
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        if bounds is not None:
            size = await asyncio.to_thread(_crate_bytes, cap_dir, hidden=full)
            if size > bounds[1]:
                detail = rocrate_too_large_detail(bounds[1], size)
                raise HTTPException(status_code=413, detail=detail)


        def build_zip() -> tuple[str, int]:
            """The crate in base64 and its size. Blocking: runs off the event loop."""
            with tempfile.TemporaryDirectory() as tmp:
                zip_path = Path(tmp) / f"{cap_dir.name}.rocrate.zip"
                export_ro_crate(
                    cap_dir,
                    zip_path,
                    shown_manifest=functools.partial(shown_manifest_text, full=full),
                    leave_out_hidden=not full,
                    allow_unsafe_skips=bool(body.get("allow_unsafe_skips")),
                    max_bytes=None if bounds is None else bounds[1],
                )
                zip_bytes = zip_path.read_bytes()
            return base64.b64encode(zip_bytes).decode(), len(zip_bytes)

        try:
            try:
                zip_base64, size_bytes = await asyncio.get_running_loop().run_in_executor(
                    rocrate_exports, copy_context().run, build_zip
                )
            except RoCrateTooLargeError as exc:  # it grew since it was measured
                assert bounds is not None
                detail = rocrate_too_large_detail(bounds[1], bounds[1] + 1)
                raise HTTPException(status_code=413, detail=detail) from exc
            except CapsuleEntryError as exc:
                detail = client_error_text(
                    exc,
                    where="RO-Crate export",
                    run_id=run_id,
                    message=(
                        "the capsule holds a symbolic link, which an export never follows"
                        if isinstance(exc, CapsuleLinkError)
                        else "a capsule file cannot be used; not exported"
                    ),
                )
                raise HTTPException(status_code=422, detail=detail) from exc
            return {
                "ok": True,
                "run_id": run_id,
                "filename": f"{cap_dir.name}.rocrate.zip",
                "zip_base64": zip_base64,
                "size_bytes": size_bytes,
                "note": "W3C RO-Crate v1.1 — decode zip_base64 to download",
            }
        except HTTPException:
            raise
        except CapsuleSealInvalidError as exc:
            # The directory name and reason code only: never the server's path.
            raise HTTPException(
                status_code=409,
                detail=f"capsule {cap_dir.name}: seal does not verify ({exc.reason}); "
                "not exported",
            ) from exc
        except UnsafeSkipsExportError as exc:
            detail = client_error_text(
                exc,
                where="RO-Crate export",
                run_id=run_id,
                message=_UNREDACTED_REFUSAL,
            )
            raise HTTPException(status_code=409, detail=detail) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/rocrate"),
            ) from exc

    @app.post("/api/lineage/export-prov", dependencies=[Depends(verify_token)])
    @record_call("export_prov", _of_run("nova lineage export-prov"))
    async def lineage_export_prov_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export W3C PROV-JSON lineage document for a capsule."""
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        try:
            from novafabric.compliance.export.prov_json import (  # noqa: PLC0415
                LineageLineRefusedError,
                export_prov_json,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/lineage/export-prov"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cap_dir, request)
        try:
            doc = await off_loop.one_at_a_time(export_prov_json, cap_dir)
            skipped = await off_loop.in_thread(count_skipped_lines, cap_dir, "lineage.jsonl")
            return {
                "ok": True,
                "run_id": run_id,
                "document": doc,
                "skipped_lines": sum(skipped.values()),
                "note": "W3C PROV-JSON lineage export",
            }
        except LineageLineRefusedError as exc:
            # The message is ours: a line number and a field name, no path.
            raise HTTPException(
                status_code=422,
                detail=client_error_text(
                    exc, where="POST /api/lineage/export-prov", message=str(exc)
                ),
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/lineage/export-prov"),
            ) from exc

    @app.post("/api/compliance/export/c2pa", dependencies=[Depends(verify_token)])
    @record_call("export_c2pa", _of_run("nova export-c2pa"))
    async def compliance_export_c2pa_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export C2PA v2.3 manifest for a capsule (ADR-0074 / EU AI Act Art.50)."""
        import tempfile  # noqa: PLC0415

        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        require_types(body, booleans=("include_training_mining",))
        include_training_mining: bool = bool(body.get("include_training_mining", False))
        try:
            from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
                CapsuleSealInvalidError,
            )
            from novafabric.evidence.c2pa_exporter import export_c2pa  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/c2pa"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cap_dir, request)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "c2pa-manifest.json"

                def _c2pa() -> Any:
                    export_c2pa(
                        cap_dir, out_path, include_training_mining=include_training_mining
                    )
                    return json.loads(out_path.read_text())

                manifest = await off_loop.one_at_a_time(_c2pa)
            return encodable_answer({
                "ok": True,
                "run_id": run_id,
                "manifest": manifest,
                "note": "C2PA v2.3 — ADR-0074 / EU AI Act Art.50",
            })
        except CapsuleSealInvalidError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"capsule {cap_dir.name}: seal does not verify ({exc.reason}); "
                "not exported",
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/c2pa"),
            ) from without_document(exc)

    # ---------- GDPR RoPA export (nova export-ropa — cap-007) ----------

    @app.post("/api/compliance/export/ropa", dependencies=[Depends(verify_token)])
    @record_call(
        "export_ropa",
        _of_run("nova export-ropa", options=[("--output", gap("output"))]),
    )
    async def compliance_export_ropa_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export GDPR Art.30 Records of Processing Activities (RoPA) — nova export-ropa."""
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        require_types(body, strings=("controller_name", "controller_contact"))
        controller_name: str = body.get("controller_name", "")
        controller_contact: str = body.get("controller_contact", "")
        try:
            from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
                CapsuleSealInvalidError,
            )
            from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/ropa"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(
            cap_dir,
            request,
            ["capsule.yaml", "redaction-manifest.json", "redaction_manifest.json"],
        )
        cfg: dict[str, str] = {}
        if controller_name:
            cfg["controller_name"] = controller_name
        if controller_contact:
            cfg["controller_contact"] = controller_contact
        try:
            exporter = GDPRRoPAExporter(operator_config=cfg)
            entry = await off_loop.one_at_a_time(exporter.build_ropa_entry, cap_dir)
            return encodable_answer({
                "ok": True,
                "run_id": run_id,
                "document": entry.model_dump(mode="json"),
                "completeness": entry.completeness,
                "missing_fields": entry.missing_fields,
                "note": "GDPR Art.30 Records of Processing Activities (RoPA)",
            })
        except CapsuleSealInvalidError as exc:
            raise HTTPException(
                status_code=409, detail=_seal_refusal_text(exc, "RoPA export")
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/ropa"),
            ) from exc

    # ---------- AI-SBOM export (nova export-aibom — cap-008) ----------

    @app.post("/api/compliance/export/aibom", dependencies=[Depends(verify_token)])
    @record_call("export_aibom", _of_run("nova export-aibom"))
    async def compliance_export_aibom_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export CycloneDX 1.7 AI-SBOM (ML-BOM) — nova export-aibom."""
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        try:
            from novafabric.compliance.export.aibom import AIBOMExporter  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/aibom"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_to_run_limits(cap_dir, request)
        try:
            exporter = AIBOMExporter()
            doc = await off_loop.one_at_a_time(exporter.build_aibom, cap_dir)
            return encodable_answer({
                "ok": True,
                "run_id": run_id,
                "bom_format": doc.bom_format,
                "serial_number": doc.serial_number,
                "component_count": len(doc.components),
                "skipped_lines": sum(doc.left_out.values()),
                "datasets_left_out": doc.datasets_left_out,
                "components_left_out": doc.components_left_out,
                "components": [
                    {
                        "type": c.type,
                        "name": c.name,
                        "version": c.version,
                        "description": c.description,
                        "licenses": c.licenses,
                        "properties": c.properties,
                    }
                    for c in doc.components
                ],
                "generated_at": doc.generated_at.isoformat(),
                "note": "CycloneDX 1.7 AI-SBOM (ML-BOM) — EU CRA SBOM duties from 2027-12-11",
            })
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/aibom"),
            ) from exc

    # ---------- NIST AI RMF export (nova export-nist-rmf — cap-009) ----------

    @app.post("/api/compliance/export/nist-rmf", dependencies=[Depends(verify_token)])
    @record_call(
        "export_nist_rmf",
        _of_run("nova export-nist-rmf", options=[("--output", gap("output"))]),
    )
    async def compliance_export_nist_rmf_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export NIST AI RMF 1.0 quantitative risk report — nova export-nist-rmf."""
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        try:
            from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/nist-rmf"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(
            cap_dir,
            request,
            [
                "capsule.yaml",
                "audit_coverage.json",
                "eval_result.json",
                "regression_report.json",
                "redaction-manifest.json",
                "redaction_manifest.json",
                "tool-permission-events.jsonl",
                "tool_permission_events.jsonl",
            ],
        )
        try:
            reporter = NISTAIRMFReporter()
            report = await off_loop.one_at_a_time(reporter.build_report, cap_dir)
            return encodable_answer({
                "ok": True,
                "run_id": run_id,
                "govern_score": report.govern_score,
                "map_score": report.map_score,
                "measure_score": report.measure_score,
                "manage_score": report.manage_score,
                "overall_score": report.overall_score,
                "risk_level": report.risk_level,
                "metrics": [m.model_dump(mode="json") for m in report.metrics],
                "missing_evidence": report.missing_evidence,
                "generated_at": report.generated_at.isoformat(),
                "note": "NIST AI RMF 1.0 (NIST AI 100-1) — cap-009",
            })
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/nist-rmf"),
            ) from exc

    # ---------- PII DEK crypto-shredding (nova pii erase — ADR-0069) ----------

    @app.post("/api/compliance/pii/erase", responses=documented_refusals(422))
    @_off_the_loop
    def compliance_pii_erase_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> Any:
        """Destroy a data subject's DEK — nova pii erase (experimental, --pii-subject PII)."""
        require_types(body, strings=("subject_id",), string_arrays=("capsule_ids",))
        subject_id: str = body.get("subject_id", "")
        if not subject_id:
            raise HTTPException(status_code=422, detail="subject_id is required")
        capsule_ids: list[str] = body.get("capsule_ids", []) or []
        from novafabric.pii.erasure_queue import (  # noqa: PLC0415
            DEFAULT_RETENTION_MONTHS,
            MAX_RETENTION_MONTHS,
            RETENTION_MONTHS_ENV,
            parse_retention_months,
            retention_months_from_env,
            retention_months_source,
        )

        requested = body.get("retention_months")
        try:
            # Typed and bounded: a negative or coerced value used to put the
            # Art.17(3)(b) window in the past, so erasure was never deferred.
            retention_months = parse_retention_months(
                requested, default=DEFAULT_RETENTION_MONTHS
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if requested is None:
            # The operator's window, as in `nova pii erase`. A value that cannot be
            # read is refused here: a destroyed key does not come back.
            try:
                retention_months = retention_months_from_env()
            except ValueError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=client_error_text(
                        exc,
                        where="POST /api/compliance/pii/erase",
                        message=(
                            f"{RETENTION_MONTHS_ENV} on the server is not a whole number "
                            f"of months between 0 and {MAX_RETENTION_MONTHS}; nothing was "
                            "erased."
                        ),
                    ),
                ) from exc
        window = {
            "months": retention_months,
            "source": "request" if requested is not None else retention_months_source(),
        }
        try:
            from novafabric.pii.dek.row_copies import row_copies_notice  # noqa: PLC0415
            from novafabric.pii.dek.store import (  # noqa: PLC0415
                KEY_TEXT_NOTICE,
                ErasureReceipt,
                key_was_kept,
                open_dek_store,
                unreadable_keys_notice,
            )
            from novafabric.retention.holds import HoldLockError  # noqa: PLC0415
            from novafabric.serve.refusal_text import hold_lock_refusal  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/pii/erase"),
            ) from exc
        receipt = None
        try:
            from novafabric._paths import nova_home  # noqa: PLC0415
            from novafabric.pii.dek.store import ErasureHeldReceipt  # noqa: PLC0415
            from novafabric.pii.erasure_audit import (  # noqa: PLC0415
                NoteErasure,
                drop_erasure_note,
                settle_erasure_notes,
            )

            home = nova_home()
            settle_erasure_notes(home)  # those that an earlier erasure left
            noted = NoteErasure(actor=actor_fp, via="POST /api/compliance/pii/erase")
            receipt = open_dek_store(home).erase_subject(
                subject_id,
                capsule_ids,
                retention_months,
                hold_roots=hold_locations,
                before_destroy=noted,
            )
            # Every outcome is recorded, as `nova pii erase` does (review serve-04).
            # The DEK may already be gone, so a failed append is reported, not raised.
            audit_recorded = True
            try:
                from novafabric.pii.erasure_audit import audit_erasure  # noqa: PLC0415

                audit_erasure(
                    subject_id,
                    receipt,
                    actor=actor_fp,
                    via="POST /api/compliance/pii/erase",
                    record_id=noted.record_id,
                )
            except Exception:  # noqa: BLE001 — the erasure itself cannot be undone
                logger.error("erasure.request audit append failed", exc_info=True)
                audit_recorded = False
            else:
                drop_erasure_note(home, noted.record_id)
            if isinstance(receipt, ErasureHeldReceipt):
                return JSONResponse(
                    status_code=409,
                    content=_shown_erasure(
                        {
                            "ok": False,
                            "error": "legal_hold_active",
                            "subject_id": subject_id,
                            "erased": False,
                            "receipt": receipt.model_dump(mode="json"),
                            "note": receipt.reason,
                            "retention_window": window,
                            "audit_recorded": audit_recorded,
                        },
                        request,
                    ),
                )
            erased = isinstance(receipt, ErasureReceipt)
            note = (
                "DEK destroyed (experimental): PII captured with --pii-subject is now "
                "unreadable; PII captured without it was never encrypted."
                if erased
                else f"Erasure deferred. {getattr(receipt, 'reason', '')}".rstrip()
            )
            more = receipt.unreadable_keys if isinstance(receipt, ErasureReceipt) else None
            if more:
                note += f" {unreadable_keys_notice(more)}."
            text_left = isinstance(receipt, ErasureReceipt) and receipt.key_text_may_remain
            if text_left:
                note += f" {KEY_TEXT_NOTICE}."
            copies = receipt.key_copies_may_remain if isinstance(receipt, ErasureReceipt) else None
            if copies:
                note += f" {row_copies_notice(copies)}."
            left: list[str] = []
            if erased:
                from novafabric.retention.derived import not_erased  # noqa: PLC0415

                left = not_erased()
            return {
                "ok": True,
                **({"not_erased": left} if left else {}),
                **({"unreadable_keys": more} if more else {}),
                **({"key_text_may_remain": True} if text_left else {}),
                **({"key_copies_may_remain": copies} if copies else {}),
                "subject_id": subject_id,
                "erased": erased,
                **_shown_erasure(
                    {"receipt": receipt.model_dump(mode="json"), "note": note}, request
                ),
                "retention_window": window,
                "audit_recorded": audit_recorded,
            }
        except KeyError as exc:
            unchecked = getattr(exc, "count", 0)  # UncheckedKeyCopiesError
            return {
                "ok": False,
                "subject_id": subject_id,
                "error": "no DEK found",
                **(
                    {"key_copies_may_remain": unchecked, "note": row_copies_notice(unchecked)}
                    if unchecked
                    else {}
                ),
            }
        except StoredRecordError:
            raise  # nothing was erased; the handler answers 422
        except HoldLockError as exc:
            logger.error("no key was destroyed: %s", exc)  # the whole path stays in the log
            raise HTTPException(
                status_code=503,
                detail="the key was kept and nothing was erased. " + hold_lock_refusal(exc),
            ) from None
        except Exception as exc:  # noqa: BLE001
            kept = (
                "dek.db is in use or cannot be written, so the key was kept and nothing was "
                "erased. Stop what is using it, or free disk space, and send the request again"
            )
            raise HTTPException(
                status_code=500,
                detail=client_error_text(
                    exc,
                    where="POST /api/compliance/pii/erase",
                    message=kept if receipt is None and key_was_kept(exc) else None,
                ),
            ) from exc

    # ---------- HIPAA Safe Harbor proof (nova export-hipaa-proof) ----------

    @app.post("/api/compliance/export/hipaa-proof", dependencies=[Depends(verify_token)])
    @record_call("export_hipaa_proof", _of_run("nova export-hipaa-proof"))
    async def compliance_export_hipaa_proof_endpoint(
        request: Request,
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Export HIPAA Safe Harbor de-identification proof — nova export-hipaa-proof."""
        run_id: str = body.get("run_id", "")
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        try:
            from novafabric.compliance.export.hipaa_safe_harbor import (  # noqa: PLC0415
                HIPAASafeHarborExporter,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=client_error_text(exc, where="POST /api/compliance/export/hipaa-proof"),
            ) from exc
        cap_dir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        await _hold_files_to_limits(
            cap_dir,
            request,
            [
                "capsule.yaml",
                "redaction_manifest.json",
                "redaction-manifest.json",
                "redaction-proof.json",
                f"legal_hold/{cap_dir.name}/redaction-manifest.json",
            ],
        )
        try:
            proof = await off_loop.one_at_a_time(
                lambda: HIPAASafeHarborExporter().build_proof(cap_dir)
            )
            return {
                "ok": True,
                "run_id": run_id,
                "proof_digest": proof.proof_digest,
                "disclaimer": proof.legal_disclaimer,
                "assessed_at": proof.assessment_date,
                "identifier_count": len(proof.identifiers),
                **{
                    key: value
                    for key, value in (
                        ("seal_status", proof.seal_status), ("seal_reason", proof.seal_reason)
                    )
                    if value is not None
                },
                "categories": [
                    {
                        "id": a.identifier,
                        "name": a.label,
                        "status": a.status,
                        "evidence_source": a.redaction_method,
                        **({"provenance": a.evidence_source} if a.evidence_source else {}),
                    }
                    for a in proof.identifiers
                ],
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/compliance/export/hipaa-proof"),
            ) from exc

    # ---------- AIBOM status (nova aibom status — cap-008) ----------

    aibom_status_slots = DiffSlots()  # one status check at a time

    @app.get("/api/aibom/status", dependencies=[Depends(verify_token)])
    async def aibom_status_endpoint(request: Request) -> dict[str, Any]:
        """Show CRA SBOM compliance status — nova aibom status.

        ``capsules_sealed_without_aibom`` counts sealed capsules with no
        ``aibom.json``: they are not part of ``capsules_missing_aibom``.
        ``capsules_left_out`` counts folders that lost ``capsule.yaml`` or cannot be
        read: they are part of ``total_capsules`` and never covered. One check
        runs at a time (429), within a time limit (504): no part of a count is sent.
        """
        from novafabric._capsule_incomplete import (  # noqa: PLC0415
            RUNNING,
            folders_without_manifest,
        )

        _CRA_DEADLINE = "2027-12-11"  # SBOM duties (Art. 71(2))
        caps_dir = capsule_dir

        limit = aibom_check.STATUS_TIMEOUT_S
        slot = aibom_status_slots.take(1)
        if slot is None:
            raise HTTPException(
                status_code=429,
                detail="an AI-BOM status check is in progress; try again",
                headers={"Retry-After": "1"},
            )
        deadline = time.monotonic() + limit

        def _check_time() -> None:
            if time.monotonic() >= deadline:
                raise aibom_check.AibomDeadlineError

        def _states() -> list[str]:
            if not caps_dir.is_dir():
                return []
            states: list[str] = []
            for entry in iter_capsule_dirs(caps_dir):
                _check_time()
                states.append(coverage_state(entry, check=_check_time))
            _check_time()
            try:
                left_out = folders_without_manifest(caps_dir)
            except OSError:
                return states  # the store cannot be listed: nothing was counted
            states.extend("left_out" for why in left_out.values() if why != RUNNING)
            return states

        try:
            async with asyncio.timeout(limit):
                states = await slot.hold(asyncio.to_thread(_states))
        except (TimeoutError, aibom_check.AibomDeadlineError) as exc:
            raise HTTPException(
                status_code=504,
                detail=f"the AI-BOM status check did not finish within {limit:g} seconds; "
                "`nova aibom status` prints it",
            ) from exc
        total = len(states)
        covered = states.count("valid")
        invalid = states.count("invalid")
        missing = states.count("missing")
        sealed = states.count("sealed")
        uncounted = states.count("left_out")
        if total == 0:
            coverage_status = "no_capsules"
        elif covered == total:
            coverage_status = "complete"
        else:
            coverage_status = "partial"
        return {
            "ok": True,
            "regulation": "EU Cyber Resilience Act (Regulation 2024/2847)",
            "cra_deadline": _CRA_DEADLINE,
            "spec_version": "CycloneDX ML-BOM 1.7 (ECMA-424 2nd Edition)",
            "capsule_directory": shown_path(caps_dir, full=full_paths(request)),
            "total_capsules": total,
            "capsules_with_aibom": covered,
            "capsules_missing_aibom": missing,
            "capsules_invalid_aibom": invalid,
            "capsules_sealed_without_aibom": sealed,
            "capsules_left_out": uncounted,
            "coverage_status": coverage_status,
            "note": "nova aibom status — CRA SBOM compliance coverage",
        }

    # ---------- v0.46.0 dashboard parity gap closure ----------
    # 12 CLI capabilities that previously had no dashboard equivalent.

    @app.get("/api/eval/suites", dependencies=[Depends(verify_token)])
    async def eval_suites_endpoint() -> dict[str, Any]:
        """List registered eval suite adapters — nova eval list."""
        ep_group = "novafabric.eval_suites"
        suites: list[dict[str, Any]] = []
        for ep in sorted(importlib_metadata.entry_points(group=ep_group), key=lambda e: e.name):
            try:
                raw = ep.load()
                instance = raw() if callable(raw) else raw
                suites.append(
                    {
                        "suite_id": instance.suite_id(),
                        "version": instance.version(),
                        "oci_digest": instance.oci_digest() or None,
                        "entry_point": ep.value,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                suites.append(
                    {
                        "suite_id": ep.name,
                        "version": None,
                        "oci_digest": None,
                        "entry_point": ep.value,
                        "error": client_error_text(
                            exc, where=f"loading eval suite {ep.name!r}"
                        ),
                    }
                )
        return {"ok": True, "entry_point_group": ep_group, "suites": suites}

    @app.post("/api/eval/run", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def eval_run_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Run a standard eval suite against a capsule — nova eval run."""
        from novafabric.evals._loader import load_eval_suite  # noqa: PLC0415
        from novafabric.evals._metric_checks import metric_problem  # noqa: PLC0415
        from novafabric.evals._seal import broken_seal_finding, not_passed  # noqa: PLC0415
        from novafabric.evals.exceptions import EvalSuiteError  # noqa: PLC0415

        require_types(body, strings=("suite",), objects=("config",))
        run_id: str = body.get("run_id", "")
        suite: str = body.get("suite", "")
        if not run_id or not suite:
            raise HTTPException(status_code=422, detail="run_id and suite are required")
        config: dict[str, str] = {
            str(k): str(v) for k, v in (body.get("config") or {}).items()
        }
        cdir = _resolve_capsule(run_id, capsule_dir)
        try:
            adapter = load_eval_suite(suite)
        except EvalSuiteError as exc:
            detail = client_error_text(
                exc, where="eval run", message="no usable eval suite adapter for this suite"
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        # Read the seal before the suite reads the capsule.
        finding = broken_seal_finding(cdir)
        try:
            result = adapter.run(cdir, config)
        except EvalSuiteError as exc:
            detail = client_error_text(
                exc, where="eval run", message="the eval suite could not run"
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="POST /api/eval/run")
            ) from exc
        findings = [finding.model_dump()] if finding is not None else []
        problem = metric_problem(result)
        if problem is not None:
            findings.append(
                {"check": "metrics", "reason": "metric_contradiction", "message": problem}
            )
            result = result.model_copy(update={"passed": False})
        if finding is not None:
            result = not_passed(result, finding)
        return {
            "ok": True,
            "result": result.model_dump(mode="json"),
            "findings": findings,
        }

    @app.get(
        "/api/policy/list",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(401, 403, 422),
    )
    @off_loop.whole_handler
    def policy_list_endpoint(
        request: Request,
        namespace: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """List Rego bundle files and signed promotion policies — nova policy list."""
        from novafabric.policy._opa_engine import _get_bundle_default  # noqa: PLC0415
        from novafabric.promote.policy_store import PolicyStore  # noqa: PLC0415

        bundle_path = _get_bundle_default()
        rego_files: list[dict[str, Any]] = []
        if bundle_path.exists():
            for f in sorted(bundle_path.rglob("*.rego")):
                rego_files.append(
                    {
                        "file": str(f.relative_to(bundle_path)),
                        "size_bytes": f.stat().st_size,
                    }
                )

        # The store `nova policy sign` writes and the SealTab reads: the resolved
        # NovaSeal log (policy-store split, 2026-10-23).
        policy_db = _default_policy_db_or_http()
        signed_policies: list[dict[str, Any]] = []
        most = _reports.MAX_REPORT_ROWS
        if policy_db.exists():
            try:
                store = PolicyStore(policy_db)
                signed_policies = [
                    {
                        "version": row["version"],
                        "namespace": row["namespace"],
                        "created_at": row["created_at"],
                    }
                    for row in store.list_all(namespace=namespace, limit=most + 1)
                ]
                store.close()
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=500, detail=client_error_text(exc, where="GET /api/policy/list")
                ) from exc
        return {
            "ok": True,
            "bundle_path": shown_path(bundle_path, full=full_paths(request)),
            "rego_files": rego_files,
            "policy_db": shown_path(policy_db, full=full_paths(request)),
            "signed_policies": signed_policies[:most],
            **({"truncated": True} if len(signed_policies) > most else {}),
        }

    @app.post(
        "/api/policy/sign",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(400, 401, 403, 409, 413, 422),
    )
    @record_call(
        "policy_sign",
        lambda call: (
            {
                **named(call.get("body"), "db_path", "bypass_valid_hours"),
                **counted(call.get("body"), "proposer_subjects", "approver_subjects"),
            },
            nova_argv(
                "nova policy sign",
                options=[
                    ("--key", gap("key")), ("--cert", gap("cert")),
                    ("--proposer-subjects", gap("subjects")),
                    ("--approver-subjects", gap("subjects")),
                ],
            ),
        ),
        keep=("version",),
    )
    @off_loop.whole_handler
    def policy_sign_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Sign and store a new promotion policy — nova policy sign."""
        from novafabric.promote.exceptions import (  # noqa: PLC0415
            PredicateValidationError,
        )
        from novafabric.promote.policy_store import PolicyStore  # noqa: PLC0415
        from novafabric.promote.predicates import (  # noqa: PLC0415
            POLICY_PAYLOAD_TYPE,
            UnusableSigningPairError,
            build_policy_predicate,
            sign_promote_envelope,
            validate_predicate,
        )

        require_types(
            body,
            strings=("db_path",),
            string_arrays=("proposer_subjects", "approver_subjects"),
        )
        key_raw = str(body.get("key_path", "") or "")
        cert_raw = str(body.get("cert_path", "") or "")
        db_raw = body.get("db_path")
        # Confine every request-supplied path before any existence check, so a
        # refused path never reveals whether something exists outside the roots.
        key_path = _confine_key(key_raw) if key_raw else None
        cert_path = _confine_key(cert_raw) if cert_raw else None
        db_path_policy = (
            _confine_write(str(db_raw)) if db_raw else _default_policy_db_or_http()
        )
        if key_path is None or cert_path is None:
            raise HTTPException(status_code=422, detail="key_path and cert_path are required")
        proposers = [str(s) for s in (body.get("proposer_subjects") or []) if str(s).strip()]
        approvers = [str(s) for s in (body.get("approver_subjects") or []) if str(s).strip()]
        raw_hours = body.get("bypass_valid_hours")
        bypass_valid_hours = (
            24
            if raw_hours in (None, "")
            else _number_field(body, "bypass_valid_hours", 24, int) or 24
        )

        if not proposers:
            raise HTTPException(status_code=400, detail="proposer_subjects must not be empty")
        if not approvers:
            raise HTTPException(status_code=400, detail="approver_subjects must not be empty")
        if not (1 <= bypass_valid_hours <= 168):
            raise HTTPException(
                status_code=400,
                detail=f"bypass_valid_hours must be between 1 and 168 (got {bypass_valid_hours})",
            )
        if not key_path.exists():
            raise HTTPException(status_code=400, detail="key_path does not name a file")
        if not cert_path.exists():
            raise HTTPException(status_code=400, detail="cert_path does not name a file")

        predicate = build_policy_predicate(proposers, approvers, bypass_valid_hours)
        try:
            validate_predicate("promote_policy_v1.json", predicate)
        except PredicateValidationError as exc:
            detail = client_error_text(
                exc, where="policy sign", message="Schema validation error"
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        payload = json.dumps(predicate).encode()
        try:
            envelope = sign_promote_envelope(
                payload, POLICY_PAYLOAD_TYPE, key_path, cert_path
            )
        except UnusableSigningPairError as exc:
            detail = client_error_text(
                exc, where="policy sign", message=UnusableSigningPairError.public_message
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail=client_error_text(exc, where="signing")
            ) from exc
        store = PolicyStore(db_path_policy)
        version = store.put(envelope.decode("utf-8"))
        store.close()
        return {
            "ok": True,
            "version": version,
            "proposers": proposers,
            "approvers": approvers,
            "bypass_valid_hours": bypass_valid_hours,
            "policy_db": str(db_path_policy),
        }

    @app.get("/api/governance/vocabularies", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def governance_vocabularies_endpoint() -> dict[str, Any]:
        """List vocabulary versions — nova classify list-vocabularies."""

        from novafabric import _bounded_yaml  # noqa: PLC0415
        from novafabric.governance.classifier import (  # noqa: PLC0415
            _DEFAULT_VOCAB_DIR,
        )

        vocabularies: list[dict[str, Any]] = []
        if _DEFAULT_VOCAB_DIR.is_dir():
            for framework_dir in sorted(_DEFAULT_VOCAB_DIR.iterdir()):
                if not framework_dir.is_dir():
                    continue
                for vocab_file in sorted(framework_dir.glob("*.yaml")):
                    try:
                        meta = _bounded_yaml.safe_load(vocab_file.read_text())
                        version = meta.get("version", "?")
                        reference = meta.get("reference", meta.get("regulation", ""))
                    except Exception:  # noqa: BLE001
                        version = "?"
                        reference = ""
                    vocabularies.append(
                        {
                            "framework": framework_dir.name,
                            "version": version,
                            "reference": reference,
                            "path": str(vocab_file.relative_to(_DEFAULT_VOCAB_DIR.parent)),
                        }
                    )
        return {"ok": True, "vocabularies": vocabularies}

    @app.post("/api/governance/classify-manual", dependencies=[Depends(verify_token)])
    @off_loop.whole_handler
    def governance_classify_manual_endpoint(
        body: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Classify a manually described AI system — nova classify run."""
        from novafabric.governance import (  # noqa: PLC0415
            AISystemRecord,
            RiskTierClassifier,
        )

        require_types(
            body,
            strings=("name", "description", "use_case_domain", "deployment_context"),
            booleans=("uses_biometrics", "affects_fundamental_rights", "is_general_purpose"),
        )
        for field in ("name", "description", "use_case_domain", "deployment_context"):
            if not str(body.get(field) or "").strip():
                raise HTTPException(status_code=422, detail=f"{field} is required")
        record = AISystemRecord(
            name=str(body["name"]),
            description=str(body["description"]),
            use_case_domain=str(body["use_case_domain"]),
            deployment_context=str(body["deployment_context"]),
            uses_biometrics=bool(body.get("uses_biometrics", False)),
            affects_fundamental_rights=bool(body.get("affects_fundamental_rights", False)),
            is_general_purpose=bool(body.get("is_general_purpose", False)),
        )
        try:
            result = RiskTierClassifier().classify(record)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="POST /api/governance/classify-manual"),
            ) from exc
        return {"ok": True, "classification": result.model_dump(mode="json")}

    @app.post("/api/aibom/generate", dependencies=[Depends(verify_token)])
    @record_call(
        "aibom_generate",
        lambda call: (
            named(call.get("body"), "run_id", "all", "force"),
            _one_or_all(
                "nova aibom generate",
                _folder_of(run) if (run := sent(call, "run_id")) else "",
            ),
        ),
        keep=("written", "failed"),
    )
    async def aibom_generate_endpoint(
        request: Request, body: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Generate CycloneDX AI-BOM(s) for one or all capsules — nova aibom generate."""
        from novafabric.cli._sealed_output import sealed_default_refusal  # noqa: PLC0415
        from novafabric.compliance.export.aibom import AIBOMExporter  # noqa: PLC0415

        require_types(body, strings=("run_id",), booleans=("all", "force"))
        run_id = body.get("run_id") or None
        all_capsules = bool(body.get("all", False))
        force = bool(body.get("force", False))
        if not all_capsules and not run_id:
            raise HTTPException(status_code=400, detail="provide run_id or all=true")

        exporter = AIBOMExporter()
        skipped_lines = datasets_left_out = components_left_out = 0

        def _generate_one(cap: Path) -> bool:
            nonlocal skipped_lines, datasets_left_out, components_left_out
            out_path = cap / "aibom.json"
            if out_path.exists() and not force:
                return False
            reason = sealed_default_refusal(
                cap,
                "aibom.json",
                label=cap.name,
                instead="Export it with POST /api/compliance/export/aibom.",
            )
            if reason is not None:
                raise HTTPException(status_code=409, detail=reason)
            _refuse_held_file(
                out_path,
                capsule=cap,
                instead="Export it with POST /api/compliance/export/aibom.",
            )
            doc = exporter.build_aibom(cap)
            exporter.export_json(doc, out_path, chosen=False)
            skipped_lines += sum(doc.left_out.values())
            datasets_left_out += doc.datasets_left_out
            components_left_out += doc.components_left_out
            return True

        if all_capsules:
            written = 0
            skipped = 0
            failed = 0
            errors: list[str] = []
            if capsule_dir.is_dir():
                # Never a linked entry: it would read, and write aibom.json,
                # outside the capsule dir.
                for entry in await off_loop.in_thread(iter_capsule_dirs, capsule_dir):
                    try:
                        await _hold_to_run_limits(entry, request)
                        with held_while_written(entry):
                            wrote_one = await off_loop.one_at_a_time(_generate_one, entry)
                        if wrote_one:
                            written += 1
                        else:
                            skipped += 1
                    except HTTPException as exc:
                        failed += 1
                        errors.append(f"{entry.name}: {exc.detail}")
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        errors.append(
                            f"{entry.name}: "
                            + client_error_text(exc, where="AIBOM generation")
                        )
            return {
                "ok": failed == 0,
                "written": written,
                "skipped": skipped,
                "failed": failed,
                "errors": errors,
                "skipped_lines": skipped_lines,
                "datasets_left_out": datasets_left_out,
                "components_left_out": components_left_out,
            }

        cdir = await off_loop.in_thread(_resolve_capsule, str(run_id), capsule_dir)
        await _hold_to_run_limits(cdir, request)
        try:
            wrote = await off_loop.one_at_a_time(_generate_one, cdir)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="POST /api/aibom/generate")
            ) from exc
        return {
            "ok": True,
            "written": 1 if wrote else 0,
            "skipped": 0 if wrote else 1,
            "failed": 0,
            "path": shown_path(cdir / "aibom.json", full=full_paths(request)),
            "skipped_lines": skipped_lines,
            "datasets_left_out": datasets_left_out,
            "components_left_out": components_left_out,
        }

    @app.post("/api/ingest-capsule", dependencies=[Depends(verify_token)])
    @record_call(
        "ingest_capsule",
        lambda call: (
            named(call.get("body"), "run_id", "all"),
            _one_or_all("nova ingest-capsule", sent(call, "run_id")),
        ),
    )
    @off_loop.writes_registry
    async def ingest_capsule_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Index capsule(s) into the runs metadata store — nova ingest-capsule."""
        from novafabric.registry.runs_cache import RunIdConflictError  # noqa: PLC0415
        from novafabric.serve.capsule_watcher import CapsuleWatcher  # noqa: PLC0415

        require_types(body, strings=("run_id",), booleans=("all",))
        run_id = body.get("run_id") or None
        all_capsules = bool(body.get("all", False))
        if not all_capsules and not run_id:
            raise HTTPException(status_code=400, detail="provide run_id or all=true")
        # A bare id names a capsule under the server's capsule dir; anything with
        # a separator is a path and goes through the read confinement. The
        # watcher used to take an absolute path as-is.
        target = ""
        if not all_capsules:
            target = str(run_id)
            if "/" in target or "\\" in target:
                target = str(_confine_read(target))
            else:
                target = _require_path_segment(target, "run_id")
        # Index only: ingest_all / ingest_one never read the watch backend, so this
        # indexer opens no OS watch. With the configured backend (watchdog under
        # "auto") every request started an inotify instance plus observer threads
        # that nothing closed — about 128 requests exhausted the user's inotify
        # instances (review r6). Closed deterministically all the same.
        watcher = CapsuleWatcher(
            capsule_dir,
            db_path=_db_path,
            backend="polling",
            interval=_watcher_settings.interval,
        )
        try:
            # In a thread: a manifest may take seconds to parse. The route holds the
            # turn of the capsule jobs (writes_registry), so no other such write runs.
            if all_capsules:
                indexed = await off_loop.in_thread(watcher.ingest_all, commit_each=True)
                return {"ok": True, "indexed": indexed}
            try:
                found, is_new = await off_loop.in_thread(
                    watcher.ingest_confined, target, hold=hold_capsule
                )
            except RunIdConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            watcher.close()
        if not found:
            raise HTTPException(status_code=404, detail=f"run not found: {run_id}")
        return {"ok": True, "found": True, "is_new": is_new}

    @app.get("/api/runs/{run_id}/tree", dependencies=[Depends(verify_token)])
    async def run_tree_endpoint(run_id: str) -> dict[str, Any]:
        """Show the parent/child capsule tree — nova run show --with-children."""
        from novafabric.capsule.tree_assembler import (  # noqa: PLC0415
            CapsuleNode,
            CapsuleTreeAssembler,
        )

        if not is_safe_path_segment(run_id):
            raise HTTPException(status_code=400, detail="invalid run_id")

        invalid: set[str] = set()
        members: dict[str, bool] = {}

        def _node_dict(n: CapsuleNode) -> dict[str, Any]:
            return {
                "run_id": n.run_id,
                "status": n.status,
                "capsule_role": n.capsule_role,
                "is_synthetic": n.is_synthetic,
                "membership_verified": members.get(str(n.capsule_dir)),
                "children": [_node_dict(c) for c in n.children],
                **({SEAL_INVALID_FIELD: True} if str(n.capsule_dir) in invalid else {}),
            }

        try:
            assembler = CapsuleTreeAssembler(capsule_dir)
            tree = await off_loop.one_at_a_time(assembler.assemble_tree, run_id)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500, detail=client_error_text(exc, where="GET /api/runs/{run_id}/tree")
            ) from exc
        nodes = [tree.root, *tree.orphan_children]
        for node in nodes:  # grows as it is walked: every descendant
            nodes.extend(node.children)
        invalid.update(await _seal_invalid_dirs(node.capsule_dir for node in nodes))
        members.update(
            await asyncio.to_thread(
                _seal_listing.membership, [str(node.capsule_dir) for node in nodes]
            )
        )
        return {
            "ok": True,
            "root": _node_dict(tree.root),
            "total_nodes": tree.total_nodes,
            "orphans": [_node_dict(o) for o in tree.orphan_children],
        }

    @app.get("/api/runs/{run_id}/run-lineage", dependencies=[Depends(verify_token)])
    async def run_lineage_endpoint(
        run_id: str,
        request: Request,
        edge_types: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """List spool lineage edges for a distributed run — nova run lineage."""
        from novafabric.capsule.schema import EdgeType  # noqa: PLC0415

        if not is_safe_path_segment(run_id):
            raise HTTPException(status_code=400, detail="invalid run_id")

        filter_types: set[str] | None = None
        if edge_types:
            raw_types = [t.strip() for t in edge_types.split(",") if t.strip()]
            valid_values = {e.value for e in EdgeType}
            invalid = [t for t in raw_types if t not in valid_values]
            if invalid:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"unknown edge types: {', '.join(invalid)}; "
                        f"valid: {', '.join(sorted(valid_values))}"
                    ),
                )
            filter_types = set(raw_types)

        # The run asked about, held before anything of it is read.
        asked = capsule_dir / run_id
        asked_is_run = asked.is_dir() and not asked.is_symlink()
        if asked_is_run:
            hold_capsule(asked)

        edges: list[dict[str, Any]] = []
        edge_dirs: list[Path] = []
        scan = _lineage_scan(request)

        def _scan_edges() -> None:
            if capsule_dir.is_dir():
                # Every sibling is scanned: list only real directories, and never
                # follow a linked or special lineage.jsonl (it reads as no edges).
                for entry in iter_capsule_dirs(capsule_dir, markers=("lineage.jsonl",)):
                    for record, size in scan.records(entry):
                        src = record.get("source_run_id", "")
                        tgt = record.get("target_run_id", "")
                        if run_id not in (src, tgt):
                            continue
                        et = record.get("edge_type", "contains")
                        # A value that is no text matches no filter.
                        if filter_types and not (isinstance(et, str) and et in filter_types):
                            continue
                        try:
                            scan.keep(size)
                        except LineageAnswerTooLargeError as exc:
                            raise _lineage_too_large(exc, run_id) from exc
                        record.pop(SEAL_INVALID_FIELD, None)  # the server's to say
                        edges.append(record)
                        edge_dirs.append(hold_capsule(entry))  # its seal is judged below

        await off_loop.one_at_a_time(_scan_edges)

        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        broken_dirs = await _seal_invalid_dirs(edge_dirs)
        for edge, entry in zip(edges, edge_dirs, strict=True):
            if str(entry) in broken_dirs:
                edge[SEAL_INVALID_FIELD] = True
        # The run asked about, even when no edge was read from its own capsule.
        asked_seal: dict[str, str] = {}
        if asked_is_run:
            asked_seal = (await asyncio.to_thread(broken_seal, asked)).fields()

        return {
            **asked_seal,
            "ok": True,
            "run_id": run_id,
            "edge_types_filter": sorted(filter_types) if filter_types else None,
            "edges": edges,
            "count": len(edges),
            "skipped_lines": scan.skipped_lines,
        }

    @app.get("/api/lineage-store/profile", dependencies=[Depends(verify_token)])
    async def lineage_store_profile_endpoint(
        target: str = Query(default="kuzudb-vertical"),
        node_size: str = Query(default="16g-ram-500g-nvme"),
        rf: int = Query(default=3),
        image_tag: str | None = Query(
            default=None,
            description=(
                "Deprecated: overrides all images for janusgraph-minimal "
                "(janusgraph/cassandra/novafabric) to one tag. Omit to use "
                "each image's own independently-pinned default."
            ),
        ),
    ) -> dict[str, Any]:
        """Generate a lineage-store deployment profile — nova lineage-store profile."""
        if target == "kuzudb-vertical":
            from novafabric.lineage.profiles.kuzudb_vertical import (  # noqa: PLC0415
                generate_kuzudb_vertical_profile,
            )

            kuzudb_kwargs: dict[str, str] = {"node_size": node_size}
            if image_tag is not None:
                kuzudb_kwargs["image_tag"] = image_tag
            profile_yaml = generate_kuzudb_vertical_profile(**kuzudb_kwargs)
        elif target == "janusgraph-minimal":
            from novafabric.lineage.profiles.janusgraph_minimal import (  # noqa: PLC0415
                generate_janusgraph_minimal_profile,
            )

            profile_yaml = generate_janusgraph_minimal_profile(
                replication_factor=rf, image_tag=image_tag
            )
        else:
            raise HTTPException(
                status_code=400,
                detail=f"unknown target {target!r}; choose: kuzudb-vertical | janusgraph-minimal",
            )
        return {"ok": True, "target": target, "profile_yaml": profile_yaml}

    @app.get("/api/runs/{run_id}/scan-secrets", dependencies=[Depends(verify_token)])
    async def scan_secrets_endpoint(
        run_id: str,
        request: Request,
        fail_on: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """Report secret/PII findings from the redaction log — nova scan-secrets."""
        severity_order = ["critical", "high", "medium", "low", "info"]
        if fail_on is not None and fail_on not in severity_order:
            raise HTTPException(
                status_code=400,
                detail=f"invalid fail_on {fail_on!r}; expected one of {severity_order}",
            )
        cdir = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        proof_path = cdir / "redaction-proof.json"
        if not proof_path.exists():
            raise HTTPException(
                status_code=404,
                detail="missing redaction-proof.json — run `nova redact` first",
            )
        proof = await _proof_within_limits(cdir, request)
        _require_countable_findings(proof)
        _require_ranked_findings(proof["findings"])
        from novafabric.capture.seal_scan import (  # noqa: PLC0415
            scan_outside_seal,
            scan_replay_result,
        )

        outside = await asyncio.to_thread(scan_outside_seal, cdir)
        replay_findings, replay_unread = await asyncio.to_thread(scan_replay_result, cdir)
        unproven = [*outside.findings, *replay_findings]
        findings = [*proof["findings"], *unproven]
        counts = proof.get("findings_count", {})
        if unproven:
            by_severity = dict(counts.get("by_severity", {}))
            for finding in unproven:
                by_severity[finding["severity"]] = by_severity.get(finding["severity"], 0) + 1
            counts = counts | {"total": len(findings), "by_severity": by_severity}
        triggered_count = 0
        if fail_on is not None:
            threshold_idx = severity_order.index(fail_on)
            # The proof's severities are checked above; any other unrecognized one
            # ranks lowest rather than raising ValueError.
            lowest = len(severity_order) - 1

            def _rank(sev: str) -> int:
                return severity_order.index(sev) if sev in severity_order else lowest

            triggered_count = sum(
                1 for f in findings if _rank(f.get("severity", "info")) <= threshold_idx
            )
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            redaction_proof_not_covered,
        )

        uncovered = await asyncio.to_thread(redaction_proof_not_covered, cdir)
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        failed = await asyncio.to_thread(broken_seal, cdir)
        unsound = bool(
            failed.status or uncovered or outside.tampered or outside.not_scanned
            or replay_unread
        )
        return {
            "ok": True,
            "run_id": run_id,
            # A seal that fails, or a proof it does not cover, is not evidence, so a
            # gate trips.
            **failed.fields(),
            "proof_not_covered_by_seal": uncovered,
            "outside_seal_files": list(outside.added),
            "tampered_files": list(outside.tampered),
            "not_scanned": [
                *outside.not_scanned, *(["replay_result.yaml"] if replay_unread else [])
            ],
            "findings_count": counts,
            "findings": findings,
            "fail_on": fail_on,
            "triggered": triggered_count > 0 or (fail_on is not None and unsound),
            "triggered_count": triggered_count,
        }

    # ---------- Topology Dashboard (--topology flag) ----------
    # MUST be registered before the StaticFiles catch-all mount below.
    # Starlette matches routes in insertion order; a Mount("/") prefix-matches
    # everything, so any routes added after it are unreachable.

    if topology_enabled:
        import asyncio as _asyncio
        import json as _json_topo

        from starlette.responses import Response as _StarletteResponse
        from starlette.websockets import WebSocketState as _WebSocketState

        from novafabric.serve.topology.ads_encoder import (
            encode_delta_event_arrow as _encode_delta_arrow,
        )
        from novafabric.serve.topology.cluster_store import ClusterStore as _ClusterStore
        from novafabric.serve.topology.delta_buffer import DeltaBuffer as _DeltaBuffer
        from novafabric.serve.topology.router_tv5 import TOPOLOGY_PROBLEM_HEADER
        from novafabric.serve.topology.topology_extractor import (
            TopologyExtractor as _TopologyExtractor,
        )

        # Louvain resolution: explicit arg > env var > python-louvain default (1.0).
        # Lower values merge into fewer/larger clusters; higher values split further.
        if topology_louvain_resolution is not None:
            _louvain_res = topology_louvain_resolution
        else:
            try:
                _louvain_res = float(
                    os.environ.get("NOVA_TOPOLOGY_LOUVAIN_RESOLUTION", "1.0")
                )
            except ValueError:
                logging.getLogger(__name__).warning(
                    "NOVA_TOPOLOGY_LOUVAIN_RESOLUTION is not a number; using 1.0"
                )
                _louvain_res = 1.0

        _topo_store = _ClusterStore()
        _topo_delta = _DeltaBuffer()
        _topo_extractor = _TopologyExtractor(
            _topo_store, _topo_delta, louvain_resolution=_louvain_res
        )
        _topo_ws_clients: list[_asyncio.Queue] = []  # type: ignore[type-arg]

        # Tracks which capsule directories have already been seeded into the
        # topology store.  Keyed by the resolved string path of each capsule
        # directory.  Used by _topology_auto_reseed_loop to avoid duplicate edges.
        _topology_seeded_dirs: set[str] = set()

        async def _topology_seed_all(
            *,
            only_dirs: set[str] | None = None,
            tv5_pipe: Any = None,
            headers: Mapping[str, str] | None = None,
        ) -> dict[str, Any]:
            """Seed the topology store from capsules on disk.

            If *only_dirs* is given (a set of resolved-path strings), only those
            directories are processed.  Otherwise all capsule dirs are scanned.
            Newly seeded dirs are added to ``_topology_seeded_dirs``.
            Returns a summary dict compatible with the /api/topology/seed response.
            """
            import time as _time

            agents_added = 0
            models_added: set[str] = set()
            edges_added = 0
            errors: list[str] = []
            from novafabric.diff._engine import ComparisonTooLargeError  # noqa: PLC0415
            from novafabric.serve.run_detail_read import check_files  # noqa: PLC0415

            # A linked entry is never listed, and no file is read through a link.
            cap_dirs = await off_loop.in_thread(
                lambda: [
                    d
                    for d in iter_capsule_dirs(capsule_dir)
                    if only_dirs is None or str(d.resolve()) in only_dirs
                ]
            )
            # Off the loop, and bounded: only the newest sealed capsules are verified.
            seals = await asyncio.to_thread(_seal_run_fields, cap_dirs)
            broken = set(seals.get("seal_invalid_runs", ()))

            for cap_dir in cap_dirs:
                resolved_key = str(cap_dir.resolve())
                run_id = cap_dir.name
                bounds = read_bounds(
                    diff_configured, shared=diff_shared, headers=headers or {}
                )
                try:

                    from novafabric import _bounded_yaml  # noqa: PLC0415

                    if bounds is not None:
                        await asyncio.get_running_loop().run_in_executor(
                            run_reads,
                            check_files,
                            cap_dir,
                            _read_limits(bounds),
                            ["capsule.yaml"],
                        )
                    manifest = await off_loop.one_at_a_time(
                        lambda: _bounded_yaml.safe_load(
                            read_capsule_text(cap_dir, "capsule.yaml", operation="nova serve")
                        )
                    )
                    status = "success" if manifest.get("exit_code", 1) == 0 else "failed"
                except ComparisonTooLargeError as exc:
                    status = "idle"
                    over = whole_file_detail(exc.measure, exc.limit, "capsule.yaml")
                    errors.append(f"{run_id}: status not read; {over}")
                except Exception:  # noqa: BLE001
                    status = "idle"

                agent_id = f"run:{run_id}"
                _topo_extractor.add_agent(
                    agent_id, agent_type="run", status=status, seal_invalid=run_id in broken
                )
                agents_added += 1

                mc_path = cap_dir / "model-calls.jsonl"
                if mc_path.exists():
                    from novafabric.capture.record_roles import read_logical_model_calls

                    # ADR-0305: one "calls" edge per logical call.
                    calls: list[dict[str, Any]] = []
                    if bounds is None:
                        calls = await off_loop.one_at_a_time(read_logical_model_calls, mc_path)
                    else:
                        try:
                            calls = await asyncio.get_running_loop().run_in_executor(
                                run_reads, _calls_within, cap_dir, bounds
                            )
                        except ComparisonTooLargeError as exc:
                            over = whole_file_detail(
                                exc.measure, exc.limit, "model-calls.jsonl"
                            )
                            errors.append(f"{run_id}: model calls left out; {over}")
                    for mc in calls:
                        model = (
                            mc.get("gen_ai.response.model") or mc.get("gen_ai.request.model", "")
                        )
                        provider = mc.get("gen_ai.system", "unknown")
                        if not model:
                            continue
                        model_id = f"model:{provider}/{model}"
                        if model_id not in models_added:
                            _topo_extractor.add_agent(model_id, agent_type="model", status="idle")
                            models_added.add(model_id)
                        _topo_extractor.add_edge(agent_id, model_id, edge_type="calls")
                        edges_added += 1

                _topology_seeded_dirs.add(resolved_key)

            await _topo_extractor.run_louvain_pass()

            # If TV-5 router is active, compute a 3D snapshot from the same graph.
            tv5_window_id: str | None = None
            if tv5_pipe is not None:
                window_id = f"seed_{int(_time.time())}"
                try:
                    if await tv5_pipe.compute_snapshot(
                        _topo_extractor.get_edges(),
                        _topo_extractor.get_node_types(),
                        window_id,
                    ):
                        tv5_window_id = window_id
                    else:
                        errors.append("tv5 snapshot: the 3D layout failed; none was saved")
                except Exception as _e:  # noqa: BLE001
                    errors.append(client_error_text(_e, where="tv5 snapshot"))

            result: dict[str, Any] = {
                "ok": True,
                "agents_added": agents_added,
                "models_added": len(models_added),
                "edges_added": edges_added,
                "errors": errors,
                "node_count": _topo_extractor.node_count(),
                "edge_count": _topo_extractor.edge_count(),
                "cluster_count": _topo_store.cluster_count(),
                **seals,
            }
            if tv5_window_id is not None:
                result["tv5_window_id"] = tv5_window_id
            return result

        async def _topology_auto_reseed_loop(interval_seconds: float = 60.0) -> None:
            """Background asyncio task: re-seed topology when new capsules appear.

            On each tick, scans *capsule_dir* for directories that are not yet
            in ``_topology_seeded_dirs``.  Only newly discovered directories are
            passed to ``_topology_seed_all`` to avoid duplicating edges.
            """
            def _scan_new_dirs() -> set[str]:
                # Sync filesystem walk — runs in a worker thread so a large
                # capsule store never stalls the event loop (B4).
                found: set[str] = set()
                for cap_dir in iter_capsule_dirs(capsule_dir):
                    key = str(cap_dir.resolve())
                    if key not in _topology_seeded_dirs:
                        found.add(key)
                return found

            while True:
                await asyncio.sleep(interval_seconds)
                try:
                    new_dirs: set[str] = await asyncio.to_thread(_scan_new_dirs)
                    if not new_dirs:
                        continue
                    result = await _topology_seed_all(only_dirs=new_dirs)
                    logger.info(
                        "topology: auto-reseed added %d agent(s), %d edge(s) "
                        "from %d new capsule dir(s)",
                        result["agents_added"],
                        result["edges_added"],
                        len(new_dirs),
                    )
                    _log_seed_omissions(result)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("topology: auto-reseed tick error: %s", exc)

        # Wire topology hooks so _lifespan can call them at startup / shutdown.
        _topo_hooks["seed_fn"] = _topology_seed_all
        _topo_hooks["loop_fn"] = _topology_auto_reseed_loop

        # response_model=None: the return annotation is a function-local import,
        # a forward ref Pydantic cannot resolve at schema-generation time. Without
        # this, /api/openapi.json 500s on every topology-enabled server (the
        # router_tv5.py:75 remedy).
        @app.get(
            "/topology/clusters",
            dependencies=[Depends(verify_token)],
            response_model=None,
        )
        async def topology_clusters_endpoint() -> _StarletteResponse:
            """Return Arrow IPC cluster layer (ADS v1 cluster_layer schema).

            ``X-Nova-Topology-Problem`` names what the last grouping could not do:
            ``layout`` (stand-in positions) or ``grouping`` (clusters of an earlier pass).
            """
            _whole_or_413(range(_topo_store.cluster_count()), "clusters")
            problem = _topo_extractor.problem
            ipc = _topo_store.fetch_cluster_layer_arrow()
            return _StarletteResponse(
                content=ipc,
                media_type="application/vnd.apache.arrow.stream",
                headers={TOPOLOGY_PROBLEM_HEADER: problem} if problem else None,
            )

        @app.get("/topology/cluster-edges", dependencies=[Depends(verify_token)])
        async def topology_cluster_edges_endpoint() -> list[dict[str, Any]]:
            """Return inter-cluster edge aggregates for drawing edges between super-nodes."""
            edges = _topo_store.fetch_inter_cluster_edges(limit=_reports.MAX_REPORT_ROWS + 1)
            _whole_or_413(edges, "cluster edges")
            return edges

        @app.get("/topology/cluster-list", dependencies=[Depends(verify_token)])
        async def topology_cluster_list_endpoint() -> list[dict[str, Any]]:
            """Return clusters as plain JSON rows (largest first) for the Table/Treemap views."""
            _whole_or_413(range(_topo_store.cluster_count()), "clusters")
            return _topo_store.list_clusters()

        @app.websocket("/topology/stream")
        async def topology_stream_ws(websocket: WebSocket) -> None:
            """TDP v1 WebSocket endpoint for topology delta events (FR-05..FR-09).

            A-1: live delta push — DeltaBuffer.subscribe() registers a callback
            that feeds events directly into this connection's asyncio Queue so
            clients receive add_node/add_edge/etc. within <1 s of enqueue.

            A-2: delta events are encoded as binary Arrow IPC frames via
            encode_delta_event_arrow() instead of send_text(JSON), matching the
            ADR-002 binary transport spec.  subgraph_expand frames remain binary
            Arrow IPC (unchanged).  The heartbeat batch_checkpoint is also binary.
            """
            proto = websocket.headers.get("sec-websocket-protocol", "")
            if TDP_SUBPROTOCOL not in proto:
                await websocket.close(code=4400)
                return

            # WebSocket scope bypasses the HTTP host-guard middleware and the
            # verify_token HTTP dependency, so enforce both inline before accept:
            # token auth + the DNS-rebinding localhost host check.
            # A browser also lets another site open the socket: refuse its Origin.
            if not is_allowed_host(
                websocket.headers.getlist("host"), app.state.allowed_hosts
            ) or not is_own_origin(
                websocket.headers.getlist("origin"),
                websocket.headers.get("host", ""),
                app.state.allowed_hosts,
            ):
                await websocket.close(code=4403)
                return
            try:
                credential = _stream_auth.open(
                    "/topology/stream",
                    token=extract_bearer(websocket.headers.get("authorization")),
                    ticket=websocket.query_params.get("ticket"),
                )
                release = _stream_auth.reserve(credential)
            except TooManyStreamsError:
                await websocket.close(code=4429)
                return
            except StreamRefusedError:
                await websocket.close(code=4401)
                return

            try:
                await websocket.accept(subprotocol=TDP_SUBPROTOCOL)
            except BaseException:
                release()
                raise

            # Per-connection asyncio Queue for outbound binary frames.
            # Each item is a bytes object (Arrow IPC frame).
            queue: _asyncio.Queue[bytes] = _asyncio.Queue(maxsize=1000)

            loop = _asyncio.get_event_loop()

            delta_drops = [0]

            def _enqueue_on_loop(ipc_bytes: bytes) -> None:
                # Runs on the event-loop thread that owns `queue`.
                if _ws_put_drop_oldest(queue, ipc_bytes):
                    delta_drops[0] += 1
                    if delta_drops[0] in (1, 100) or delta_drops[0] % 1000 == 0:
                        logger.warning(
                            "topology WS client too slow: %d delta(s) dropped "
                            "(drop-oldest; client resyncs at next checkpoint)",
                            delta_drops[0],
                        )

            def _on_delta_event(event: dict[str, Any]) -> None:
                """Called synchronously by DeltaBuffer.enqueue() under the buffer lock.

                Must be non-blocking — schedule the IPC encode + queue put on the
                event loop thread so Arrow encoding happens off the lock path.
                The loop-side put uses an explicit drop-oldest policy and never
                raises into the loop callback.
                """
                try:
                    ipc_bytes = _encode_delta_arrow(event)
                    loop.call_soon_threadsafe(_enqueue_on_loop, ipc_bytes)
                except Exception:
                    pass

            sub_id = _topo_delta.subscribe(_on_delta_event)
            _topo_ws_clients.append(queue)

            async def _heartbeat() -> None:
                while True:
                    await _asyncio.sleep(10)
                    ckpt = _topo_delta.checkpoint()
                    try:
                        # checkpoint() calls enqueue() which triggers _on_delta_event;
                        # the heartbeat event is therefore already in the queue via
                        # pub-sub.  We still call checkpoint() here so the seq number
                        # advances on schedule, but no additional put is needed.
                        _ = ckpt
                    except Exception:
                        pass

            async def _sender() -> None:
                while True:
                    ipc_bytes = await queue.get()
                    if websocket.client_state == _WebSocketState.CONNECTED:
                        await websocket.send_bytes(ipc_bytes)

            heartbeat_task = _asyncio.create_task(_heartbeat())
            sender_task = _asyncio.create_task(_sender())
            # A token that is revoked or expires, or a sign-out, closes this socket (4401).
            stop_watch = _stream_auth.watch_socket(websocket, credential)
            try:
                async for msg in websocket.iter_text():
                    try:
                        req = _json_topo.loads(msg)
                    except Exception:
                        continue
                    rtype = req.get("type")
                    if rtype == "subgraph_expand":
                        cluster_id = int(req.get("cluster_id", -1))
                        nodes_ipc, edges_ipc = _topo_store.fetch_subgraph_arrow(cluster_id)
                        await websocket.send_bytes(nodes_ipc)
                        await websocket.send_bytes(edges_ipc)
                        ckpt_ipc = _encode_delta_arrow(_topo_delta.checkpoint())
                        await websocket.send_bytes(ckpt_ipc)
                    elif rtype == "subgraph_collapse":
                        ckpt_ipc = _encode_delta_arrow(_topo_delta.checkpoint())
                        await websocket.send_bytes(ckpt_ipc)
                    elif rtype == "resume_from":
                        checkpoint_id = int(req.get("checkpoint_id", 0))
                        for ev in _topo_delta.replay_since(checkpoint_id):
                            await websocket.send_bytes(_encode_delta_arrow(ev))
            except Exception:
                pass
            finally:
                release()
                stop_watch()
                heartbeat_task.cancel()
                sender_task.cancel()
                _topo_delta.unsubscribe(sub_id)
                if queue in _topo_ws_clients:
                    _topo_ws_clients.remove(queue)

        # response_model=None — same function-local forward-ref reason as
        # /topology/clusters above.
        @app.get(
            "/metrics/stream",
            response_model=None,
        )
        async def metrics_sse_stream(
            request: Request,
            credential: StreamCredential = Depends(_metrics_credential),
        ) -> _StarletteResponse:
            """SSE metrics stream (FR-21: Last-Event-ID reconnect support)."""
            import time as _t

            # A summary replaces the one before it, so only the numbering goes on.
            _event_id = max(next_event_index(request.headers.get("last-event-id")), 1)

            async def _generate():  # type: ignore[no-untyped-def]
                nonlocal _event_id
                while True:
                    if await request.is_disconnected():
                        break
                    summary = {
                        "ts_ms": int(_t.time() * 1000),
                        "node_count": _topo_extractor.node_count(),
                        "edge_count": _topo_extractor.edge_count(),
                        "cluster_count": _topo_store.cluster_count(),
                    }
                    yield (
                        f"id: {_event_id}\n"
                        f"data: {_json_topo.dumps(summary)}\n\n"
                    )
                    _event_id += 1
                    # Sleep in short intervals so disconnect is detected quickly.
                    for _ in range(50):
                        await _asyncio.sleep(0.1)
                        if await request.is_disconnected():
                            return

            return _stream_auth.event_stream(
                _generate(),  # type: ignore[no-untyped-call]
                credential,
                _reserve_stream(credential),
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        @app.post("/api/topology/seed", dependencies=[Depends(verify_token)])
        @record_call("topology_seed", of_command())  # there is no command for it
        async def topology_seed_endpoint(request: Request) -> dict[str, Any]:
            """Seed the live topology store from capsules already on disk.

            Delegates to ``_topology_seed_all()``.  Idempotent: re-running
            merges; duplicate node IDs are no-ops in ClusterStore.

            If the server was started with --tv5, also computes a 3D layout
            snapshot so the TV-5 view is populated immediately.
            """
            tv5_pipe = getattr(request.app.state, "tv5_layout_pipe", None)
            return await _topology_seed_all(tv5_pipe=tv5_pipe, headers=request.headers)

        app.include_router(build_topology_credential_router(verify_token, sessions=sessions))

        @app.get("/api/topology/snapshot", dependencies=[Depends(verify_token)])
        async def topology_snapshot_endpoint() -> dict[str, Any]:
            """Return current topology counts for the SPA status bar."""
            return {
                "node_count": _topo_extractor.node_count(),
                "edge_count": _topo_extractor.edge_count(),
                "cluster_count": _topo_store.cluster_count(),
            }

    # ---------- Registry utilities: validate-spec, asset report ----------

    @app.post("/api/validate-spec", dependencies=[Depends(verify_token)])
    async def validate_spec_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Validate an asset YAML spec without registering — mirrors `nova validate <spec>`."""
        import tempfile  # noqa: PLC0415

        require_types(body, strings=("spec_yaml",))
        spec_yaml: str = body.get("spec_yaml") or ""
        if not spec_yaml.strip():
            raise HTTPException(status_code=422, detail="spec_yaml is required")
        try:
            from novafabric.spec.validator import (  # noqa: PLC0415
                SpecValidationError,
                validate_spec,
            )

            with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tmp:
                tmp.write(spec_yaml)
                tmp_path = Path(tmp.name)
            try:
                async with off_loop.SPECS:
                    await off_loop.in_thread(validate_spec, tmp_path)
                return {"ok": True, "valid": True, "errors": [], "note": "Spec is valid"}
            except SpecValidationError as exc:
                return {
                    "ok": True,
                    "valid": False,
                    "errors": [spec_refusal(exc, tmp_path)],
                    "note": "Spec has validation errors",
                }
            finally:
                tmp_path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "valid": False,
                "errors": [client_error_text(exc, where="spec validation")],
                "note": "Parse or validation error",
            }

    @app.get("/api/report", dependencies=[Depends(verify_token)])
    async def asset_report_endpoint(format_: str = Query("json", alias="format")) -> dict[str, Any]:
        """Generate an asset inventory report — mirrors `nova report`."""
        try:
            from novafabric.report.generator import generate_report  # noqa: PLC0415

            content = generate_report(format_, db_path=db_path)
            return {
                "ok": True,
                "format": format_,
                "content": content,
                "note": f"Report generated ({format_})",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "format": format_, "content": "",
                "note": client_error_text(exc, where="report generation"),
            }

    # ---------- v0.27.0: admin completions ----------
    # assign/revoke-role UI, flush-jwks, db-upgrade, capsule-migrate

    @app.post("/api/admin/flush-jwks-cache", dependencies=[Depends(verify_token)])
    async def flush_jwks_cache_endpoint() -> dict[str, Any]:
        """Clears no keys under `nova serve`, which checks no OIDC tokens and holds no JWKS cache.

        To flush a running `nova server`, use `nova server flush-jwks-cache`.
        """
        try:
            from novafabric.server.auth import flush_jwks_cache  # noqa: PLC0415

            flush_jwks_cache()
            return {
                "ok": True,
                "note": "Nothing was cleared: nova serve checks no OIDC tokens, so it holds "
                "no JWKS cache. To flush a running nova server, run: "
                "nova server flush-jwks-cache --server <url>",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "note": "Nothing was cleared, and the flush could not run here: "
                + client_error_text(exc, where="JWKS cache flush"),
            }

    @app.post("/api/db/upgrade", dependencies=[Depends(verify_token)])
    async def db_upgrade_endpoint(body: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        """Not available over this API: migrations run from the command line."""
        raise HTTPException(
            status_code=501,
            detail=(
                "database upgrade is not available over the dashboard API; run "
                "`nova db upgrade` on the server host (see --revision, --backend, --track)"
            ),
        )

    @app.post("/api/capsule-migrate", dependencies=[Depends(verify_token)])
    @record_call(
        "capsule_migrate",
        lambda call: (
            named(call.get("body"), "source", "output"),
            nova_argv(
                "nova migrate", or_gap(sent(call, "source"), "source"),
                options=[("--output", or_gap(sent(call, "output"), "output"))],
            ),
        ),
    )
    @off_loop.whole_handler
    def capsule_migrate_endpoint(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Migrate a v0.1.x capsule directory to v1.0.0 format (ADR-0034 §6).

        `source` must be under a read root and `output` under a write root (serve.paths).
        """
        source: str = body.get("source", "")
        output: str = body.get("output", "")
        if not source:
            raise HTTPException(status_code=422, detail="source is required")
        if not output:
            raise HTTPException(status_code=422, detail="output is required")
        source_path = _confine_read(source)
        output_path = _confine_write(output, directory=True)
        if not source_path.exists():
            raise HTTPException(status_code=404, detail=f"Source not found: {source}")
        if source_path.is_dir():
            source_path = hold_capsule(source_path)
        try:
            from novafabric.capsule_migration._converter import CapsuleMigrator  # noqa: PLC0415

            result = CapsuleMigrator().migrate(source_path, output_path)
            return {
                "ok": True,
                "source": source,
                "output": output,
                "files_migrated": len(result.files_updated),
                "files_updated": result.files_updated,
                "lineage_edge_id": result.lineage_edge_id,
                "note": result.warning or "Migration complete",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "source": source, "output": output,
                "note": client_error_text(exc, where="capsule migration"),
            }

    # ==================================================================
    # Dashboard CLI-coverage expansion (incidents, diagnose, evidence
    # assertions, seal ratchet, daemon status, system card, rebuild).
    # Each route calls the underlying service/domain functions directly —
    # never the Typer CLI layer. "Safe mutations only": destructive /
    # process-control routes require confirmed=True.
    # ==================================================================

    def _dump(obj: Any) -> Any:
        """Best-effort JSON-able dump for pydantic models or dataclasses."""
        import dataclasses

        if hasattr(obj, "model_dump"):
            return obj.model_dump(mode="json")
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return dataclasses.asdict(obj)
        return obj

    # ---------- Incidents — Art. 73 deadline clock (nova incident) ----------

    def _incident_view(inc: Any) -> dict[str, Any]:
        """Serialise an incident plus its nearest Art. 73 deadline summary."""
        from datetime import datetime, timezone

        from novafabric.compliance.incident.clock import DeadlineClock

        now = datetime.now(timezone.utc)
        deadlines = DeadlineClock.compute(inc, now=now)
        nearest = deadlines[0] if deadlines else None
        view: dict[str, Any] = _dump(inc)
        view["deadlines"] = [_dump(d) for d in deadlines]
        if nearest is not None:
            secs = (nearest.deadline - now).total_seconds()
            view["nearest_deadline"] = nearest.deadline.isoformat()
            view["nearest_obligation"] = nearest.obligation.value
            view["hours_remaining"] = round(secs / 3600, 1)
            view["overdue"] = nearest.overdue
        return view

    @app.get("/api/incidents", dependencies=[Depends(verify_token)])
    async def api_incidents_list(
        request: Request,
        limit: int = Query(_INCIDENT_LIST_MAX, ge=1, le=_INCIDENT_LIST_MAX),
    ) -> Response:
        """List the newest incidents with their nearest Art. 73 deadline.

        S3 scale slice: the fetch + JSON parse is bounded in SQL via
        ``list_recent``; ``total`` is a cheap COUNT so the caller can tell
        when older incidents were not returned. ``open_access`` says whether
        this credential may open one (``POST /api/incidents``), so the
        dashboard can disable that action instead of meeting a 403.
        """
        def read() -> dict[str, Any]:
            """Blocking SQLite work: runs off the event loop."""
            from novafabric.compliance.incident.store import IncidentStore

            capped = clamp_limit(limit, _INCIDENT_LIST_MAX)
            with IncidentStore() as store:
                incidents = store.list_recent(capped)
                total = store.count()
            return {
                "ok": True, "count": len(incidents), "total": total,
                "truncated": total > len(incidents),
                "incidents": [_incident_view(i) for i in incidents],
            }

        try:
            payload = await asyncio.to_thread(read)
        except Exception as exc:  # noqa: BLE001
            payload = {
                "ok": False, "incidents": [],
                "error": client_error_text(exc, where="listing incidents"),
            }
        payload["open_access"] = _incident_open_access(request)
        # ``open_access`` depends on the credential, which travels in a header:
        # revalidate every time and key any cached copy on Authorization, so a
        # reconnect with another token never reuses this token's answer.
        return conditional_json(request, payload, max_age=0, vary="Authorization")

    def _incident_open_access(request: Request) -> dict[str, Any]:
        """The scope ``POST /api/incidents`` needs against the one this request holds."""
        from novafabric.serve.authz import held_credential, required_scope, satisfies

        required = required_scope("POST", "/api/incidents")
        held = held_credential(request)
        return {
            "required_scope": None if required is None else required.value,
            "held_scope": None if held is None else held.scope.value,
            "permitted": (
                required is not None and held is not None and satisfies(held.scope, required)
            ),
        }

    # Both incident writes are `operate`-scoped state changes, so each authorised
    # call leaves exactly one dashboard-audit record, like the Layer B
    # mutations above. A caller without `operate` never reaches the handler: the authz
    # dependency refuses it and records its own `authz.denied` line. The record
    # carries ids, severity and status only — never the title or classification,
    # which are operator free text.
    def _audit_incident(
        *,
        action: str,
        args: dict[str, Any],
        actor_fp: str,
        cli_equivalent: str = "",
        incident_id: str | None = None,
        prior: dict[str, Any] | None = None,
        current: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        audit.append(
            action=action,
            args=args,
            cli_equivalent=cli_equivalent,
            actor_token_fp=actor_fp,
            result="error" if error else "ok",
            error=error,
            resource=f"incident:{incident_id}" if incident_id else None,
            prior=prior,
            current=current,
        )

    @app.post("/api/incidents")
    @record_refusal("incident_open", about_refusal.on("nova incident open"))
    async def api_incidents_create(
        body: dict[str, Any] = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Open a new incident (forward-only lifecycle; never deleted). Audited."""
        from datetime import datetime, timezone

        from novafabric.compliance.incident.models import (
            Incident,
            IncidentSeverity,
        )
        from novafabric.compliance.incident.store import IncidentStore

        try:
            require_types(
                body,
                strings=("title", "classification", "severity", "occurred_at", "aware_at"),
                string_arrays=("run_ids",),
            )
        except HTTPException as exc:
            _audit_incident(
                action="incident_open", args={}, actor_fp=actor_fp,
                cli_equivalent=_INCIDENT_OPEN, error=str(exc.detail),
            )
            raise
        title = str(body.get("title") or "").strip()
        classification = str(body.get("classification") or "").strip()
        for field, value in (("title", title), ("classification", classification)):
            if not value:
                _audit_incident(
                    action="incident_open", args={}, actor_fp=actor_fp,
                    cli_equivalent=_INCIDENT_OPEN, error=f"{field} is required",
                )
                raise HTTPException(status_code=422, detail=f"{field} is required")

        def _not_opened(exc: Exception) -> dict[str, Any]:
            _audit_incident(
                action="incident_open", args={}, actor_fp=actor_fp,
                cli_equivalent=_INCIDENT_OPEN, error=type(exc).__name__,
            )
            return {"ok": False, "error": client_error_text(exc, where="opening an incident")}

        try:
            # Refused before they are parsed: the refusal quotes the value.
            for field in ("severity", "occurred_at", "aware_at"):
                if len(body.get(field) or "") > 64:
                    raise ValueError(f"{field} is longer than 64 characters")
            severity = IncidentSeverity(str(body.get("severity", "medium")).lower())
            occurred_raw = body.get("occurred_at")
            occurred = (
                datetime.fromisoformat(occurred_raw)
                if occurred_raw
                else datetime.now(timezone.utc)
            )
            if occurred.tzinfo is None:
                occurred = occurred.replace(tzinfo=timezone.utc)
            aware_raw = body.get("aware_at")
            aware = None
            if aware_raw:
                aware = datetime.fromisoformat(aware_raw)
                if aware.tzinfo is None:
                    aware = aware.replace(tzinfo=timezone.utc)
            incident = Incident(
                title=title,
                classification=classification,
                severity=severity,
                occurred_at=occurred,
                aware_at=aware,
                run_ids=list(body.get("run_ids", []) or []),
            )
        except ValueError as exc:
            # The caller's own fields failed validation (severity, a timestamp,
            # the Incident model): the message describes their input. The audit
            # record keeps the exception class only: the message can echo the title.
            _audit_incident(
                action="incident_open", args={}, actor_fp=actor_fp,
                cli_equivalent=_INCIDENT_OPEN, error=type(exc).__name__,
            )
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return _not_opened(exc)
        try:
            with IncidentStore() as store:
                created = store.create(incident)
        except Exception as exc:  # noqa: BLE001 — a ValueError here is not about a field
            return _not_opened(exc)
        _audit_incident(
            action="incident_open",
            args={"severity": created.severity.value, "run_id_count": len(created.run_ids)},
            actor_fp=actor_fp,
            cli_equivalent=_INCIDENT_OPEN,
            incident_id=created.id,
            current={"status": created.status.value},
        )
        return {"ok": True, "incident": _incident_view(created)}

    @app.get("/api/incidents/{incident_id}", dependencies=[Depends(verify_token)])
    async def api_incidents_get(incident_id: str) -> dict[str, Any]:
        """Get one incident with computed Art. 73 deadlines."""
        from novafabric.compliance.incident.models import IncidentNotFoundError

        try:
            from novafabric.compliance.incident.store import IncidentStore

            with IncidentStore() as store:
                inc = store.get(incident_id)
            return {"ok": True, "incident": _incident_view(inc)}
        except IncidentNotFoundError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="reading an incident")}

    @app.post(
        "/api/incidents/{incident_id}/transition",
        responses={
            404: {"description": "No incident has this id."},
            409: {"description": "The incident moved, or the move is not allowed from its state."},
        },
    )
    @record_refusal(
        "incident_transition",
        # No command moves an incident, so there is no line to copy.
        about_refusal.on("", "incident_id"),
    )
    async def api_incidents_transition(
        incident_id: str,
        body: dict[str, Any] = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        """Advance an incident's lifecycle (open → reported → closed). Audited."""
        from novafabric.compliance.incident.models import (
            IncidentNotFoundError,
            IncidentStatus,
            IncidentTransitionError,
        )
        from novafabric.compliance.incident.store import IncidentStore

        to_status = str(body.get("to_status", "")).lower()
        try:
            target = IncidentStatus(to_status)
        except ValueError:
            _audit_incident(
                action="incident_transition", args={"incident_id": incident_id},
                actor_fp=actor_fp, incident_id=incident_id, error="invalid status",
            )
            raise HTTPException(status_code=422, detail=f"invalid status {to_status!r}")
        args = {"incident_id": incident_id, "to_status": target.value}
        expected: IncidentStatus | None = None
        if body.get("from_status") is not None:
            try:
                expected = IncidentStatus(str(body["from_status"]).lower())
            except ValueError:
                _audit_incident(
                    action="incident_transition", args=args, actor_fp=actor_fp,
                    incident_id=incident_id, error="invalid from_status",
                )
                raise HTTPException(status_code=422, detail="invalid from_status")
        try:
            with IncidentStore() as store:
                updated = store.transition(
                    incident_id, target, expected=expected, actor=actor_fp
                )
        except (IncidentNotFoundError, IncidentTransitionError) as exc:
            # A refusal, in NovaFabric's own words: an unknown id (404), or a move the
            # incident's current state does not allow (409).
            _audit_incident(
                action="incident_transition", args=args, actor_fp=actor_fp,
                incident_id=incident_id, error=str(exc),
            )
            if isinstance(exc, IncidentNotFoundError):
                raise HTTPException(status_code=404, detail="no such incident")
            raise HTTPException(status_code=409, detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            _audit_incident(
                action="incident_transition", args=args, actor_fp=actor_fp,
                incident_id=incident_id, error=type(exc).__name__,
            )
            return {
                "ok": False, "error": client_error_text(exc, where="an incident transition"),
            }
        # From -> to captured at the mutation site, never re-read afterwards.
        _audit_incident(
            action="incident_transition",
            args=args,
            actor_fp=actor_fp,
            incident_id=incident_id,
            prior={"status": updated.history[-1].from_value},
            current={"status": updated.status.value},
        )
        return {"ok": True, "incident": _incident_view(updated)}

    @app.get("/api/incidents/{incident_id}/export", dependencies=[Depends(verify_token)])
    async def api_incidents_export(incident_id: str, fmt: str = "aim") -> dict[str, Any]:
        """Export an incident as an OECD-AIM or NIS2 structured report."""
        from novafabric.compliance.incident.models import IncidentNotFoundError

        try:
            from novafabric.compliance.incident.aim_export import (
                build_aim_report,
                build_nis2_report_from_incident,
            )
            from novafabric.compliance.incident.store import IncidentStore

            with IncidentStore() as store:
                inc = store.get(incident_id)
            if fmt == "nis2":
                report = _dump(build_nis2_report_from_incident(inc))
            else:
                report = build_aim_report(inc)
            return {"ok": True, "format": fmt, "report": report}
        except IncidentNotFoundError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": client_error_text(exc, where="incident export")}

    # ---------- Diagnose — failure attribution (nova diagnose, ADR-0084) ----------

    @app.get("/api/runs/{run_id}/diagnose", dependencies=[Depends(verify_token)])
    async def api_diagnose(request: Request, run_id: str) -> dict[str, Any]:
        """Attribute a failed run to its most likely responsible step."""
        try:
            cap = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        except HTTPException as exc:
            # Our own refusal (unknown run, invalid id, a linked capsule).
            return {"ok": False, "run_id": run_id, "error": str(exc.detail)}
        await _hold_to_run_limits(cap, request)
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        async with off_loop.manifest_turn(request, cap):
            seal = await off_loop.in_thread(broken_seal, cap)
            try:
                from novafabric.diagnose import attribute_failure

                attribution = await off_loop.in_thread(
                    lambda: encodable(_dump(attribute_failure(cap)))
                )
                if seal.broken:
                    attribution["note"] = (
                        "The capsule's seal does not verify, so what this diagnosis read "
                        f"cannot be trusted. {attribution.get('note') or ''}"
                    )
                return {"ok": True, "run_id": run_id, "attribution": attribution, **seal.fields()}
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False, "run_id": run_id,
                    "error": client_error_text(exc, where="failure attribution"),
                    **seal.fields(),
                }

    # ---------- Evidence assertions (nova evidence, ADR-0087) ----------

    @app.get("/api/evidence/completeness/{run_id}", dependencies=[Depends(verify_token)])
    async def api_evidence_completeness(request: Request, run_id: str) -> dict[str, Any]:
        """Compute the completeness assertion for a capsule."""
        try:
            cap = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        except HTTPException as exc:
            # Our own refusal (unknown run, invalid id, a linked capsule).
            return {"ok": False, "run_id": run_id, "error": str(exc.detail)}
        await _hold_to_run_limits(cap, request)
        from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

        seal = await asyncio.to_thread(broken_seal, cap)
        try:
            from novafabric.evidence.completeness import compute_completeness

            assertion = await asyncio.to_thread(compute_completeness, cap, run_id)
            body = encodable(_dump(assertion))
            return {"ok": True, "run_id": run_id, "assertion": body, **seal.fields()}
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "run_id": run_id,
                "error": client_error_text(exc, where="evidence completeness"),
                **seal.fields(),
            }

    @app.post("/api/evidence/{run_id}/bind", dependencies=[Depends(verify_token)])
    async def api_evidence_bind(
        request: Request,
        run_id: str, body: dict[str, Any] = Body(default={})
    ) -> dict[str, Any]:
        """Build criterion-evidence bindings for a capsule against a profile."""
        require_types(body, strings=("profile",))
        profile = _profile_arg(body.get("profile", "nist-ai-rmf"))
        try:
            cap = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        except HTTPException as exc:
            # Our own refusal (unknown run, invalid id, a linked capsule).
            return {"ok": False, "run_id": run_id, "error": str(exc.detail)}
        # The other evidence files are hashed a piece at a time, and the records that are
        # parsed are held to the byte limit one by one, as the audit routes hold them.
        await _hold_files_to_limits(cap, request, ["capsule.yaml", "redaction_manifest.json"])
        bounds = read_bounds(diff_configured, shared=diff_shared, headers=request.headers)
        try:
            from novafabric.compliance.audit.engine import AuditRecordTooLargeError
            from novafabric.compliance.audit.loader import load_profile_confined
            from novafabric.evidence.binding import build_bindings

            ctrl_profile = await off_loop.one_at_a_time(
                load_profile_confined, profile, capsule_dir=capsule_dir
            )
            # Blocking capsule IO stays off the event loop (review trust-evidence-05).
            try:
                bindings = await asyncio.to_thread(
                    build_bindings, cap, ctrl_profile, max_record_bytes=_byte_limit(bounds)
                )
            except AuditRecordTooLargeError as exc:
                over = whole_file_detail("bytes", exc.limit, f"a record of {exc.name}")
                raise HTTPException(status_code=413, detail=f"Not done: {over}") from exc
            return {"ok": True, "run_id": run_id, "profile": profile,
                    "count": len(bindings), "bindings": [_dump(b) for b in bindings]}
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "run_id": run_id,
                "error": client_error_text(exc, where="evidence binding"),
            }

    # ---------- Seal ratchet (nova seal ratchet, ADR-0089) ----------

    @app.get("/api/seal/ratchet/status", dependencies=[Depends(verify_token)])
    async def api_ratchet_status(node_id: str) -> dict[str, Any]:
        """Show a node's current signing epoch and registry history (never its chain key)."""
        node_id = _require_path_segment(node_id, "node_id")
        from novafabric.trust.novaseal.ratchet import RatchetError

        try:
            from novafabric.trust.novaseal.ratchet import EpochRegistry, load_state

            state = load_state(node_id)
            records = EpochRegistry().records(node_id)
            return {"ok": True, "state": _ratchet_state_public(state),
                    "registry_epochs": [r.epoch for r in records]}
        except RatchetError as exc:
            # NovaFabric's own message (no state yet, corrupt state by file name).
            return {"ok": False, "node_id": node_id, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "node_id": node_id,
                "error": client_error_text(exc, where="ratchet status"),
            }

    @app.post("/api/seal/ratchet/init", dependencies=[Depends(verify_token)])
    @record_call(
        "ratchet_init",
        of_field("node_id", "nova", "seal", "ratchet", "init", flag="--node-id"),
    )
    async def api_ratchet_init(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Provision epoch-0 ratchet state for a node."""
        require_types(body, strings=("node_id",))
        node_id = str(body.get("node_id") or "").strip()
        if not node_id:
            raise HTTPException(status_code=422, detail="node_id is required")
        node_id = _require_path_segment(node_id, "node_id")
        from novafabric.trust.novaseal.ratchet import RatchetError

        try:
            from novafabric.trust.novaseal.ratchet import init_ratchet

            state = init_ratchet(node_id)
            return {"ok": True, "state": _ratchet_state_public(state)}
        except RatchetError as exc:
            # NovaFabric's own message (no state yet, corrupt state by file name).
            return {"ok": False, "node_id": node_id, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "node_id": node_id,
                "error": client_error_text(exc, where="ratchet init"),
            }

    @app.post("/api/seal/ratchet/rotate", dependencies=[Depends(verify_token)])
    @record_call(
        "ratchet_rotate",
        of_field("node_id", "nova", "seal", "ratchet", "rotate", flag="--node-id"),
        confirmed=True,
    )
    async def api_ratchet_rotate(
        body: dict[str, Any] = Body(...), actor_fp: str = Depends(verify_token)
    ) -> dict[str, Any]:
        """Advance to the next signing epoch; erase the previous chain key."""
        require_types(body, strings=("node_id",))
        node_id = str(body.get("node_id") or "").strip()
        if body.get("confirmed") is not True:
            raise HTTPException(status_code=400, detail="rotate requires confirmed=true")
        if not node_id:
            raise HTTPException(status_code=422, detail="node_id is required")
        node_id = _require_path_segment(node_id, "node_id")
        from novafabric.trust.novaseal.ratchet import RatchetError

        try:
            from novafabric.trust.novaseal.ratchet import rotate

            state = rotate(node_id, actor=f"serve:{actor_fp}")
            return {"ok": True, "state": _ratchet_state_public(state)}
        except RatchetError as exc:
            # NovaFabric's own message (no state yet, corrupt state by file name).
            return {"ok": False, "node_id": node_id, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "node_id": node_id,
                "error": client_error_text(exc, where="ratchet rotate"),
            }

    # ---------- Ops — warm capture daemon status (nova daemon status) ----------

    @app.get("/api/ops/daemon-status", dependencies=[Depends(verify_token)])
    async def api_daemon_status(request: Request) -> dict[str, Any]:
        """Report whether the warm capture daemon socket is alive (read-only)."""
        try:
            from novafabric._paths import daemon_socket_path
            from novafabric.daemon.client import answers

            path = daemon_socket_path()
            alive = False
            if path.exists():
                try:
                    # In a thread: a daemon that does not answer must not hold the server.
                    alive = await asyncio.to_thread(answers, str(path))
                except OSError:
                    alive = False
            shown = shown_path(path, full=full_paths(request))
            return {"ok": True, "alive": alive, "socket_path": shown}
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "alive": False,
                "error": client_error_text(exc, where="daemon status"),
            }

    # ---------- System card (nova export-system-card, ADR-0085) ----------

    @app.post("/api/runs/{run_id}/export-system-card")
    @record_refusal(
        "export_system_card",
        about_refusal.on("nova export-system-card <capsule_dir>", "run_id"),
    )
    async def api_export_system_card(
        request: Request, run_id: str, actor_fp: str = Depends(verify_token)
    ) -> dict[str, Any]:
        """Generate and SEAL an auto-generated system/audit card."""
        cap: Path | None = None
        extra: dict[str, Any] = {}

        # One record per attempt, signed or not. It never holds the card, the
        # envelope or the key, and a failure is recorded in the client-safe words.
        def _audit(error: str | None = None) -> None:
            audit.append(
                action="export_system_card",
                args={"run_id": run_id},
                cli_equivalent=nova_command("nova export-system-card", cap or gap("capsule_dir")),
                actor_token_fp=actor_fp,
                result="error" if error else "ok",
                error=error,
                extra=extra or None,
            )

        try:
            cap = await off_loop.in_thread(_resolve_capsule, run_id, capsule_dir)
        except HTTPException as exc:
            # Our own refusal (unknown run, invalid id, a linked capsule).
            _audit(str(exc.detail))
            return {"ok": False, "run_id": run_id, "error": str(exc.detail)}
        try:
            await _hold_to_run_limits(cap, request)
        except HTTPException as exc:
            _audit(str(exc.detail))
            raise
        try:
            from novafabric._paths import nova_home
            from novafabric.compliance.system_card import SystemCardGenerator
            from novafabric.evidence.signing import LocalSigner, generate_keypair

            keys_dir = nova_home() / "keys"
            priv = keys_dir / "ed25519.pem"
            if not priv.exists():
                generate_keypair(keys_dir)
                extra["key_autogenerated_at"] = str(priv)
            signer = LocalSigner(priv)
            generator = SystemCardGenerator()
            card = await off_loop.one_at_a_time(generator.build_card, cap)
            sealed = generator.seal_card(card, signer)
        except Exception as exc:  # noqa: BLE001
            try:
                error = client_error_text(exc, where="system card export")
            except HTTPException as refusal:  # a capsule whose seal does not verify
                _audit(str(refusal.detail))
                raise
            _audit(error)
            return {"ok": False, "run_id": run_id, "error": error}
        _audit()
        # Without the public half the card cannot be checked elsewhere. It is derived from
        # the key that just signed, never read back from a file in the key directory.
        return {
            "ok": True, "run_id": run_id, "card": card, "sealed": sealed,
            "public_key_pem": signer.public_pem.decode(),
        }

    # ---------- Rebuild metadata DB (nova rebuild-metadata-db, FR-04) ----------

    # One rebuild at a time: two of them can name the same target database.
    _rebuild_turn = asyncio.Lock()

    @app.post("/api/admin/rebuild-metadata-db")
    @record_refusal(
        "rebuild_metadata_db",
        about_refusal.on("nova rebuild-metadata-db"),
        confirmed=True,
    )
    async def api_rebuild_metadata_db(
        body: dict[str, Any] = Body(default={}), actor_fp: str = Depends(verify_token)
    ) -> dict[str, Any]:
        """Disaster-recovery rebuild of the metadata DB from the chain log.

        Gated: requires confirmed=true (destructive, global scope).
        """
        if body.get("confirmed") is not True:
            raise HTTPException(status_code=400, detail="rebuild requires confirmed=true")
        given = named(body, "prefix", "backend", "target_db")
        prefix = str(given.get("prefix") or "")
        # A request that names no backend (the Storage tab button) uses the CLI's variable.
        named_backend = given.get("backend")
        backend = str(named_backend or os.environ.get("NOVA_OCS_BACKEND") or "local")
        # The target DB is written, so it is confined to the write roots; a
        # relative name (including the default) lands in $NOVAFABRIC_HOME/exports
        # rather than in whatever directory the server happened to start in.
        requested = str(given.get("target_db") or "nova-metadata-rebuild.db")
        target_db = requested

        # One record per confirmed attempt, also a refused or failed one. No record,
        # no rebuild; one that fails afterwards is named in the answer.
        held = hold_room()
        unrecorded: dict[str, bool] = {}
        recorded = False
        running: asyncio.Future[Any] | None = None

        def _ended(rebuild: asyncio.Future[Any]) -> None:
            _rebuild_turn.release()
            if not rebuild.cancelled():
                rebuild.exception()  # read here when the request is gone

        def _audit(error: str | None = None) -> None:
            nonlocal recorded
            recorded = True
            held.close()
            if not write_record(
                action="rebuild_metadata_db",
                args={"backend": backend, "prefix": prefix, "target_db": target_db},
                cli_equivalent=nova_command(
                    "nova rebuild-metadata-db",
                    options=[
                        ("--backend", backend), ("--prefix", prefix) if prefix else None,
                        ("--target-db", target_db),
                    ],
                ),
                actor_token_fp=actor_fp,
                result="error" if error else "ok",
                error=error,
            ):
                unrecorded["audit_recorded"] = False

        try:
            try:
                require_types(body, strings=("prefix", "backend", "target_db"))
                target_db = str(await off_loop.one_at_a_time(_confine_write, requested))
                # Not queued: the thread of a rebuild cannot be stopped, and may not end.
                # Nothing is awaited from here to the acquire, so one request passes.
                if _rebuild_turn.locked():
                    busy = "a metadata rebuild is already running"
                    raise HTTPException(status_code=409, detail=busy)
            except HTTPException as exc:
                _audit(str(exc.detail))
                raise
            from novafabric.object_capsule_store.rebuild import RebuildSourceError

            try:
                from novafabric.object_capsule_store.backend_router import make_adapter
                from novafabric.object_capsule_store.models import RebuildReport
                from novafabric.object_capsule_store.rebuild import (
                    rebuild_metadata_db as _rebuild,
                )
                from novafabric.object_capsule_store.rebuild import require_durable_source

                def rebuild_from_store() -> RebuildReport:
                    adapter = make_adapter(backend=backend)
                    # The in-memory `local` adapter is empty here: refuse, never "ok" with 0.
                    require_durable_source(adapter)
                    return _rebuild(adapter=adapter, prefix=prefix, target_db=target_db)

                # In a thread: a slow store must not hold the other requests.
                # The turn is held until the thread ends, also when the request does not.
                await _rebuild_turn.acquire()
                running = asyncio.ensure_future(asyncio.to_thread(rebuild_from_store))
                running.add_done_callback(_ended)
                report = await asyncio.shield(running)
            except RebuildSourceError as exc:
                # NovaFabric's fixed refusal of a source that cannot hold the chain log.
                hint = "" if named_backend else " For this server, set NOVA_OCS_BACKEND."
                _audit(f"{exc}{hint}")
                return {"ok": False, "error": f"{exc}{hint}", **unrecorded}
            except Exception as exc:  # noqa: BLE001
                try:
                    error = client_error_text(exc, where="metadata DB rebuild")
                except HTTPException as refusal:
                    _audit(str(refusal.detail))
                    raise
                _audit(error)
                return {"ok": False, "error": error, **unrecorded}
            _audit(f"{report.failures} capsule(s) failed to rebuild" if report.failures else None)
            return {
                **unrecorded,
                "ok": not report.failures,
                "failures": report.failures,
                "target_db": target_db,
                "capsules_found": report.capsules_found,
                "time_to_replay_seconds": report.time_to_replay_seconds,
                "integrity_warnings": list(report.integrity_warnings),
            }
        except BaseException as exc:
            # A cancelled request: the thread goes on, so the rebuild may yet be done.
            if not recorded:
                went = "did; it may still finish" if running else "started"
                _audit(f"{type(exc).__name__}: the request ended before the rebuild {went}")
            raise
        finally:
            held.close()

    for extra_router in extra_routers:
        app.include_router(extra_router)

    # ---------- WebSocket catch-all ----------
    # StaticFiles(html=True) mounted at "/" only handles HTTP. Any WebSocket
    # connection that doesn't match an explicit @app.websocket() route above
    # would fall through to StaticFiles and trigger an AssertionError.
    # This catch-all closes unmatched sockets gracefully before that happens.
    @app.websocket("/{ws_path:path}")
    async def _ws_catchall(websocket: WebSocket, ws_path: str) -> None:
        await websocket.close(code=1011)

    # ---------- static dashboard (optional) ----------
    # Mounted LAST so the "/" catch-all does not shadow any explicit routes above.

    if static_dir is not None and static_dir.exists():
        # `html=True` makes Astro's directory-style routes (e.g. /dashboard/index.html)
        # resolve when requested as /dashboard, and serves the bundle's 404.html.
        app.mount(
            "/",
            DashboardStaticFiles(directory=str(static_dir)),
            name="site",
        )
    elif not static_mounted_by_caller:
        # Only claim the site is missing when nobody is going to mount it.
        # Registering this unconditionally shadows a caller-mounted landing
        # page forever, because Starlette matches routes in registration order.
        @app.get("/")
        async def serve_no_dashboard() -> dict[str, Any]:
            return {
                "service": "nova-serve",
                "experimental": True,
                "dashboard_static": "missing — run `npm run build:dashboard` in ui/dashboard/",
                "api_docs": "/api/docs",
            }

    # ── Reports ──────────────────────────────────────────────────────────────

    def _csv_response(
        columns: list[str], rows: list[dict[str, Any]], name: str, *, cut: bool = False
    ) -> StreamingResponse:
        content = _reports.rows_to_csv(columns, rows)
        headers = _reports.csv_headers(name, len(rows), cut=cut)
        return StreamingResponse(iter([content]), media_type="text/csv", headers=headers)

    @app.get(
        "/api/reports/run-history",
        dependencies=[Depends(verify_token)],
        responses=documented_refusals(422),
    )
    async def report_run_history(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        status: str | None = Query(default=None),
        agent: str | None = Query(default=None),
        format: str = Query(default="json"),
        limit: int = Query(default=1000, ge=1, le=_reports.MAX_REPORT_ROWS),
        cursor: str | None = Query(default=None),
    ) -> Any:
        cut = await asyncio.to_thread(
            _reports.run_history_truncation, capsule_dir, db_path
        )
        if format == "csv" and cut:
            # One bounded read: there is no index to page by.
            _cols, rows = await asyncio.to_thread(
                _reports.report_run_history,
                capsule_dir, from_ts, to_ts, status, agent, seals=_seal_listing,
            )
            columns = [*_reports.RUN_HISTORY_COLS, SEAL_INVALID_FIELD, CAPTURE_GAPS_FIELD]
            return _csv_response(columns, rows, "run-history", cut=True)
        if format == "csv":
            # Streamed in keyset pages — bounded memory at any store size
            # (ADR-0199 rule 1).
            if db_path is not None:
                await asyncio.to_thread(
                    _reports.check_run_history, from_ts, to_ts, status, agent, db_path
                )
            return StreamingResponse(
                _reports.iter_run_history_csv(
                    capsule_dir, from_ts, to_ts, status, agent,
                    db_path=db_path, seals=_seal_listing,
                ),
                media_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="run-history.csv"'},
            )
        after = _decode_cursor(cursor) if cursor else None
        cols, rows, next_after, total = await asyncio.to_thread(
            _reports.report_run_history_page,
            capsule_dir,
            from_ts,
            to_ts,
            status,
            agent,
            db_path=db_path,
            limit=limit,
            after=after,
            seals=_seal_listing,
        )
        invalid = sum(1 for row in rows if row.get(SEAL_INVALID_FIELD))
        # Without the index there is no next page to ask for, so what is left out is said.
        notes = [cut.as_dict()["reason"]] if cut else []
        if after is None and next_after is None and total is not None and total > len(rows):
            notes.append(_reports.cut_note(len(rows)))
        payload: dict[str, Any] = {
            **SealCounts(invalid=invalid).fields(),  # of the rows on this page
            "columns": cols,
            "rows": rows,
            "count": len(rows),
            "total": None if cut else total,  # not known when only some runs were read
            "next_cursor": (
                _encode_cursor(next_after[0], next_after[1]) if next_after else None
            ),
        }
        if cut:
            payload["truncation"] = cut.as_dict()
        if notes:
            payload.update(truncated=True, notes=notes)  # the dashboard shows the notes
        return payload

    def _runs_index_refusal() -> Any:
        """ADR-0234 D2 for the run-aggregate reports.

        The reports read ``runs_cache`` when it holds anything and the capsules
        otherwise — both complete. The one unfaithful case is a *partial* index
        (fewer rows than capsules on disk), where every sum undercounts. A
        directory listing is enough to tell; ``None`` means faithful.
        """
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

        if db_path is None or not Path(db_path).exists():
            return None  # reports fall back to the (complete) capsule scan
        conn = get_connection(db_path)
        try:
            init_schema(conn)
            indexed = count_cached_runs(conn)
        finally:
            conn.close()
        if indexed == 0:
            return None  # capsule scan, complete
        on_disk = len(discover_capsule_dirs(capsule_dir))
        if indexed >= on_disk:
            return None
        return refuse(
            AggregateCondition.TRUNCATED_SOURCE,
            reason=(
                f"the runs index holds {indexed} of the {on_disk} capsules on disk, "
                "so this report's totals would undercount"
            ),
            remedy=(
                "wait for the index to catch up after a capture, or rebuild it: "
                "Infra → Maintenance → reindex runs"
            ),
            indexed=indexed,
            on_disk=on_disk,
        )

    def _aggregate_report(
        build: Callable[[], tuple[list[str], list[dict[str, Any]]]],
        fmt: str,
        name: str,
    ) -> Any:
        """Run an aggregate report under the honest-degradation rule.

        JSON gains an ``aggregate`` verdict. A refused report returns no rows,
        and as CSV it is a 409 with the reason — a downloaded CSV of a refused
        aggregate would be a file of numbers with the refusal stripped off.
        """
        verdict = _runs_index_refusal()
        if verdict is None:
            try:
                cols, rows = build()
            except TooManyCapsulesError as exc:
                verdict = _reports.cut_off_refusal(exc)
        if verdict is not None:
            if fmt == "csv":
                return JSONResponse(status_code=409, content={"aggregate": verdict.as_dict()})
            return {"columns": [], "rows": [], "count": 0, "aggregate": verdict.as_dict()}
        if fmt == "csv":
            return _csv_response(cols, rows, name)
        return {
            "columns": cols,
            "rows": rows,
            "count": len(rows),
            "aggregate": computable(len(rows), unit="rows").as_dict(),
        }

    async def _summed_report(
        build: Callable[[], tuple[list[str], list[dict[str, Any]]]],
        fmt: str,
        name: str,
    ) -> Any:
        """:func:`_aggregate_report` off the event loop, with the seal counts.

        The reports check seals, which hashes evidence files. The counts of the
        rows are summed into ``seal_invalid_count`` and ``seal_unchecked_count``.
        """
        answer = await asyncio.to_thread(_aggregate_report, build, fmt, name)
        if isinstance(answer, dict):
            answer.update(
                SealCounts(
                    invalid=sum(r.get("seal_invalid_runs", 0) for r in answer["rows"]),
                    unchecked=sum(r.get("seal_unchecked_runs", 0) for r in answer["rows"]),
                ).fields()
            )
        return answer

    @app.get("/api/reports/cost-burn", dependencies=[Depends(verify_token)])
    async def report_cost_burn(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        format: str = Query(default="json"),
    ) -> Any:
        return await _summed_report(
            lambda: _reports.report_cost_burn(
                capsule_dir, from_ts, to_ts, db_path=db_path, seals=_seal_listing
            ),
            format,
            "cost-burn",
        )

    @app.get("/api/reports/throughput", dependencies=[Depends(verify_token)])
    async def report_throughput(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        resolution: str = Query(default="1d"),
        format: str = Query(default="json"),
    ) -> Any:
        return await _summed_report(
            lambda: _reports.report_throughput(
                capsule_dir, from_ts, to_ts, resolution,
                db_path=db_path, seals=_seal_listing,
            ),
            format,
            "throughput",
        )

    @app.get("/api/reports/executive-summary", dependencies=[Depends(verify_token)])
    async def report_executive_summary(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        format: str = Query(default="json"),
    ) -> Any:
        return await _summed_report(
            lambda: _reports.report_executive_summary(
                capsule_dir, from_ts, to_ts, db_path=db_path, seals=_seal_listing
            ),
            format,
            "executive-summary",
        )

    def _listed_report(
        cols: list[str], rows: list[dict[str, Any]], notes: list[str], fmt: str, name: str
    ) -> Any:
        """A row list; when *notes* say it is cut, the JSON and the CSV answer say so too."""
        if fmt == "csv":
            return _csv_response(cols, rows, name, cut=bool(notes))
        answer: dict[str, Any] = {"columns": cols, "rows": rows, "count": len(rows)}
        return {**answer, "truncated": True, "notes": notes} if notes else answer

    @app.get("/api/reports/evidence-inventory", dependencies=[Depends(verify_token)])
    async def report_evidence_inventory(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        format: str = Query(default="json"),
    ) -> Any:
        cols, rows = await asyncio.to_thread(
            _reports.report_evidence_inventory, from_ts, to_ts, verdicts=_evidence_verdicts
        )
        notes = await asyncio.to_thread(_reports.evidence_inventory_notes)
        return _listed_report(cols, rows, notes, format, "evidence-inventory")

    @app.get("/api/reports/eval-regression", dependencies=[Depends(verify_token)])
    async def report_eval_regression(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        suite: str | None = Query(default=None),
        format: str = Query(default="json"),
    ) -> Any:
        most = _reports.MAX_LISTED_ROWS
        cols, found = await asyncio.to_thread(
            _reports.report_eval_regression, db_path, from_ts, to_ts, suite, limit=most + 1
        )
        return _listed_report(cols, *_reports.cut_rows(found, most), format, "eval-regression")

    @app.get("/api/reports/policy-audit", dependencies=[Depends(verify_token)])
    async def report_policy_audit(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        policy_id: str | None = Query(default=None),
        result: str | None = Query(default=None),
        format: str = Query(default="json"),
    ) -> Any:
        most = _reports.MAX_LISTED_ROWS
        cols, found = await asyncio.to_thread(
            _reports.report_policy_audit, db_path, from_ts, to_ts, policy_id, result, limit=most + 1
        )
        return _listed_report(cols, *_reports.cut_rows(found, most), format, "policy-audit")

    @app.get("/api/reports/seal-verification", dependencies=[Depends(verify_token)])
    async def report_seal_verification(
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
        format: str = Query(default="json"),
    ) -> Any:
        most = _reports.MAX_LISTED_ROWS
        cols, found = await asyncio.to_thread(
            _reports.report_seal_verification, db_path, from_ts, to_ts, limit=most + 1
        )
        return _listed_report(cols, *_reports.cut_rows(found, most), format, "seal-verification")

    @app.get("/api/reports/capsule-compare", dependencies=[Depends(verify_token)])
    async def report_capsule_compare(
        run_a: str = Query(),
        run_b: str = Query(),
        format: str = Query(default="json"),
    ) -> Any:
        cols, rows = await asyncio.to_thread(
            _reports.report_capsule_compare, capsule_dir, run_a, run_b, seals=_seal_listing
        )
        if format == "csv":
            return _csv_response(cols, rows, "capsule-compare")
        invalid = sum(
            1
            for row in rows
            if row["field"] == SEAL_INVALID_FIELD
            for side in ("value_a", "value_b")
            if row[side] is True
        )
        return {
            "columns": cols,
            "rows": rows,
            "count": len(rows),
            **SealCounts(invalid=invalid).fields(),
        }

    @app.get("/api/reports/release-comparison", dependencies=[Depends(verify_token)])
    async def report_release_comparison(
        version_a: str = Query(),
        version_b: str = Query(),
        format: str = Query(default="json"),
    ) -> Any:
        cols, rows = await asyncio.to_thread(
            _reports.report_release_comparison, db_path, version_a, version_b
        )
        if format == "csv":
            return _csv_response(cols, rows, "release-comparison")
        return {"columns": cols, "rows": rows, "count": len(rows)}

    # ---------- generic compliance-export registry (ADR-0200 §2) ----------
    # One router + one dynamic panel for the Wave-A CLI-only exporters; every
    # export is audit-logged with its cli_equivalent (disclosure artifacts
    # leave the trust boundary). Audit sink injected, not imported.
    # Registered LAST: its POST /api/compliance/export/{kind} path parameter
    # must not shadow the bespoke literal routes (rocrate, c2pa, hipaa-proof,
    # ...) — Starlette matches routes in registration order.
    app.include_router(
        build_compliance_exports_router(
            verify_token,
            capsule_dir=capsule_dir,
            audit_log=audit.append,
            find_run=_manifest_run_ids.lookup,
        )
    )

    return app


# ---------- helpers ----------


def _require_path_segment(value: object, field: str) -> str:
    """Return *value* if it is one safe path segment, else raise HTTP 400.

    For request values a route joins onto a server directory (a node id, a
    capsule id, a run id). ``/``, ``\\``, NUL and other control characters,
    any ``..`` and an absolute value are refused, so the join can never leave
    that directory. The rule is :func:`novafabric._safe_path.require_path_segment`,
    shared with ``nova server``, ``nova import`` and the evidence exporters.
    """
    from novafabric._safe_path import UnsafePathSegmentError, require_path_segment

    text = str(value).strip() if value is not None else ""
    try:
        return require_path_segment(text, field)
    except UnsafePathSegmentError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid {field}: must be a single name without '/', '\\' or '..'",
        ) from exc


def _ratchet_state_public(state: Any) -> dict[str, Any]:
    """A ratchet state as a response may show it: never the chain key.

    The chain key is the forward-secure secret the ratchet erases on rotation;
    a copy in an HTTP response (or a proxy log) would defeat that.
    """
    data = state.model_dump(mode="json")
    data.pop("chain_key_hex", None)
    return dict(data)


def _file_response(filepath: str, handle: BinaryIO, cap: int) -> dict[str, Any]:
    """Body of ``GET /api/runs/{id}/file/{path}`` from an already-open file.

    Bounded-memory serving: never read more than *cap* bytes from disk, so one
    request for a huge artifact cannot balloon server RSS.
    """
    size = os.fstat(handle.fileno()).st_size
    head = handle.read(cap + 1)
    truncated = len(head) > cap or size > cap
    head = head[:cap]
    if filepath.endswith(".jsonl"):
        text = head.decode("utf-8", errors="replace")
        raw_lines = split_lines(text)
        if truncated and raw_lines and not text.endswith("\n"):
            raw_lines = raw_lines[:-1]  # a cut-off last line is dropped, never half-parsed
        lines: list[Any] = []
        for raw in raw_lines:
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                lines.append(json.loads(stripped))
            except ValueError:
                if not truncated:
                    raise HTTPException(
                        status_code=422, detail=f"{filepath} is not valid JSONL"
                    ) from None
                continue
        if not truncated:
            return {"filename": filepath, "lines": lines}
        return {"filename": filepath, "lines": lines, "truncated": True, "size_bytes": size}
    content = head.decode("utf-8", errors="replace")
    if not truncated:
        return {"filename": filepath, "content": content}
    return {"filename": filepath, "content": content, "truncated": True, "size_bytes": size}


def _kg_status_public(status: dict[str, Any]) -> dict[str, Any]:
    """The known fields of ``KGStore.get_status()``, its error text withheld.

    The store reports a failure as ``error: str(exc)`` (the ``nova kg status``
    CLI shows it); a response carries the fields below only, with the error
    replaced by a reference to the server log.
    """
    # One constant key at a time, so no other value of the store's dict is copied.
    public: dict[str, Any] = {}
    if "store" in status:
        public["store"] = status["store"]
    if "store_health" in status:
        public["store_health"] = status["store_health"]
    if "edge_count" in status:
        public["edge_count"] = status["edge_count"]
    if "node_counts" in status:
        public["node_counts"] = status["node_counts"]
    if "db_path" in status:
        public["db_path"] = status["db_path"]
    if status.get("error"):
        public["error"] = withheld_text(str(status["error"]), where="KG status")
    return public


#: Its values are free text and are not recorded.
_INCIDENT_OPEN: Final = nova_command(
    "nova incident open",
    options=[
        ("--title", gap("title")), ("--classification", gap("classification")),
        ("--severity", gap("severity")), ("--occurred-at", gap("time")),
    ],
)


def _one_or_all(name: str, run_id: str) -> list[str]:
    return nova_argv(name, run_id) if run_id else nova_argv(name, options=["--all"])


def _sigstore_verify_command(capsule_id: str) -> str:
    return nova_command(
        "nova verify", gap("capsule_dir"),
        options=[("--backend", "sigstore"), ("--capsule-id", capsule_id)],
        options_first=True,
    )


#: The command that does what an examiner export does, by format.
_EXAMINER_LINES: Final[dict[str, Callable[[str, str], list[str]]]] = {
    "bagit": lambda run, _: nova_argv(
        "nova export-examiner bagit", run,
        options=[("--data-dir", gap("capsule_dir")), ("--output-dir", gap("output_dir"))],
    ),
    "pccp": lambda run, baseline: nova_argv(
        "nova export-examiner pccp",
        options=[
            ("--baseline", baseline), ("--proposed", run),
            ("--data-dir", gap("capsules_dir")), ("--output", gap("output")),
        ],
    ),
    "iso42001": lambda _run, _: nova_argv(
        "nova export-examiner iso42001",
        options=[
            ("--data-dir", gap("capsules_dir")), ("--period", gap("period")),
            ("--output", gap("output")),
        ],
    ),
}


def _examiner_argv(call: Mapping[str, Any]) -> list[str]:
    """The command for an examiner export; none for a format there is no command for."""
    line = _EXAMINER_LINES.get(str(call["format"]))
    run = or_gap(sent(call, "run_id"), "run_id")
    if not line:
        return []
    words = line(run, sent(call, "baseline_run_id") or run)
    waiver = _waiver_flag(call) if call["format"] == "bagit" else None
    return [*words, waiver] if waiver else words


def _shown_db_path(public: dict[str, Any], *, full: bool) -> dict[str, Any]:
    """*public* with its ``db_path``, if it has one, as this caller may see it."""
    if "db_path" in public:
        public["db_path"] = shown_path(public["db_path"], full=full)
    return public


def _kg_init_note(path: Path, *, full: bool) -> str:
    """How to create a missing KG store. A shortened path would name another place."""
    if full:
        command = nova_command("nova kg init", options=[("--path", path)])
        return f"Run `{command}` to create the store."
    return "Run `nova kg init` on the server to create the store."


def _shown_replays(
    run_ids: Iterable[str], capsule_dir: Path, *, full: bool
) -> dict[str, str | None]:
    """Which of *run_ids* are replays outside *capsule_dir*, each with its path if *full*.

    For a refusal's ``nova diff`` command. A shortened path would name another place, so
    a caller who is not shown the full one gets ``None``. File checks only: a server that
    refuses because it is busy parses no manifest here.
    """
    shown: dict[str, str | None] = {}
    for run_id in run_ids:
        replay = replay_path(run_id)
        if replay is not None and not (capsule_dir / run_id).is_dir():
            shown[run_id] = str(replay.absolute()) if full else None
    return shown


def _resolve_run_or_replay(run_id: str, capsule_dir: Path) -> Path:
    """:func:`_resolve_capsule`, or the capsule of a replay of a run in *capsule_dir*.

    ``nova replay`` writes outside the capsule store by default. For read-only routes
    alone: a replay is not a run of the store, so it is not deleted, held or exported
    as one. When the run it was made from is not in the store, that run is the 404.
    """
    try:
        return _resolve_capsule(run_id, capsule_dir)
    except HTTPException as exc:
        found = replay_capsule(run_id) if exc.status_code == 404 else None
        if found is None:
            raise
    cdir, source_run_id = found
    _resolve_capsule(source_run_id, capsule_dir)
    return hold_capsule(_refuse_top_level_links(cdir))


def _iso_period(value: object) -> tuple[_dt.datetime, _dt.datetime]:
    """``(start, end)`` of an ISO 42001 audit period; 422 on a malformed one.

    *value* is ``YYYY-MM-DD/YYYY-MM-DD`` (as ``nova export-examiner iso42001
    --period`` takes it) or absent, which means the trailing 365 days.
    """
    datetime, timedelta, timezone = _dt.datetime, _dt.timedelta, _dt.timezone
    if value is None:
        end = datetime.now(timezone.utc)
        return end - timedelta(days=365), end
    try:
        first, second = str(value).split("/")
        lower, upper = _utc_bound(first), _utc_bound(second)
        if lower is None or upper is None:
            raise ValueError("empty bound")
        start, end = lower, upper
    except ValueError:
        raise HTTPException(
            status_code=422, detail="period must be YYYY-MM-DD/YYYY-MM-DD"
        ) from None
    if end < start:
        raise HTTPException(status_code=422, detail="period ends before it starts")
    return start, end


class _RefreshFailureLog:
    """Log a background loop's failures without flooding: on start, on change, on recovery."""

    def __init__(self, what: str) -> None:
        self._what = what
        self._last: str | None = None

    def failed(self, exc: BaseException) -> None:
        key = f"{type(exc).__name__}: {exc}"
        if key != self._last:
            logger.warning("%s failed (data may be stale): %s", self._what, key)
            self._last = key

    def succeeded(self) -> None:
        if self._last is not None:
            logger.info("%s recovered after: %s", self._what, self._last)
            self._last = None


def _resolve_sealed_capsule(run_id: str, capsule_dir: Path) -> Path:
    """:func:`_resolve_capsule`, plus a sealed directory whose ``capsule.yaml`` is gone.

    The verify route must answer for a capsule whose manifest was deleted or
    renamed after sealing — ``valid: false``, naming the missing manifest — not 404
    as if the run had never existed.
    """
    try:
        return _resolve_capsule(run_id, capsule_dir)
    except HTTPException as exc:
        candidate = capsule_dir / run_id
        if exc.status_code != 404 or candidate.is_symlink() or not candidate.is_dir():
            raise
        if not os.path.lexists(candidate / ".seal"):
            raise
        return hold_capsule(_refuse_top_level_links(candidate))


def _log_seed_omissions(result: dict[str, Any]) -> None:
    """A startup or background topology seed has no caller to read ``errors``: log them."""
    errors = result.get("errors") or []
    if errors:
        logger.warning(
            "topology: the seeded graph is incomplete (%d problem(s)): %s",
            len(errors),
            "; ".join(str(e) for e in errors[:3]),
        )


def _per_check_fields(report: Any) -> dict[str, Any]:
    """The per-check facts of one ``verify_capsule`` report (additive fields)."""
    from novafabric.trust.novaseal.identity_trust import (  # noqa: PLC0415
        IDENTITY_TRUST_STATEMENTS,
    )

    result = report.result
    binding = report.binding
    intent = result.signing_intent
    return {
        "identity_statement": IDENTITY_TRUST_STATEMENTS.get(result.identity_trust),
        "pae_encoding": result.pae_encoding,
        "signing_intent": intent.value if intent is not None else None,
        "signing_intent_status": result.signing_intent_status,
        "timestamp_present": result.timestamp_present,
        "timestamp_strict": result.timestamp_strict,
        "log_notes": list(result.log_notes),
        "capsule_id_ok": report.capsule_id_ok,
        # Which manifest the seal binds, and whether each half of the
        # ADR-0251 binding ran: `*_present` False is "not checked", never a pass.
        "manifest_file": binding.manifest_name,
        "manifest_present": binding.manifest_present,
        "manifest_ok": binding.manifest_ok,
        "unsealed_manifests": list(binding.unsealed_manifests),
        "unsealed_refs": list(binding.unsealed_refs),
        "evidence_digests_present": binding.digests_present,
        "evidence_digests_ok": binding.digests_ok,
        "binding_errors": binding.failure_reasons(),
        # Chain checks run only against anchors novaseal.yaml supplies here.
        "ca_chain_checked": report.chain_check is not None,
        "ca_chain_ok": report.chain_ok if report.chain_check is not None else None,
        "ca_chain_reason": report.chain_check.reason if report.chain_check is not None else None,
        # ADR-0327: the trusted timestamp the chain was validated at; null means "now".
        "ca_chain_validated_at": (
            report.chain_check.validated_at if report.chain_check is not None else None
        ),
        "tsa_chain_checked": report.tsa_check is not None,
        "tsa_chain_ok": report.tsa_ok if report.tsa_check is not None else None,
        "tsa_chain_reason": report.tsa_check.reason if report.tsa_check is not None else None,
        "capture_tampered": report.capture_tampered,
        "special_entries": list(report.special_entries),
        # As `nova verify --json`: null, not [], when the per-file check did not run.
        "not_covered_by_seal": list(binding.unlisted) if binding.digests_present else None,
    }


def _evidence_facts(
    cdir: Path, bounds: tuple[int, int, int, int, int] | None = None
) -> dict[str, Any]:
    """Redaction proof, recorded inputs and completeness of one capsule (#271).

    Counts and one digest only, never content. No link is followed, and a file
    that cannot be read, or is over one of *bounds*, is said to be unusable rather
    than empty.
    """
    import hashlib  # noqa: PLC0415
    import io  # noqa: PLC0415

    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415
    from novafabric._capsule_incomplete import (  # noqa: PLC0415
        incomplete_capsule_kind,
        incomplete_capsule_message,
        not_json_lines,
        streams_to_check,
    )
    from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits  # noqa: PLC0415
    from novafabric.serve.run_detail_read import read_bounded_file  # noqa: PLC0415

    def _bytes(name: str) -> bytes | None:
        try:
            if bounds is None:
                return read_capsule_file(cdir, name, operation="nova serve")
            return read_bounded_file(cdir, name, ReadLimits(*bounds))
        except (CapsuleEntryError, OSError, ComparisonTooLargeError):
            return None

    proof_path = cdir / "redaction-proof.json"
    present = os.path.lexists(proof_path)
    raw = _bytes(proof_path.name) if present else None
    findings: Any = None
    skips: Any = []
    if raw is not None:
        try:
            proof = json.loads(raw)
            findings = proof.get("findings")
            skips = proof.get("unsafe_skips", [])
        except (ValueError, AttributeError):
            findings = None
    usable = isinstance(findings, list) and isinstance(skips, list)

    assets: int | None = 0
    if os.path.lexists(cdir / "assets.jsonl"):
        lines = _bytes("assets.jsonl")
        assets = None if lines is None else sum(1 for line in lines.splitlines() if line.strip())
    inputs = 0
    for root, _dirs, files in os.walk(cdir / "inputs", followlinks=False):
        inputs += sum(1 for name in files if not os.path.islink(os.path.join(root, name)))

    # None: a stream could not be read, is over a bound or was left out of the list,
    # so nobody looked.
    not_json = 0
    streams, left_out = streams_to_check(cdir)
    all_read = left_out is None
    for stream in streams if all_read else []:
        data = _bytes(stream)
        if data is None:
            all_read = False
            break
        not_json += not_json_lines(io.BytesIO(data), torn_too=True)[0]

    kind = incomplete_capsule_kind(cdir)
    return {
        "redaction_proof": {
            "present": present,
            "usable": usable,
            "sha256": None if raw is None else f"sha256:{hashlib.sha256(raw).hexdigest()}",
            "findings_total": len(findings) if usable else None,
            "unsafe_skips": len(skips) if usable else None,
        },
        "recorded_inputs": {"input_files": inputs, "asset_records": assets},
        "capture_incomplete": None if kind is None else incomplete_capsule_message(kind, cdir),
        "unreadable_lines": not_json if all_read else None,
    }


def _read_limits(bounds: tuple[int, int, int, int, int]) -> "ReadLimits":
    from novafabric.diff._engine import ReadLimits  # noqa: PLC0415

    return ReadLimits(*bounds)


def _crate_bytes(cdir: Path, *, hidden: bool) -> int:
    """The bytes of the files an RO-Crate of *cdir* could pack, from their sizes.

    *hidden* says whether the crate packs files hidden by their name.
    """
    from novafabric.compliance.export._left_out import is_hidden  # noqa: PLC0415

    total = 0
    for folder, _, names in os.walk(cdir):  # no link below cdir is followed
        for name in names:
            path = Path(folder) / name
            if not hidden and is_hidden(path.relative_to(cdir).as_posix()):
                continue
            try:
                found = path.lstat()
            except OSError:  # gone, or one the export reports
                continue
            if stat.S_ISREG(found.st_mode):
                total += found.st_size
    return total


_UNUSABLE_PROOF_DETAIL = (
    "redaction-proof.json cannot be used: it is not a well-formed redaction proof"
)


def _proof_document(
    cdir: Path, bounds: tuple[int, int, int, int, int] | None = None
) -> dict[str, Any]:
    """The capsule's redaction proof; a 422 with fixed text unless it is a JSON object.

    Raises:
        ComparisonTooLargeError: the proof is over one of *bounds*.
    """
    try:
        if bounds is None:
            text = read_capsule_text(cdir, "redaction-proof.json", operation="nova serve")
        else:
            from novafabric.diff._engine import ReadLimits  # noqa: PLC0415
            from novafabric.serve.run_detail_read import read_bounded_file  # noqa: PLC0415

            text = read_bounded_file(
                cdir, "redaction-proof.json", ReadLimits(*bounds)
            ).decode("utf-8")
        proof = json.loads(text)
    except (ValueError, RecursionError, CapsuleEntryError) as exc:
        raise HTTPException(
            status_code=422, detail=_UNUSABLE_PROOF_DETAIL
        ) from without_document(exc)
    if not isinstance(proof, dict):
        raise HTTPException(status_code=422, detail=_UNUSABLE_PROOF_DETAIL)
    return proof


def _require_countable_findings(proof: dict[str, Any]) -> None:
    """A 422 unless the proof's findings can be listed and its counts added to."""
    findings = proof.get("findings")
    counts = proof.get("findings_count", {})
    by_severity = counts.get("by_severity", {}) if isinstance(counts, dict) else None
    if not (
        isinstance(findings, list)
        and all(isinstance(finding, dict) for finding in findings)
        and isinstance(by_severity, dict)
        and all(type(number) is int for number in by_severity.values())
    ):
        raise HTTPException(status_code=422, detail=_UNUSABLE_PROOF_DETAIL)


def _require_ranked_findings(findings: Any) -> None:
    """A 422 for a finding with no known severity, which ``nova scan-secrets`` refuses.

    A gate cannot rank it, so it must not pass one.
    """
    from novafabric.cli.scan_secrets import _SEVERITY_ORDER  # noqa: PLC0415

    if not isinstance(findings, list):
        return
    for index, finding in enumerate(findings):
        if not (isinstance(finding, dict) and finding.get("severity") in _SEVERITY_ORDER):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"redaction-proof.json cannot be used: findings[{index}].severity is "
                    f"missing or unknown (expected one of {', '.join(_SEVERITY_ORDER)})"
                ),
            )


def _strip_spec(asset_row: dict[str, Any]) -> dict[str, Any]:
    """Return a list-friendly subset of the asset row (drops the verbose spec_json)."""
    summary = {
        "id": asset_row.get("id"),
        "name": asset_row.get("name"),
        "version": asset_row.get("version"),
        "asset_type": asset_row.get("asset_type"),
        "status": asset_row.get("status"),
        "created_at": asset_row.get("created_at"),
        "promoted_at": asset_row.get("promoted_at"),
        "git_commit_sha": asset_row.get("git_commit_sha"),
    }
    # Only the list query counts eval results; elsewhere the field is absent.
    if "eval_results_total" in asset_row:
        summary["eval_results_total"] = asset_row["eval_results_total"]
    return summary

# Shared constant-time comparison (hash-then-compare, no length leak).
_consteq = token_matches
