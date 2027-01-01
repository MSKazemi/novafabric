"""Capsules resource — /v0/capsules.

Implements:
  GET    /v0/capsules                  list (keyset pagination, ADR-0206 experimental)
  POST   /v0/capsules                  upload capsule ZIP (multipart/form-data)
  GET    /v0/capsules/{run_id}         get capsule detail
  DELETE /v0/capsules/{run_id}         governed delete (ADR-0206, experimental)
  POST   /v0/capsules/bulk-delete      bounded bulk delete (ADR-0206, experimental)
  POST   /v0/capsules/{run_id}/scores  submit an external score (ADR-0119, experimental)
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import sqlite3
import time
import uuid
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

import anyio
import yaml
from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, FailFast, Field
from starlette.concurrency import run_in_threadpool

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleFileTooLargeError,
    CapsuleLinkError,
    CapsuleRequiredFileError,
    CapsuleRootChangedError,
    CapsuleSpecialFileError,
    read_required_capsule_member,
)
from novafabric._capsule_manifest import _MAX_MANIFEST_BYTES as MAX_MANIFEST_BYTES
from novafabric._command_line import gap, nova_command
from novafabric._decode_error import without_document
from novafabric._paths import dashboard_audit_path
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    is_reserved_store_name,
    safe_child,
)
from novafabric._utf8 import encodable

# Imported eagerly, unlike the rest of this module's novafabric.eval imports:
# the route decorator needs the model at import time to describe the request
# body in the OpenAPI document (ADR-0227).
from novafabric.eval.score_submission import (
    ScoreSubmissionRequest as _ScoreSubmissionRequest,
)
from novafabric.retention.deferred_scrub import DeferredScrub
from novafabric.retention.derived import (
    GraphEntry,
    RunIdDirs,
    drop_derived_rows,
    forget_in_knowledge_graph,
    graph_entry,
    not_erased,
    set_ingest_tracked,
)
from novafabric.retention.external import ExternalStores
from novafabric.retention.holds import HoldLocations
from novafabric.serve import off_loop
from novafabric.serve.refusal_text import delete_refusal, path_refusal, score_refusal
from novafabric.serve.safe_errors import client_error_text, withheld_text
from novafabric.serve.seal_listing import SealListing
from novafabric.server import capsule_delete, capsule_index, ingest
from novafabric.server.auth import AuthContext
from novafabric.server.capsule_store import (
    CapsuleAlreadyStoredError,
    CapsuleNotSealedError,
    CapsuleNotStoredError,
    CapsuleRejectedError,
    CapsuleStore,
    CapsuleStoreError,
    CapsuleStoreUnavailableError,
    CapsuleUnreadableError,
    FilesystemCapsuleStore,
    capsule_is_there,
)
from novafabric.server.config import ServerConfig
from novafabric.server.deps import (
    get_capsule_dir,
    get_capsule_store,
    get_config,
    get_db_path,
    get_hold_locations,
    get_metadata_store_dep,
    require_local_capsules,
)
from novafabric.server.errors import (
    STORE_UNAVAILABLE,
    BadRequestError,
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    StorageWriteError,
    ValidationError,
    capsule_unreadable_text,
    error_response,
)
from novafabric.server.pagination import (
    InvalidCursorError,
    clamp_limit,
    encode_cursor,
    encode_keyset_cursor,
    parse_cursor,
)
from novafabric.server.quotas import enforce_storage_quota
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import hold_files
from novafabric.server.resource_schemas import BulkDeleteResponse, CapsuleDeleted
from novafabric.server.route_audit import UNAVAILABLE_CODE, UNWRITABLE, audited, note
from novafabric.server.run_hold import (
    RUN_CHANGED,
    RUN_CHANGED_CODE,
    held_for_delete,
    hold_run_directory,
    run_changed_error,
)
from novafabric.server.schemas import (
    LEGACY_CURSOR_HEADERS,
    CapsuleDetail,
    CapsuleListResponse,
    CapsuleSummary,
    ScoreSubmissionResult,
    answers,
    error_responses,
    request_body,
)
from novafabric.server.step_up import require_step_up

router = APIRouter(prefix="/capsules", tags=["capsules"])
logger = logging.getLogger(__name__)


def _unpack_slot(request: Request, limits: Any) -> AbstractAsyncContextManager[Any]:
    """Bound how many capsules one worker unpacks concurrently (B15).

    The limiter is per app instance (so per uvicorn worker) and created lazily
    on first use, because it must be constructed inside the running event loop.
    Sized by ``server.ingest.max_concurrent_unpack``; a config change takes
    effect on restart, which is when workers are re-created anyway.
    """
    limiter = getattr(request.app.state, "unpack_limiter", None)
    if limiter is None:
        limiter = anyio.Semaphore(int(limits.max_concurrent_unpack))
        request.app.state.unpack_limiter = limiter
    return limiter

# Matches OrphanManager.pending_parent_timeout_s default (FR-14).
_ORPHAN_TIMEOUT_S: float = 86_400.0


def _deferred_scrub(request: Request) -> DeferredScrub:
    """The app's scrubber, which reduces what deletes leave of their text."""
    scrubber = getattr(request.app.state, "deferred_scrub", None)
    if scrubber is None:
        scrubber = request.app.state.deferred_scrub = DeferredScrub()
    return scrubber


def _notify_webhooks_capsule_created(request: Request, run_id: str) -> None:
    """ADR-0205: non-blocking `capsule.created` fan-out to the webhook registry.

    Fail-safe by construction (ADR-0137 D4 inherited): no dispatcher (feature
    disabled) → no-op; any failure is swallowed — a webhook problem must never
    delay or fail a capsule upload.
    """
    try:
        dispatcher = getattr(request.app.state, "webhook_dispatcher", None)
        if dispatcher is None:
            return
        from novafabric.events.model import (
            EventType,
            LifecycleEvent,
            Subject,
            SubjectKind,
        )

        dispatcher.enqueue_event(
            LifecycleEvent(
                type=EventType.CAPSULE_CREATED,
                subject=Subject(kind=SubjectKind.CAPSULE, ref=run_id),
                payload={"source": "server.upload"},
            )
        )
    except Exception:  # noqa: BLE001 — never blocks or fails the upload
        pass


def _record_usage_capsule_created(
    request: Request, run_id: str, dest: Path, auth: AuthContext | None
) -> None:
    """ADR-0208: meter one published capsule (count + unpacked bytes).

    Fail-safe by construction (spec: metering failures never fail the upload
    — ledger+counter are atomic with each other, best-effort relative to the
    filesystem publish). Inert unless the ADR-0179 master switch AND
    ``server.usage.metering_enabled`` are on. Runs only AFTER the atomic
    rename published the capsule (spec ordering: a crash between publish and
    count undercounts by ≤ 1, caught by drift/reconciliation).
    """
    try:
        from novafabric.server import usage

        config: ServerConfig = request.app.state.config
        if not usage.metering_active(config):
            return
        db_path = Path(config.db_path) if config.db_path else None
        attribution = usage.resolve_attribution(auth, db_path)
        usage.record_capsule_upload(
            run_id=run_id,
            size_bytes=usage.dir_size_bytes(dest),
            attribution=attribution,
            actor=auth.subject if auth is not None else "unknown",
            db_path=db_path,
            rollup_retention_months=config.usage.rollup_retention_months,
            ledger_retention_months=config.usage.ledger_retention_months,
        )
        ws_checker = getattr(request.app.state, "workspace_quota_checker", None)
        if ws_checker is not None:
            ws_checker.invalidate(attribution.workspace)
        org_checker = getattr(request.app.state, "org_quota_checker", None)
        if org_checker is not None:  # ADR-0294 D1
            org_checker.invalidate(None)  # a shared slug counts toward another org
    except Exception:  # noqa: BLE001 — metering must never fail the upload
        _audit_metering_failure("capsule_upload_metering_failed", run_id)


def _record_usage_capsule_deleted(request: Request, run_id: str, actor: str) -> None:
    """ADR-0208 D3: append negative ledger rows for one deleted capsule.

    Budgets then reflect reclaimed storage. Mirrors the capsule's original
    metered rows; a pre-metering capsule records nothing (attribution would
    be guesswork — spec refuses it; the delete shows up via drift instead).
    Fail-safe: an accounting failure never fails the delete.
    """
    try:
        from novafabric.server import usage

        config: ServerConfig = request.app.state.config
        if not usage.metering_active(config):
            return
        db_path = Path(config.db_path) if config.db_path else None
        workspace = usage.record_capsule_delete(
            run_id=run_id,
            actor=actor,
            db_path=db_path,
            rollup_retention_months=config.usage.rollup_retention_months,
            ledger_retention_months=config.usage.ledger_retention_months,
        )
        if workspace is not None:
            ws_checker = getattr(
                request.app.state, "workspace_quota_checker", None
            )
            if ws_checker is not None:
                ws_checker.invalidate(workspace)
            org_checker = getattr(request.app.state, "org_quota_checker", None)
            if org_checker is not None:  # ADR-0294 D1: org of the row unknown here
                org_checker.invalidate(None)
    except Exception:  # noqa: BLE001 — metering must never fail the delete
        _audit_metering_failure("capsule_delete_metering_failed", run_id)


def _audit_metering_failure(action: str, run_id: str) -> None:
    """Spec: metering failures are logged + audited, never raised."""
    import logging

    logging.getLogger(__name__).warning(
        "%s for run_id=%s", action, run_id, exc_info=True
    )
    try:
        _audit_append(
            action=action,
            args={"run_id": run_id},
            cli_equivalent="n/a (server usage metering, ADR-0208)",
            actor_token_fp="usage",
            result="error",
        )
    except Exception:  # noqa: BLE001 — the audit fallback itself never raises
        pass


def _is_valid_uuid(s: str) -> bool:
    """Return True if *s* is a parseable UUID string."""
    try:
        import uuid as _u
        _u.UUID(s)
        return True
    except (ValueError, AttributeError):
        return False


# ---------- list ----------


async def _flag_broken_seals(request: Request, items: list[dict[str, Any]]) -> None:
    """Set ``seal_invalid`` on each listed item whose seal does not verify.

    *items* is one page, so at most ``limit`` capsules are verified. Each carries
    its directory as ``capsule_path``, which is removed here and never answered.
    The verifier hashes evidence files, so it runs off the event loop.
    """
    listing = getattr(request.app.state, "seal_listing", None)
    if listing is None:
        listing = request.app.state.seal_listing = SealListing()
    await run_in_threadpool(listing.flag, items)
    for item in items:
        item.pop("capsule_path", None)


@router.get(
    "",
    response_model=None,
    operation_id="listCapsules",
    summary="List run capsules",
    responses={
        200: {
            "model": CapsuleListResponse,
            "description": (
                "A page of run capsules. `total` is present on the first page "
                "only — keyset pages omit it by design (ADR-0206)."
            ),
            "headers": LEGACY_CURSOR_HEADERS,
        },
        **error_responses(400, 401, 403, 409, 422),
    },
)
async def list_capsules(
    request: Request,
    response: Response,
    limit: int = Query(default=50, ge=1, le=500),
    cursor: str | None = Query(default=None),
    store: Annotated[CapsuleStore, Depends(get_capsule_store)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    config: Annotated[ServerConfig, Depends(get_config)] = None,  # type: ignore[assignment]
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """List capsules — keyset (seek) pagination, ADR-0206 P1 (experimental).

    Sort order is pinned to ``created_at DESC, run_id DESC``; ``next_cursor``
    is an opaque v1 keyset cursor. Legacy ``{"offset": N}`` cursors are still
    served by the old materialized path for one deprecation cycle (ADR-0188)
    and carry a ``Deprecation: true`` response header. A non-empty cursor
    that fails strict decoding is a 400 ``invalid_cursor``.

    An item whose capsule has a seal that does not verify carries
    ``seal_invalid: true``.
    """
    limit = clamp_limit(limit)
    try:
        parsed = parse_cursor(cursor)
    except InvalidCursorError as exc:
        raise BadRequestError(str(exc), code="invalid_cursor")

    if parsed.kind == "offset":
        if not config.pagination.legacy_offset_cursors:
            raise BadRequestError(
                "legacy offset cursors are sunset (ADR-0188); restart the "
                "listing without a cursor to receive keyset cursors",
                code="invalid_cursor",
            )
        # Legacy path, unchanged behavior + deprecation signal (ADR-0188).
        def _offset_page() -> tuple[list[dict[str, Any]], int]:
            # Every manifest is read for the total; only the page is kept.
            kept: list[dict[str, Any]] = []
            seen = 0
            for m in store.scan_manifests():
                if parsed.offset <= seen < parsed.offset + limit:
                    kept.append(
                        _capsule_summary(_named(m, getattr(m, "capsule_dir", Path()).name))
                        | {"capsule_path": str(getattr(m, "capsule_dir", ""))}
                    )
                seen += 1
            return kept, seen

        page, seen = await run_in_threadpool(_offset_page)
        after = parsed.offset + limit
        next_cursor = encode_cursor(after) if after < seen else None
        await _flag_broken_seals(request, page)
        response.headers["Deprecation"] = "true"
        return {"items": page, "next_cursor": next_cursor, "total": seen}

    from novafabric.registry.runs_cache import query_runs

    def _page() -> tuple[list[dict[str, Any]], int]:
        return capsule_index.read_synced(
            store, db_path, lambda conn: query_runs(conn, limit=limit + 1, after=parsed.key)
        )

    rows, total = await run_in_threadpool(_page)

    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "run_id": r.get("run_id"),
            "status": r.get("status") or "unknown",
            "created_at": r.get("created_at"),
            "finished_at": r.get("finished_at"),
            "duration_ms": r.get("duration_ms"),
            "command": r.get("command"),
            "exit_code": r.get("exit_code"),
            "capsule_path": r.get("capsule_path"),
        }
        for r in rows
    ]
    await _flag_broken_seals(request, items)
    next_cursor = (
        encode_keyset_cursor(rows[-1].get("created_at"), str(rows[-1]["run_id"]))
        if has_more
        else None
    )
    body: dict[str, Any] = {"items": items, "next_cursor": next_cursor}
    if parsed.kind == "first":
        # First page keeps `total` (cheap COUNT on the index); v1-cursor
        # pages omit it — an exact total is the O(N) scan keyset eliminates.
        body["total"] = total
    return body


# ---------- upload ----------


@router.post(
    "",
    status_code=201,
    response_model=None,
    operation_id="uploadCapsule",
    summary="Upload a run capsule archive",
    responses={
        201: {"model": CapsuleSummary, "description": "The stored capsule."},
        **error_responses(400, 401, 403, 409, 413, 422, 507),
    },
)
@audited("upload_capsule", operation="POST /v0/capsules")
async def upload_capsule(
    request: Request,
    capsule: UploadFile,
    store: Annotated[CapsuleStore, Depends(get_capsule_store)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    config: Annotated[ServerConfig, Depends(get_config)] = None,  # type: ignore[assignment]
    _auth: Annotated[AuthContext, Depends(require_role(Role.writer))] = None,  # type: ignore[assignment]
    # ADR-0179 second slice: storage quota (warn-then-reject) at capsule ingest.
    _quota: Annotated[None, Depends(enforce_storage_quota)] = None,
) -> dict[str, Any]:
    """Accept a capsule ZIP, spool it to disk, unpack it under the capsule_dir.

    ADR-0203 P1 (experimental): the body is size-capped (413
    ``payload_too_large``), streamed to a disk spool in bounded chunks,
    guarded against zip bombs and ``..``-traversal members (422
    ``zip_guard_violation``), extracted member-by-member into a temp
    directory, and published atomically via rename — a failed request never
    leaves a partial ``capsule_dir/<run_id>``. A full store answers 507
    ``storage_full``, a read-only one 503 ``storage_not_writable``.
    """
    limits = config.ingest

    # Step 1 — Content-Length fast path (no body read on rejection).
    ingest.check_content_length(request.headers.get("content-length"), limits)

    # Step 2 — chunked spool to disk; authoritative size enforcement.
    spool_dir = store.staging_dir
    with ingest.storage_refusals():
        spool_path, received = await ingest.spool_upload(capsule, spool_dir, limits)
    if received == 0:
        spool_path.unlink(missing_ok=True)
        raise BadRequestError("Capsule file is empty.")

    # Steps 3-7 are blocking CPU + disk work (zip open, guarded reads,
    # member-by-member extraction, atomic rename). B15: they used to run inline
    # here, on the worker's event loop, so a single upload monopolised the whole
    # worker for its entire ~130 ms service time. A 314-VM fleet measured the
    # consequence exactly -- accepted throughput pinned at workers / service
    # time (61.6 req/s on 8 workers), flat to 1.036x across a 9x span of offered
    # load, while p99 climbed to 26.8 s. The host was never resource-bound
    # (CPU ~20%): it was serialised, not saturated. Running the blocking section
    # in the threadpool lets one worker overlap uploads; the semaphore bounds
    # how many it may unpack at once so this cannot become unbounded concurrent
    # extraction.
    async with _unpack_slot(request, limits):
        with ingest.storage_refusals():
            run_id, manifest, dest = await run_in_threadpool(
                _unpack_and_publish, spool_path, spool_dir, store, limits
            )

    return await run_in_threadpool(
        _index_and_meter, request, run_id, manifest, dest, db_path, store, _auth
    )


def _unpack_and_publish(
    spool_path: Path,
    spool_dir: Path,
    store: CapsuleStore,
    limits: Any,
) -> tuple[str, dict[str, Any], Path | None]:
    """Steps 3-7, off the event loop. Raises the same errors as before.

    Returns ``(run_id, manifest, dest)``. The cleanup invariant is unchanged:
    the spool file and any temp directory go away on every exit path, so a
    failed request never leaves a partial ``capsule_dir/<run_id>``.
    """
    tmp_root: Path | None = None
    try:
        # Step 3 — open from disk; central-directory prechecks.
        try:
            ingest.check_directory_size(spool_path, limits)
            zf = zipfile.ZipFile(spool_path)
        except zipfile.BadZipFile:
            raise BadRequestError("Uploaded file is not a valid ZIP archive.")
        with zf:
            ingest.precheck_central_directory(zf, limits)

            # Step 4 — manifest peek (guarded read) + unchanged checks.
            names = zf.namelist()
            if not any(PurePosixPath(n).name == "capsule.yaml" for n in names):
                raise BadRequestError("ZIP does not contain a capsule.yaml file.")

            # The member extraction publishes at the capsule root, not the
            # first name that merely ends in capsule.yaml (review server-08).
            manifest_bytes = ingest.read_member_guarded(
                zf, ingest.manifest_member(names), limits
            )
            try:
                manifest = _bounded_yaml.safe_load(manifest_bytes)
            except _bounded_yaml.YamlLimitError as exc:
                # The loader's own fixed text about a limit; nothing of the document.
                raise BadRequestError(f"capsule.yaml: {exc}") from exc
            except (yaml.YAMLError, ValueError, RecursionError) as exc:
                raise BadRequestError(
                    client_error_text(
                        exc, where="capsule upload", message="capsule.yaml is invalid YAML"
                    )
                )
            if not isinstance(manifest, dict):
                raise BadRequestError("capsule.yaml must be a YAML mapping.")

            run_id = manifest.get("run_id")
            # As text, a list or a mapping made a capsule that no route could name.
            if run_id is not None and not isinstance(run_id, str):
                raise BadRequestError("capsule.yaml has an invalid run_id: it must be a string")
            if not run_id:
                raise BadRequestError("capsule.yaml is missing run_id.")
            # A store that is also a working directory would hand a capsule stored
            # as `.novafabric` to `nova` as that project's configuration.
            if is_reserved_store_name(run_id):
                raise BadRequestError("capsule.yaml has an invalid run_id: the name is reserved")
            # The run_id becomes a path component of the capsule store —
            # never let it traverse (the same rule as the read routes).
            try:
                taken = store.exists(run_id)
            except (UnsafePathSegmentError, PathEscapeError) as exc:
                refusal = path_refusal(exc, field="run_id")
                raise BadRequestError(f"capsule.yaml has an invalid run_id: {refusal}") from exc

            note(run_id=run_id)
            _check_parent_exists(manifest, store)

            if taken:
                raise ConflictError(f"Capsule '{run_id}' already exists.")

            # Step 5 — streamed, guarded extraction into a temp dir.
            tmp_root = spool_dir / f"{run_id}.{secrets.token_hex(8)}"
            tmp_root.mkdir(parents=True)
            ingest.extract_archive(zf, tmp_root, limits)
            # A capsule that cannot be read is not an ingested capsule.
            ingest.assert_capsule_at_root(tmp_root)

        # Step 6 — atomic publish (the store re-checks the duplicate right
        # before publishing; TOCTOU narrowing).
        try:
            dest = store.publish(tmp_root, run_id)
        except CapsuleAlreadyStoredError as exc:
            raise ConflictError(f"Capsule '{run_id}' already exists.") from exc
        except CapsuleNotSealedError as exc:
            raise ValidationError(
                f"This server stores sealed capsules only: {exc}.", code="capsule_not_sealed"
            ) from exc
        except CapsuleRejectedError as exc:
            raise BadRequestError(f"The capsule cannot be stored: {exc}.") from exc
        tmp_root = None
    except (
        zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, UnicodeDecodeError
    ) as exc:
        # Raised while opening the archive or a member: a newer ZIP version, an
        # unknown compression method, a name or data that cannot be decoded.
        raise BadRequestError(
            "Uploaded file is not a readable ZIP archive."
        ) from without_document(exc)
    finally:
        # Step 7 — cleanup invariant: spool + temp dir go away on every exit
        # path; a crashed request never leaves a partial capsule_dir/<run_id>.
        spool_path.unlink(missing_ok=True)
        if tmp_root is not None:
            shutil.rmtree(tmp_root, ignore_errors=True)

    return run_id, manifest, dest


def _index_and_meter(
    request: Request,
    run_id: str,
    manifest: dict[str, Any],
    dest: Path | None,
    db_path: Path | None,
    store: CapsuleStore,
    _auth: AuthContext | None,
) -> dict[str, Any]:
    """Step 8 — indexing, metering, webhooks, response. Also blocking.

    Every branch here is best-effort by prior design (the capsule store is the
    source of truth), and every one of them does synchronous IO -- a psycopg
    round-trip and a SQLite write. Kept off the event loop for the same reason
    as the unpack.
    """
    import uuid as _uuid

    if dest is not None:  # read again below, by name
        hold_run_directory(dest)
    _raw_tenant_id = getattr(_auth, "tenant_id", None)
    if _raw_tenant_id is not None:
        try:
            _ms = get_metadata_store_dep()
            _run_uuid = _uuid.UUID(run_id) if _is_valid_uuid(run_id) else _uuid.uuid4()
            _tenant_id = _uuid.UUID(str(_raw_tenant_id))
            with _ms.begin_tenant_context(_tenant_id):
                _ms.register_run(
                    run_id=_run_uuid,
                    tenant_id=_tenant_id,
                    event_type="capsule.upload",
                )
        except Exception as exc:  # noqa: BLE001 — published capsule must survive
            # MetadataStore is derived. Report a bounded, non-sensitive signal
            # instead of silently losing the index; never log the exception
            # message, which may contain database credentials or raw SQL.
            logger.warning(
                "capsule_metadata_index_failed run_id=%s error_type=%s",
                run_id,
                type(exc).__name__,
            )

    # ADR-0206 P1: upsert the runs-cache row (keyset-pagination index) at
    # upload time. Best-effort — the index is derived and rebuildable; the
    # lazy list-time backfill repairs any miss.
    try:
        store.index_published(db_path, run_id, manifest)
    except Exception as exc:  # noqa: BLE001 — never blocks the upload
        # The runs-cache is rebuildable via list-time sync_index, but without
        # an operator-visible warning the missing row looks like lost evidence.
        logger.warning(
            "capsule_runs_cache_index_failed run_id=%s error_type=%s",
            run_id,
            type(exc).__name__,
        )

    # ADR-0208 (experimental): usage metering — count + unpacked bytes,
    # attributed at ingest. Fail-safe; inert unless rate_limits.enabled AND
    # usage.metering_enabled. Duplicate-safe: the 409 above plus the ledger's
    # (metric, ref) unique index make a retried upload count exactly once.
    if dest is not None:  # metering is refused at start-up for a store without one
        _record_usage_capsule_created(request, str(run_id), dest, _auth)

    # ADR-0205 (experimental): notify registered webhooks — non-blocking,
    # fail-safe, inert unless server.webhooks.enabled.
    _notify_webhooks_capsule_created(request, str(run_id))

    # The filesystem store keeps a capsule with a broken seal (it is the evidence
    # of the change) and the answer says so; verified here, off the event loop.
    # A store with no local directory has already refused it in publish().
    from novafabric.eval.score_store import broken_seal_message

    summary = _capsule_summary(manifest)
    if dest is not None and broken_seal_message(dest) is not None:
        summary["seal_invalid"] = True
    return summary


# ---------- get ----------


@router.get(
    "/{run_id}",
    response_model=None,
    operation_id="getCapsule",
    summary="Get a run capsule by run_id",
    responses={
        200: {"model": CapsuleDetail, "description": "The run capsule."},
        **error_responses(400, 401, 403, 404, 409, 413, 422, 503),
    },
)
async def get_capsule(
    run_id: str,
    request: Request,
    store: Annotated[CapsuleStore, Depends(get_capsule_store)] = None,  # type: ignore[assignment]
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    with _refusing(run_id):
        lease = await run_in_threadpool(store.materialize, run_id)
    with lease as cdir:
        return await _capsule_detail(cdir, request)


def _manifest_detail(cdir: Path) -> dict[str, Any]:
    """What a capsule's detail takes from its manifest."""
    manifest = _load_manifest(cdir)
    detail = _capsule_summary(_named(manifest, cdir.name))
    for name in ("schema_version", "novafabric_version", "capture_mode"):
        detail[name] = encodable(manifest.get(name))
    for name in ("model_call_count", "tool_call_count", "mutating_tool_count"):
        detail[name] = encodable(manifest.get(name, 0))
    return detail


async def _capsule_detail(cdir: Path, request: Request) -> dict[str, Any]:
    from novafabric.eval.score_store import seal_findings

    async with off_loop.manifest_turn(request, cdir):
        detail = await off_loop.in_thread(_manifest_detail, cdir)
        findings = await off_loop.in_thread(seal_findings, cdir)
    if findings:
        detail["findings"] = findings
        detail["seal_invalid"] = True
    return detail


# ---------- delete + bulk delete (ADR-0206, experimental) ----------


def _audit_append(**kwargs: Any) -> None:
    """Durable audit record (deletion is evidence — ADR-0134)."""
    from novafabric.serve import audit

    audit.append(**kwargs)


def _index_store(auth: AuthContext) -> tuple[Any, uuid.UUID | None]:
    """MetadataStore + tenant for the governed index delete, or ``(None, None)``.

    Mirrors the upload-side indexing: only a tenant-bearing caller has rows in
    the MetadataStore, so only then is there anything to delete there.
    """
    raw = getattr(auth, "tenant_id", None)
    if raw is None:
        return None, None
    try:
        return get_metadata_store_dep(), uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None, None


def _external_stores(
    auth: AuthContext, tenant_id: uuid.UUID | None, locations: HoldLocations | None = None
) -> ExternalStores:
    """The other stores of a delete. A tenant's own metadata rows go with the index delete."""
    has_tenant = tenant_id is not None or getattr(auth, "tenant_id", None) is not None
    return ExternalStores(
        actor=auth.subject, caller_deletes_metadata=has_tenant, locations=locations
    )


@router.delete(
    "/{run_id}",
    response_model=None,
    dependencies=[
        Depends(require_local_capsules),
        Depends(require_step_up("capsule.delete")),
    ],
    responses=answers(200, CapsuleDeleted, 400, 404, 409, 500, 507),
)
async def delete_capsule(
    request: Request,
    run_id: str,
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))] = None,  # type: ignore[assignment]
) -> dict[str, Any] | JSONResponse:
    """Delete one capsule — admin-only, hold-refusing, audited (ADR-0206 D2).

    Legal holds always win: any unreleased hold in any registry refuses with
    409 ``legal_hold_active`` (holds are registry-global today — documented
    limit), and there is no force override. A capsule inside any registry's
    retention window refuses with 409 ``retention_window_active`` (``nova
    capsule delete --force`` skips that check). An unexpired WORM lock refuses
    with 409 ``worm_hold``; a NovaSeal-sealed capsule with 409
    ``sealed_capsule`` (unless ``NOVAFABRIC_ALLOW_SEALED_DELETE=1``). Capsule
    and index rows are removed in a recoverable order (see
    ``capsule_delete.execute_delete``); a failure midway restores the capsule
    (500, or 507 when the volume is full: even a delete needs a little space for its
    marker and its audit entry). A delete whose process was killed is finished by
    calling this again, after the same checks and under the same lock as ``nova
    capsule delete``.
    Deleting an already-deleted id is a 404 (delete is evidenced, not
    idempotent-silent).
    """
    # Off the event loop: purging the knowledge graph takes seconds.
    return await capsule_delete.in_delete_thread(
        partial(_delete_one, request, run_id, capsule_dir, db_path, auth)
    )


@contextmanager
def _nothing_deleted_yet(run_id: str) -> Iterator[None]:
    """Name a full or read-only store while a delete has changed nothing (507 / 503)."""
    try:
        yield
    except (OSError, sqlite3.Error) as exc:
        refused = StorageWriteError.of(exc, deleting=True)
        if refused is None:
            raise
        logger.warning("delete of %r refused, no room or no write access: %s", run_id, exc)
        raise refused from exc


def _refused(
    exc: capsule_delete.DeleteBlockedError, run_id: str, auth: AuthContext
) -> ConflictError:
    """Audit the refusal *exc* of :func:`delete_capsule`; return the 409 to raise."""
    _audit_append(
        action="capsule_delete_refused",
        args={"run_id": run_id, "code": exc.code, **exc.details},
        cli_equivalent=nova_command(
            "nova capsule delete", run_id, options=[("--registry", "default")]
        ),
        actor_token_fp=auth.subject,
        result="refused",
        error=str(exc),
    )
    capsule_delete.audit_index_event(
        True,
        auth.subject,
        run_id,
        {"requested": [run_id], "refusals": [
            {"run_id": run_id, "code": exc.code, "details": exc.details}
        ]},
    )
    message, details = delete_refusal(exc, run_id=run_id)
    return ConflictError(message, code=exc.code, details=details)


def _delete_one(
    request: Request,
    run_id: str,
    capsule_dir: Path,
    db_path: Path | None,
    auth: AuthContext,
) -> dict[str, Any] | JSONResponse:
    """The work of :func:`delete_capsule`."""
    if not capsule_delete.is_valid_run_id(run_id):
        raise BadRequestError("invalid run_id")
    with _refusing(run_id):
        safe_child(capsule_dir, run_id, field="run_id")  # as the reads: no linked entry
    from novafabric.serve import audit

    with _nothing_deleted_yet(run_id):
        try:
            audit.check_openable()
        except (OSError, ValueError) as exc:
            if StorageWriteError.of(exc) is not None:
                raise  # a full or read-only volume has its own answer
            logger.error("delete of %r refused, no audit log (%s)", run_id, type(exc).__name__)
            return error_response(503, UNAVAILABLE_CODE, UNWRITABLE)
    if not capsule_is_there(capsule_dir / run_id, run_id):
        stranded = capsule_delete.inconsistent_tombstones(capsule_dir, run_id)
        if stranded:
            logger.error("capsule %r: the only copy is stranded at %s", run_id, stranded[0])
            raise ConflictError(
                f"Capsule '{run_id}' is absent from the store but a failed delete left "
                f"its only copy as {stranded[0].name} in the store's tombstone directory; "
                "restore it by hand.",
                code="delete_inconsistent_pending",
                details={"tombstone": stranded[0].name},
            )
    # A delete that was killed left the capsule aside: it is put back so that the
    # checks below apply to it, and moved aside again if one refuses.
    with (
        _nothing_deleted_yet(run_id),
        capsule_delete.interrupted_delete_restored(capsule_dir, run_id),
    ):
        if not capsule_is_there(capsule_dir / run_id, run_id):
            raise NotFoundError(f"Capsule '{run_id}' not found.")
        try:
            with held_for_delete(capsule_dir / run_id) as identity:
                capsule_delete.check_deletable(
                    capsule_dir, run_id, locations=get_hold_locations(request)
                )
                graph = graph_entry(capsule_dir / run_id)  # before the delete moves it
        except CapsuleRootChangedError as exc:
            logger.warning("delete of %r refused: %s", run_id, exc)
            _audit_append(
                action="capsule_delete_refused",
                args={"run_id": run_id, "code": RUN_CHANGED_CODE},
                cli_equivalent=nova_command(
                    "nova capsule delete", run_id, options=[("--registry", "default")]
                ),
                actor_token_fp=auth.subject,
                result="refused",
                error=str(exc),
            )
            raise run_changed_error() from exc
        except capsule_delete.DeleteBlockedError as exc:
            raise _refused(exc, run_id, auth) from exc

    store, tenant_id = _index_store(auth)
    kept: list[str] = []  # local stores that keep rows of the run
    external = _external_stores(auth, tenant_id, get_hold_locations(request))
    with _nothing_deleted_yet(run_id):
        conn = capsule_index.open_index(db_path)
    try:
        outcome = capsule_delete.execute_delete(
            capsule_dir, run_id, conn,
            store=store, tenant_id=tenant_id, actor=auth.subject,
            drop_rows=partial(
                drop_derived_rows, run_id, capsule_dir / run_id, db_path, graph=graph,
                left=kept, external=external,
            ),
            audit_path=dashboard_audit_path(),
            identity=identity,
            locations=get_hold_locations(request),
        )
    except capsule_delete.DeleteBlockedError as exc:  # a hold placed since the checks
        raise _refused(exc, run_id, auth) from exc
    except capsule_delete.DeleteFailedError as exc:
        try:
            _audit_append(
                action="capsule_delete_failed",
                args={"run_id": run_id, "code": exc.code, **exc.details},
                cli_equivalent=nova_command(
                    "nova capsule delete", run_id, options=[("--registry", "default")]
                ),
                actor_token_fp=auth.subject,
                result="error",
                error=str(exc),
            )
        except OSError as lost:  # often what made the delete fail: a full volume
            logger.error("delete of %r failed and is not in the audit log: %s", run_id, lost)
        if exc.code == RUN_CHANGED_CODE:
            raise run_changed_error() from exc
        refused = StorageWriteError.of_delete(exc)
        if refused is not None:
            logger.warning("delete of %r refused, no room or no write access: %s", run_id, exc)
            raise refused from exc
        # The message carries server paths and the wrapped OS / index error: the
        # stable code is answered, the prose goes to the log.
        return error_response(
            500, exc.code, withheld_text(str(exc), where=f"deleting capsule {run_id!r}")
        )
    finally:
        conn.close()
    # ADR-0208 D3 (experimental): negative usage-ledger rows so workspace
    # budgets reflect the reclaimed storage. Fail-safe, never fails the delete.
    _record_usage_capsule_deleted(request, run_id, auth.subject)
    external.purge([run_id])  # only now: nothing restores the capsule any more
    left = not_erased(
        metadata_rows_removed=outcome.metadata_rows_removed,
        kept=[*kept, *external.found(run_id)],
        cleared=external.cleared(run_id),
    )
    partly: dict[str, Any] = {"not_erased": left} if left else {}
    if outcome.residue:  # name only: the path is the server's
        partly["residue"] = Path(outcome.residue).name
    try:
        _audit_append(
            action="capsule_delete",
            args={"run_id": run_id, "via": "api", **partly},
            cli_equivalent=nova_command(
                "nova capsule delete", run_id, options=[("--registry", "default")]
            ),
            actor_token_fp=auth.subject,
        )
    except OSError as lost:  # as in a bulk delete: the capsule is gone, so say that
        reason = client_error_text(lost, where=f"deleting capsule {run_id!r}: the audit log")
        return error_response(
            500, "audit_append_failed",
            f"the capsule was deleted, but its audit entry was not written: {reason}",
            {"run_id": run_id, **partly},
        )
    finally:  # in the background: a scrub takes as long as the search index is big
        _deferred_scrub(request).request(db_path)
    return {"ok": True, "run_id": run_id, "audit": {"action": "capsule_delete"}, **partly}


class BulkDeleteRequest(BaseModel):
    """Body of ``POST /v0/capsules/bulk-delete`` (spec bulk-ops-pagination-v0)."""

    run_ids: Annotated[list[str], FailFast()] = Field(default_factory=list)
    dry_run: bool = False


@router.post(
    "/bulk-delete",
    response_model=None,
    dependencies=[
        Depends(require_local_capsules),
        Depends(require_step_up("capsule.bulk_delete")),
    ],
    responses=answers(200, BulkDeleteResponse, 400, 422),
)
async def bulk_delete_capsules(
    request: Request,
    body: BulkDeleteRequest,
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    config: Annotated[ServerConfig, Depends(get_config)] = None,  # type: ignore[assignment]
    auth: Annotated[AuthContext, Depends(require_role(Role.admin))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Bounded bulk delete with per-item outcomes (ADR-0206 D3, experimental).

    Batch size is capped by ``server.bulk.max_items`` (default 100, ceiling
    1000) — an oversized batch is a 422 before any work. Each id runs the
    full single-delete pipeline; outcomes are reported per item
    (``deleted | held | not_found | invalid_id | duplicate | error``), with
    no transactional rollback — partial progress is visible, not undone.
    ``dry_run`` returns the identical report while deleting nothing.
    """
    # Off the event loop: a batch can take long.
    return await capsule_delete.in_delete_thread(
        partial(_bulk_delete, request, body, capsule_dir, db_path, config, auth)
    )


def _residue(outcome: capsule_delete.DeleteOutcome) -> dict[str, str]:
    """The name of what a delete left on disk, if anything: the path is the server's."""
    return {"residue": Path(outcome.residue).name} if outcome.residue else {}


def _deletable_now(
    capsule_dir: Path, run_ids: list[str], locations: HoldLocations
) -> dict[str, GraphEntry]:
    """The batch's capsules that pass the delete checks, with their graph entries.

    Changes nothing and reports nothing: the delete loop checks each one again.
    """
    ready: dict[str, GraphEntry] = {}
    for run_id in dict.fromkeys(run_ids):
        if not capsule_delete.is_valid_run_id(run_id):
            continue
        try:
            if not capsule_is_there(capsule_dir / run_id, run_id):
                continue
            if capsule_delete.inconsistent_tombstones(capsule_dir, run_id):
                continue  # its delete is refused
            with held_for_delete(capsule_dir / run_id):
                capsule_delete.check_deletable(capsule_dir, run_id, locations=locations)
                entry = graph_entry(capsule_dir / run_id)
            ready[run_id] = entry
        except (
            OSError, CapsuleStoreError, CapsuleRootChangedError,
            capsule_delete.DeleteBlockedError,
        ):
            continue
    return ready


def _bulk_delete(
    request: Request,
    body: BulkDeleteRequest,
    capsule_dir: Path,
    db_path: Path | None,
    config: ServerConfig,
    auth: AuthContext,
) -> dict[str, Any]:
    """The work of :func:`bulk_delete_capsules`."""
    max_items = config.bulk.max_items
    if not body.run_ids:
        raise BadRequestError("run_ids must be a non-empty list")
    if len(body.run_ids) > max_items:
        raise ValidationError(
            f"batch of {len(body.run_ids)} exceeds server.bulk.max_items "
            f"({max_items})",
            code="bulk_batch_too_large",
            details={"limit": max_items, "received": len(body.run_ids)},
        )

    bulk_id = str(uuid.uuid4())
    results: list[dict[str, Any]] = []
    counts = {"deleted": 0, "held": 0, "not_found": 0, "errors": 0,
              "invalid_id": 0, "duplicate": 0}
    seen: set[str] = set()
    left: dict[str, None] = {}  # ordered union over the items actually deleted

    store, tenant_id = _index_store(auth)
    refusals: list[dict[str, Any]] = []
    # The app's: storage lost before or during the batch refuses what is left.
    locations = get_hold_locations(request)
    external = _external_stores(auth, tenant_id, locations)  # one for the batch
    group = external.group_size()
    # Deleted, with what each delete left: waiting for the group's external purge.
    waiting: list[tuple[str, capsule_delete.DeleteOutcome, list[str]]] = []
    # One knowledge-graph purge for the whole batch, not one worker per capsule.
    # It comes first, so a graph that cannot be written keeps the capsules; a
    # capsule that is then refused or fails can be out of the graph while still
    # stored, and ingest adds it again.
    ready = {} if body.dry_run else _deletable_now(capsule_dir, body.run_ids, locations)
    batch = list(ready.values())
    gone: dict[str, GraphEntry] = {}
    known: RunIdDirs | None = None
    graph_error: Exception | None = None
    try:
        # The batch is still in the store: keep a running auto-ingest off it.
        set_ingest_tracked(batch, True)
        if batch:
            known = RunIdDirs(batch)  # every manifest, once for the batch
        forget_in_knowledge_graph(batch, known)
    except Exception as exc:  # noqa: BLE001 — each of these items reports it and is kept
        graph_error = exc

    def _drop_rows(
        run_id: str, graph: GraphEntry, in_graph: bool, rows_left: list[str]
    ) -> None:
        if not in_graph and graph_error is not None:
            raise graph_error
        drop_derived_rows(
            run_id, capsule_dir / run_id, db_path, graph=graph, in_graph=in_graph,
            known=known, left=rows_left, external=external,
        )

    audit_errors: list[str] = []  # one per audit entry that could not be written

    def _audit(**entry: Any) -> str | None:
        """Append one audit entry. A failure is returned and reported, not raised."""
        try:
            _audit_append(**entry)
        except Exception as exc:  # noqa: BLE001 — the deletes are done; report them
            audit_errors.append(client_error_text(exc, where="bulk delete: writing the audit log"))
            return audit_errors[-1]
        return None

    def _finish_waiting() -> None:
        """Purge the waiting runs from the external stores; audit each with the result."""
        done, waiting[:] = list(waiting), []
        try:
            external.purge([run_id for run_id, _, _ in done])
        finally:  # the deletes stand, whatever ends the wait
            for run_id, outcome, rows_left in done:
                kept = not_erased(
                    metadata_rows_removed=outcome.metadata_rows_removed,
                    kept=[*rows_left, *external.found(run_id)],
                    cleared=external.cleared(run_id),
                )
                left.update(dict.fromkeys(kept))
                failure = _audit(
                    action="capsule_delete",
                    args={
                        "run_id": run_id, "via": "bulk", "bulk_id": bulk_id,
                        **({"not_erased": kept} if kept else {}),
                        **_residue(outcome),
                    },
                    cli_equivalent=nova_command(
                        "nova capsule delete", run_id, options=[("--registry", "default")]
                    ),
                    actor_token_fp=auth.subject,
                )
                if failure is not None:
                    _deleted_but(
                        run_id, "audit_append_failed",
                        f"the capsule was deleted, but its audit entry was not written: {failure}",
                    )

    def _deleted_but(run_id: str, code: str, message: str) -> None:
        """Turn the ``deleted`` result of *run_id* into an error that says so."""
        for item in results:
            if item["outcome"] == "deleted" and item["run_id"] == run_id:
                item.update(outcome="error", code=code, message=message)
                counts["deleted"] -= 1
                counts["errors"] += 1

    conn = capsule_index.open_index(db_path)
    try:
        for run_id in body.run_ids:
            if run_id in seen:
                results.append({"run_id": run_id, "outcome": "duplicate"})
                counts["duplicate"] += 1
                continue
            seen.add(run_id)
            if not capsule_delete.is_valid_run_id(run_id):
                results.append({"run_id": run_id, "outcome": "invalid_id"})
                counts["invalid_id"] += 1
                continue
            try:
                safe_child(capsule_dir, run_id, field="run_id")  # no linked entry
                if not capsule_is_there(capsule_dir / run_id, run_id):
                    stranded = capsule_delete.inconsistent_tombstones(capsule_dir, run_id)
                    if stranded:
                        logger.error(
                            "capsule %r: the only copy is stranded at %s", run_id, stranded[0]
                        )
                        results.append({
                            "run_id": run_id, "outcome": "error",
                            "code": "delete_inconsistent_pending",
                            "message": f"only copy stranded as {stranded[0].name}",
                        })
                        counts["errors"] += 1
                        continue
                # As DELETE /{run_id}: a killed delete's capsule is put back for
                # the checks; a refusal (or a dry run) moves it aside again.
                with capsule_delete.interrupted_delete_restored(
                    capsule_dir, run_id, keep=not body.dry_run
                ):
                    found = capsule_is_there(capsule_dir / run_id, run_id)
                    if found:
                        with held_for_delete(capsule_dir / run_id) as identity:
                            capsule_delete.check_deletable(
                                capsule_dir, run_id, locations=locations
                            )
                            if not body.dry_run:
                                # Not in the batch purge (put back above): on its own.
                                graph = ready.get(run_id) or graph_entry(capsule_dir / run_id)
            except (UnsafePathSegmentError, PathEscapeError) as exc:
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "bad_request",
                    "message": path_refusal(exc, field="run_id"),
                })
                counts["errors"] += 1
                continue
            except CapsuleRootChangedError as exc:
                logger.warning("delete of %r refused: %s", run_id, exc)
                results.append({
                    "run_id": run_id, "outcome": "error", "code": RUN_CHANGED_CODE,
                    "message": RUN_CHANGED,
                })
                counts["errors"] += 1
                continue
            except CapsuleUnreadableError as exc:
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "capsule_file_unusable",
                    "message": capsule_unreadable_text(exc),
                })
                counts["errors"] += 1
                continue
            except CapsuleStoreUnavailableError:  # logged where it is raised
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "capsule_store_unavailable",
                    "message": STORE_UNAVAILABLE,
                })
                counts["errors"] += 1
                continue
            except OSError as exc:
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "delete_failed",
                    "message": client_error_text(exc, where=f"deleting capsule {run_id!r}"),
                })
                counts["errors"] += 1
                continue
            except capsule_delete.DeleteBlockedError as exc:
                # Held items are recorded in the summary counts, not one
                # refused audit entry each (spec: keep the log bounded).
                results.append(
                    {"run_id": run_id, "outcome": "held", "code": exc.code}
                )
                counts["held"] += 1
                refusals.append(
                    {"run_id": run_id, "code": exc.code, "details": exc.details}
                )
                continue
            except Exception as exc:  # noqa: BLE001 — per-item report; nothing was deleted
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "delete_failed",
                    "message": client_error_text(exc, where=f"deleting capsule {run_id!r}"),
                })
                counts["errors"] += 1
                continue
            if not found:
                results.append({"run_id": run_id, "outcome": "not_found"})
                counts["not_found"] += 1
                continue
            if body.dry_run:
                results.append({"run_id": run_id, "outcome": "deleted"})
                counts["deleted"] += 1
                continue
            if audit_errors:
                # Deletion is evidence: nothing more goes once an entry was lost.
                results.append({
                    "run_id": run_id, "outcome": "error", "code": "audit_unavailable",
                    "message": "not deleted: an earlier audit entry of this batch "
                    "could not be written",
                })
                counts["errors"] += 1
                continue
            try:
                rows_left: list[str] = []
                outcome = capsule_delete.execute_delete(
                    capsule_dir, run_id, conn,
                    store=store, tenant_id=tenant_id, actor=auth.subject,
                    drop_rows=partial(
                        _drop_rows, run_id, graph, run_id not in ready, rows_left
                    ),
                    known=known,
                    audit_path=dashboard_audit_path(),
                    identity=identity,
                    locations=locations,
                )
            except capsule_delete.DeleteBlockedError as exc:  # held since the checks
                results.append({"run_id": run_id, "outcome": "held", "code": exc.code})
                counts["held"] += 1
                refusals.append({"run_id": run_id, "code": exc.code, "details": exc.details})
                continue
            except Exception as exc:  # noqa: BLE001 — per-item report; item itself is rolled back
                code = getattr(exc, "code", "delete_failed")
                message = client_error_text(exc, where=f"deleting capsule {run_id!r}")
                refused = StorageWriteError.of_delete(exc)
                if refused is not None:
                    code, message = refused.code, str(refused)
                if code == RUN_CHANGED_CODE:
                    message = RUN_CHANGED
                results.append({
                    "run_id": run_id, "outcome": "error", "code": code, "message": message,
                })
                counts["errors"] += 1
                continue
            gone[run_id] = graph
            waiting.append((run_id, outcome, rows_left))
            results.append({"run_id": run_id, "outcome": "deleted", **_residue(outcome)})
            counts["deleted"] += 1
            # ADR-0208 D3: per-item negative usage rows (fail-safe).
            _record_usage_capsule_deleted(request, run_id, auth.subject)
            if len(waiting) >= group:
                _finish_waiting()
    finally:
        conn.close()
        try:
            _finish_waiting()
        except Exception:  # noqa: BLE001 — the deletes are done; report them
            logger.warning("bulk delete: audit entries not written", exc_info=True)
        try:
            # An ingest that listed its capsules before the first purge (auto-ingest,
            # `nova kg ingest --all`) may have put these back while they were stored.
            forget_in_knowledge_graph(list(gone.values()))
        except Exception as exc:  # noqa: BLE001 — the capsules are gone: say what is left
            reason = client_error_text(exc, where="bulk delete: purging the graph again")
            for run_id in gone:
                _deleted_but(
                    run_id, "graph_purge_failed",
                    "the capsule was deleted, but the knowledge graph may "
                    f"still hold the run: {reason}",
                )
            left["knowledge-graph"] = None
        try:
            set_ingest_tracked(batch, False)
        except Exception:  # noqa: BLE001 — the deletes are done; report them
            logger.warning("bulk delete: ingest tracker rows not removed", exc_info=True)
        if gone:  # once for the batch, to leave less of the deleted text behind
            _deferred_scrub(request).request(db_path)

    if refusals:
        # One chained refusal entry per request (spec: keep the log bounded).
        capsule_delete.audit_index_event(
            True,
            auth.subject,
            f"batch:{len(body.run_ids)}",
            {"requested": list(body.run_ids), "refusals": refusals,
             "bulk_id": bulk_id, "dry_run": body.dry_run},
        )

    summary = {
        "requested": len(body.run_ids),
        "deleted": counts["deleted"],
        "held": counts["held"],
        "not_found": counts["not_found"],
        "errors": counts["errors"],
        # Additive beyond the spec's six keys so requested == sum(counts).
        "invalid_id": counts["invalid_id"],
        "duplicate": counts["duplicate"],
        "dry_run": body.dry_run,
    }
    _audit(
        action="capsule_bulk_delete",
        args={"bulk_id": bulk_id, **summary, **({"not_erased": list(left)} if left else {})},
        cli_equivalent=nova_command(
            "nova capsule delete", gap("each capsule_id"), options=[("--registry", "default")]
        ),
        actor_token_fp=auth.subject,
    )
    return {
        "results": results,
        "summary": summary,
        **({"not_erased": list(left)} if left else {}),
        # The entries of the batch, its summary entry included.
        **({"audit_errors": len(audit_errors)} if audit_errors else {}),
    }


# ---------- external score submission (ADR-0119, experimental) ----------


@router.post(
    "/{run_id}/scores",
    status_code=201,
    response_model=None,
    dependencies=[Depends(require_local_capsules)],
    operation_id="submitCapsuleScore",
    summary="Append an externally-computed score to a capsule",
    openapi_extra=request_body(
        _ScoreSubmissionRequest,
        description="The externally-computed evaluation record to append (ADR-0119).",
    ),
    responses={
        200: {
            "model": ScoreSubmissionResult,
            "description": (
                "Idempotent replay — `score_id` was already present with an "
                "identical body, so no second line was appended. The body is "
                "the same as the 201; only the status differs."
            ),
        },
        201: {
            "model": ScoreSubmissionResult,
            "description": "Score appended.",
        },
        **error_responses(400, 401, 403, 404, 409, 413, 422),
    },
)
@audited("score_submit")
async def submit_score(
    run_id: str,
    body: dict[str, Any],
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    auth: Annotated[AuthContext, Depends(require_role(Role.writer))] = None,  # type: ignore[assignment]
    # ADR-0179 second slice: scores append bytes into the capsule store.
    _quota: Annotated[None, Depends(enforce_storage_quota)] = None,
) -> Any:
    """Append one externally-computed score to the capsule.

    It goes to ``scores.jsonl``, or to the score store when the capsule is sealed.

    ADR-0119 D2: the same validation core as the local SDK/CLI, exposed over the
    v0.7 REST API. Append-only and fail-closed (a rejection writes nothing);
    idempotent by ``score_id`` (identical replay → 200, no second line). The
    ``scores:write`` capability maps to the ``writer`` role in the shipped RBAC
    model; the authenticated principal is recorded in the ``submission`` block so
    *who submitted* stays distinguishable from *what evaluator produced the value*.
    """
    from datetime import datetime, timezone

    from pydantic import ValidationError as _PydanticValidationError

    from novafabric.eval.score_config import ScoreConfigViolation
    from novafabric.eval.score_store import stored_score_files
    from novafabric.eval.score_submission import (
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
    from novafabric.serve import audit
    from novafabric.server.errors import ValidationError

    def _audit(result_str: str, error: str | None = None) -> None:
        # Durable audit record (THREAT_MODEL R-4): the response body alone is
        # not evidence — mirror the serve-app route and the roles endpoints.
        audit.append(
            action="score_submit",
            args={"run_id": run_id},
            cli_equivalent=nova_command(
                "nova score submit",
                options=[
                    ("--capsule", gap("capsule_dir")), ("--run-id", run_id),
                    ("--name", gap("name")), ("--value", gap("value")),
                    ("--evaluator", gap("evaluator")), ("--subject", gap("subject")),
                    ("--eval-card", gap("eval_card")),
                ],
            ),
            actor_token_fp=auth.subject,
            result=result_str,
            error=error,
        )

    with _refusing(run_id):
        # Off the loop: a run asked for by its manifest run_id is found by parsing manifests.
        cdir = await run_in_threadpool(FilesystemCapsuleStore(capsule_dir).locate, run_id)
    try:
        request = ScoreSubmissionRequest.model_validate(body)
    except _PydanticValidationError as exc:
        # Here and below: a text that quotes the submitted values stays out of the audit log.
        _audit("error", f"malformed: {type(exc).__name__}")
        raise BadRequestError(f"malformed score submission: {exc}")

    try:
        # Each is read whole: the evidence files for the digests they record, and the
        # scores of a sealed capsule, which are kept outside it.
        await run_in_threadpool(lambda: hold_files(cdir, evidence_files(cdir)))
        await run_in_threadpool(lambda: hold_files(*stored_score_files(cdir)))
    except PayloadTooLargeError as exc:
        _audit("error", str(exc))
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
        _audit("error", type(exc).__name__)
        raise BadRequestError(str(exc))
    except (CapsuleNotFoundError, SubjectNotFoundError) as exc:
        _audit("error", str(exc))
        raise NotFoundError(score_refusal(exc, run_id=run_id))
    except IdempotencyConflictError as exc:
        _audit("error", str(exc))
        raise ConflictError(str(exc), code="idempotency_conflict")
    except SupersedesNotFoundError as exc:
        _audit("error", str(exc))
        raise ValidationError(score_refusal(exc, run_id=run_id), code="supersedes_not_found")
    except ScoreConfigViolation as exc:
        _audit("error", type(exc).__name__)
        raise ValidationError(str(exc), code="score_config_violation")
    except ScoresStreamBusyError as exc:  # temporary: retry
        _audit("error", str(exc))
        busy = error_response(503, "stream_busy", score_refusal(exc, run_id=run_id))
        busy.headers["Retry-After"] = str(RETRY_AFTER_S)
        return busy
    except CapsuleSealBrokenError as exc:  # names the directory and reason only
        _audit("error", str(exc))
        raise ConflictError(str(exc), code="seal_invalid")
    except CapsuleUnusableError as exc:
        # Same code as a present-but-unusable capsule.yaml (_load_manifest).
        _audit("error", str(exc))
        raise ConflictError(score_refusal(exc, run_id=run_id), code="capsule_file_unusable")
    _audit("ok")

    import json as _json

    return JSONResponse(
        status_code=200 if result.idempotent_replay else 201,
        content={
            "score": _json.loads(result.score.model_dump_json(exclude_none=True)),
            "idempotent_replay": result.idempotent_replay,
            "config_bound": result.config_bound,
            "submission": {
                "principal": auth.subject,
                "scope": "scores:write",
                "received_at": datetime.now(timezone.utc).isoformat(),
            },
        },
    )


# ---------- helpers ----------


def _check_parent_exists(manifest: dict[str, Any], store: CapsuleStore) -> None:
    """Reject child capsules whose parent doesn't yet exist in the store.

    Unchanged ADR-era semantics (lineage-injection guard): the upload is
    allowed only once the orphan timeout window has elapsed (the child is old
    enough that the parent is presumed lost); otherwise 409
    ``parent_not_found``.
    """
    parent_run_id = manifest.get("parent_run_id")
    if not parent_run_id:
        return
    try:
        parent_exists = store.has_capsule(str(parent_run_id), field="parent_run_id")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        refusal = path_refusal(exc, field="parent_run_id")
        raise BadRequestError(f"capsule.yaml has an invalid parent_run_id: {refusal}") from exc
    if parent_exists:
        return
    within_window = True
    created_at_str = manifest.get("created_at", "")
    if created_at_str:
        try:
            from datetime import datetime

            created_epoch = datetime.fromisoformat(
                str(created_at_str).replace("Z", "+00:00")
            ).timestamp()
            within_window = (time.time() - created_epoch) < _ORPHAN_TIMEOUT_S
        except Exception:
            within_window = True  # unparseable timestamp → treat as fresh
    if within_window:
        raise ConflictError(
            f"Parent capsule '{parent_run_id}' does not exist. "
            "Upload the parent capsule first, or wait for the orphan "
            "timeout window to elapse before uploading this child.",
            code="parent_not_found",
        )


def _load_manifest(cdir: Path) -> dict[str, Any]:
    # Present but unusable (a link, FIFO, directory): 409, never a 200 detail
    # built from an empty manifest.
    try:
        text = read_required_capsule_member(
            cdir / "capsule.yaml", operation="nova server", max_bytes=MAX_MANIFEST_BYTES
        )
    except CapsuleRequiredFileError as exc:
        if isinstance(exc.__cause__, CapsuleFileTooLargeError):
            raise PayloadTooLargeError(
                f"capsule.yaml of {cdir.name} is over the read limit of "
                f"{MAX_MANIFEST_BYTES:,} bytes",
                code="capsule_file_too_large",
            ) from exc
        unusable = f"capsule.yaml of {cdir.name} is present but cannot be used"
        if isinstance(exc.__cause__, CapsuleLinkError | CapsuleSpecialFileError):
            text = f"{unusable} ({exc.reason})"  # names capsule-relative files only
        else:  # an OS error or a decoder's text can name a file of the server
            text = client_error_text(exc, where="reading capsule.yaml", message=unusable)
        raise ConflictError(text, code="capsule_file_unusable") from exc
    if text is None:
        raise NotFoundError(f"capsule.yaml not found in capsule {cdir.name}")
    unusable = f"capsule.yaml of {cdir.name} is present but cannot be used"
    try:
        raw = _bounded_yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise TypeError(f"capsule.yaml holds a {type(raw).__name__}, not a mapping")
    except _bounded_yaml.YamlLimitError:
        raise  # 422 yaml_document_refused, a text of its own
    except (yaml.YAMLError, ValueError, TypeError, RecursionError) as exc:
        answer = client_error_text(exc, where="reading capsule.yaml", message=unusable)
        raise ConflictError(answer, code="capsule_file_unusable") from exc
    return dict(raw)


def _named(manifest: dict[str, Any], directory_name: str) -> dict[str, Any]:
    """*manifest*, with *directory_name* for a null or empty ``run_id``, as the runs index has."""
    if manifest.get("run_id") not in (None, ""):
        return manifest
    return {**manifest, "run_id": directory_name}


def _capsule_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    fields = {
        "run_id": manifest.get("run_id"),
        "status": manifest.get("status", "unknown"),
        "created_at": manifest.get("created_at"),
        "finished_at": manifest.get("finished_at"),
        "duration_ms": manifest.get("duration_ms"),
        "command": manifest.get("command"),
        "exit_code": manifest.get("exit_code"),
    }
    return {name: encodable(value) for name, value in fields.items()}


@contextmanager
def _refusing(run_id: str) -> Iterator[None]:
    """Answer a store's refusal of the requested *run_id*: 400 for the id, 404 for absence."""
    try:
        yield
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        raise BadRequestError(path_refusal(exc, field="run_id")) from exc
    except CapsuleNotStoredError as exc:
        raise NotFoundError(f"Capsule '{run_id}' not found.") from exc
