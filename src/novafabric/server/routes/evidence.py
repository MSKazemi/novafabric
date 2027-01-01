"""Evidence resource — /v0/evidence.

Implements:
  POST /v0/evidence                      export (build evidence bundle from capsule)
  GET  /v0/evidence/{bundle_id}          get bundle metadata
  GET  /v0/evidence/{bundle_id}/download download ZIP
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse

from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import CapsuleLinkError
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    require_path_segment,
    resolve_inside,
    safe_child,
)
from novafabric.serve.refusal_text import path_refusal
from novafabric.serve.safe_errors import client_error_text
from novafabric.server.auth import AuthContext
from novafabric.server.capsule_lease import keeps_capsules_locally, lend_capsule
from novafabric.server.capsule_store import (
    CapsuleNotStoredError,
    CapsuleStore,
    FilesystemCapsuleStore,
    capsule_is_there,
)
from novafabric.server.deps import get_capsule_dir, get_capsule_store, get_db_path
from novafabric.server.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    error_response,
)
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import hold_run
from novafabric.server.route_audit import UNAVAILABLE_CODE, UNWRITABLE, audited, note
from novafabric.server.run_hold import hold_run_directory
from novafabric.server.schemas import (
    ATTACHMENT_HEADERS,
    BundleSummary,
    EvidenceExportRequest,
    error_responses,
    request_body,
)

router = APIRouter(prefix="/evidence", tags=["evidence"])

logger = logging.getLogger(__name__)

# In-process bundle registry — maps bundle_id → metadata
_BUNDLES: dict[str, dict[str, Any]] = {}
_BUNDLES_LOCK = threading.Lock()

#: Bundles built at once; a request over this waits without holding a thread.
_MAX_BUILDS = 2
_BUILD_LIMITER = anyio.CapacityLimiter(_MAX_BUILDS)
#: Copies lent from a store that does not keep capsules locally. A copy holds one of the
#: store's download slots, so it is made only when its build can start.
_LENT_LIMITER = anyio.CapacityLimiter(_MAX_BUILDS)


@dataclass
class _RunLock:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


# One entry per run being exported; each is touched by its own event loop only.
_RUN_LOCKS: dict[tuple[asyncio.AbstractEventLoop, str], _RunLock] = {}


@asynccontextmanager
async def _one_build_of(run_id: str) -> AsyncIterator[None]:
    """Hold the run: two builds of one run would write the same file."""
    key = (asyncio.get_running_loop(), run_id)
    entry = _RUN_LOCKS.setdefault(key, _RunLock())
    entry.users += 1
    try:
        async with entry.lock:
            yield
    finally:
        entry.users -= 1
        if not entry.users:
            del _RUN_LOCKS[key]


async def _build_in_thread(
    body: dict[str, Any], run_id: str, capsule_path: Path, out_path: Path, auth: AuthContext
) -> dict[str, Any] | JSONResponse:
    """:func:`_export_bundle` off the event loop. A cancelled request waits for its
    thread, so the run stays held and a lent capsule stays until the build ends."""
    build = functools.partial(_export_bundle, body, run_id, capsule_path, out_path, auth)
    return await anyio.to_thread.run_sync(build, limiter=_BUILD_LIMITER)


def _evidence_dir() -> Path:
    return _nf_paths.evidence_dir()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _discard_bundle(bundle_id: str) -> None:
    """Forget the registry entry of an export that failed (its id was never returned)."""
    with _BUNDLES_LOCK:
        _BUNDLES.pop(bundle_id, None)


# ---------- export ----------


@router.post(
    "",
    status_code=202,
    response_model=None,
    operation_id="exportEvidence",
    summary="Export a capsule as an Evidence Bundle",
    openapi_extra=request_body(
        EvidenceExportRequest,
        description="The capsule to seal into an Evidence Bundle.",
    ),
    responses={
        202: {
            "model": BundleSummary,
            "description": "Bundle accepted; metadata for polling and download.",
        },
        **error_responses(400, 401, 403, 404, 409, 413, 422),
    },
)
@audited("export_evidence", operation="POST /v0/evidence")
async def export_evidence(
    body: dict[str, Any],
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    store: Annotated[CapsuleStore, Depends(get_capsule_store)] = None,  # type: ignore[assignment]
    auth: Annotated[AuthContext, Depends(require_role(Role.writer))] = None,  # type: ignore[assignment]
) -> dict[str, Any] | JSONResponse:
    if store is None:  # called outside the app: the capsule directory is the store
        store = FilesystemCapsuleStore(capsule_dir)
    if keeps_capsules_locally(store):
        run_id, capsule_path, out_path = _export_paths(body, capsule_dir)
        note(run_id=run_id)
        async with _one_build_of(run_id):
            return await _build_in_thread(body, run_id, capsule_path, out_path, auth)
    # Another store: the capsule is lent as a checked temporary copy (503 when the
    # store does not answer, 500 when what it holds fails a check), never read
    # from the local capsule directory.
    run_id, out_path = _export_names(body)
    note(run_id=run_id)
    async with _one_build_of(run_id), _LENT_LIMITER:
        try:
            lease = await lend_capsule(store, run_id)
        except CapsuleNotStoredError as exc:
            raise NotFoundError(f"Capsule '{run_id}' not found.") from exc
        with lease as lent:
            return await _build_in_thread(body, run_id, lent, out_path, auth)


def _export_bundle(
    body: dict[str, Any], run_id: str, capsule_path: Path, out_path: Path, auth: AuthContext
) -> dict[str, Any] | JSONResponse:
    """Build the bundle of the capsule at *capsule_path* and register it."""
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(out_path.parent)
    hold_run(
        capsule_path,
        ["redaction-proof.json", "energy-receipts.jsonl", ".seal/manifest.dsse"],
    )
    allow_unsafe_skips = _bool_flag(body, "allow_unsafe_skips")
    require_seal = _bool_flag(body, "require_seal")
    bundle_id = str(uuid.uuid4())
    # Every request builds: an earlier bundle of this run says nothing about the
    # flags of this one or about the capsule as it is now.
    bundle_meta: dict[str, Any] = {
        "bundle_id": bundle_id,
        "run_id": run_id,
        "created_at": _now(),
        "size_bytes": 0,
        "bundle_path": None,
        "status": "pending",
        "error": None,
    }
    with _BUNDLES_LOCK:
        _BUNDLES[bundle_id] = bundle_meta

    try:
        from novafabric.compliance.export._seal_guard import (
            CapsuleSealInvalidError,
            CapsuleSealRequiredError,
        )
        from novafabric.evidence.bundle import (
            CapsuleValidationError,
            EvidenceBundleBuilder,
            PolicyAuditUnavailableError,
            UnsafeSkipsError,
        )
        from novafabric.evidence.signing import LocalSigner, ensure_signing_key
        from novafabric.evidence.workspace import export_workspace
        from novafabric.policy import PolicyDeniedError
        from novafabric.policy._denial import public_denial

        key_pem = ensure_signing_key(_nf_paths.local_key_path())
        out_path.parent.mkdir(parents=True, exist_ok=True)
        signer = LocalSigner(key_pem)
        with export_workspace(out_path.parent) as work:
            builder = EvidenceBundleBuilder(
                capsule_dir=capsule_path,
                signer=signer,
                output_path=out_path,
                allow_unsafe_skips=allow_unsafe_skips,
                require_seal=require_seal,
                workspace=work,
                # The export policy and its audit entry name the caller, not the default "cli".
                actor=auth.subject,
            )
            out = builder.build()
        size = out.stat().st_size if out.exists() else 0

        with _BUNDLES_LOCK:
            _BUNDLES[bundle_id]["bundle_path"] = str(out)
            _BUNDLES[bundle_id]["size_bytes"] = size
            _BUNDLES[bundle_id]["seal_notes"] = builder.seal_notes
            _BUNDLES[bundle_id]["status"] = "completed"
            # One file per run: an earlier id would now serve this bundle's bytes.
            for earlier, meta in list(_BUNDLES.items()):
                if earlier != bundle_id and meta["run_id"] == run_id and meta["bundle_path"]:
                    del _BUNDLES[earlier]

    # A failed export answers with an error and never hands out its bundle_id,
    # so its registry entry could never be read again: drop it rather than keep
    # one unreachable entry per refused request for the life of the process.
    except PolicyDeniedError as exc:
        _discard_bundle(bundle_id)
        # The reason is free text (paths, `opa` output): logged, never returned.
        raise ForbiddenError(
            client_error_text(
                exc,
                where="evidence export",
                run_id=run_id,
                message=f"policy denied export {public_denial(exc.reason)}; not exported",
            )
        )
    except CapsuleSealInvalidError as exc:
        _discard_bundle(bundle_id)
        raise ConflictError(
            exc.client_text(tail="not exported")
            if isinstance(exc, CapsuleSealRequiredError)
            else f"capsule {exc.capsule_dir.name}: seal verification failed "
            f"(reason: {exc.reason}); not exported"
        )
    except UnsafeSkipsError as exc:
        _discard_bundle(bundle_id)
        raise ConflictError(
            client_error_text(
                exc,
                where="evidence export",
                run_id=run_id,
                message="the capsule records unsafe_skips; set allow_unsafe_skips to export it",
            )
        )
    except CapsuleValidationError as exc:
        _discard_bundle(bundle_id)
        from novafabric.server.errors import ValidationError

        raise ValidationError(
            client_error_text(
                exc,
                where="evidence export",
                run_id=run_id,
                message=(
                    "the capsule holds a symbolic link, which an export never follows"
                    if isinstance(exc, CapsuleLinkError)
                    else "the capsule is incomplete or malformed; not exported"
                ),
            )
        )
    except PolicyAuditUnavailableError as exc:
        # The export policy's decision could not be recorded, so nothing was built.
        _discard_bundle(bundle_id)
        logger.error("evidence export refused: %s", exc)
        return error_response(503, UNAVAILABLE_CODE, UNWRITABLE)
    except Exception:  # noqa: BLE001
        _discard_bundle(bundle_id)
        raise

    with _BUNDLES_LOCK:
        meta = dict(_BUNDLES[bundle_id])

    note(bundle_id=bundle_id)
    return _bundle_summary(meta, auth)


# ---------- get bundle metadata ----------


@router.get(
    "/{bundle_id}",
    response_model=None,
    operation_id="getEvidenceBundle",
    summary="Get evidence-bundle metadata",
    responses={
        200: {"model": BundleSummary, "description": "The bundle metadata."},
        **error_responses(401, 403, 404),
    },
)
async def get_evidence_bundle(
    bundle_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.auditor))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    with _BUNDLES_LOCK:
        meta = _BUNDLES.get(bundle_id)
    if not meta:
        raise NotFoundError(f"Evidence bundle '{bundle_id}' not found.")
    return _bundle_summary(meta, auth)


# ---------- download ----------


@router.get(
    "/{bundle_id}/download",
    response_model=None,
    response_class=FileResponse,
    operation_id="downloadEvidenceBundle",
    summary="Download an evidence bundle ZIP",
    responses={
        200: {
            "content": {"application/zip": {}},
            "description": "The bundle archive.",
            "headers": ATTACHMENT_HEADERS,
        },
        **error_responses(401, 403, 404),
    },
)
async def download_evidence_bundle(
    bundle_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.auditor))] = None,  # type: ignore[assignment]
) -> FileResponse:
    with _BUNDLES_LOCK:
        meta = _BUNDLES.get(bundle_id)
    if not meta:
        raise NotFoundError(f"Evidence bundle '{bundle_id}' not found.")
    bundle_path = meta.get("bundle_path")
    if not bundle_path or not Path(bundle_path).exists():
        raise NotFoundError(f"Bundle file for '{bundle_id}' not found on disk.")
    return FileResponse(
        path=bundle_path,
        media_type="application/zip",
        filename=f"{meta['run_id']}.zip",
    )


# ---------- helpers ----------


def _bool_flag(body: dict[str, Any], key: str) -> bool:
    """A JSON boolean flag of *body*; absent or ``null`` is ``False``.

    Anything else is a 400: ``bool("false")`` is ``True``, so coercing the raw
    value turned ``"allow_unsafe_skips": "false"`` into a waiver — the bundle
    was built from a capsule with unsafe skips and the policy gate saw zero.
    """
    value = body.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise BadRequestError(f"{key} must be a JSON boolean (true or false), got {value!r}")
    return value


def _export_names(body: dict[str, Any]) -> tuple[str, Path]:
    """Validate an export request; return ``(run_id, bundle_path)`` without touching a capsule.

    The same checks as :func:`_export_paths`, for a store that has no capsule directory.
    """
    if body.get("output_path") is not None:
        raise BadRequestError(
            "output_path is not accepted: the server writes the bundle to its own "
            "evidence directory and returns the path as bundle_path"
        )
    raw = body.get("run_id")
    if raw is None or raw == "":
        raise BadRequestError("run_id is required")
    try:
        run_id = require_path_segment(raw, "run_id")
        out_path = safe_child(_evidence_dir(), run_id, field="run_id", suffix=".zip")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        raise BadRequestError(path_refusal(exc, field="run_id")) from exc
    return run_id, out_path


def _export_paths(body: dict[str, Any], capsule_dir: Path) -> tuple[str, Path, Path]:
    """Validate an export request; return ``(run_id, capsule_path, bundle_path)``.

    ``run_id`` must be one safe path segment (no ``/``, ``\\``, ``..``, NUL, not
    absolute), so it can only name a capsule directly inside the server's capsule
    directory, and the server alone picks where the bundle is written: the
    evidence directory, ``<run_id>.zip``. A request that names an output path is
    refused (400): a ``writer`` once used it to overwrite any file the server
    could write (review server-01).
    """
    if body.get("output_path") is not None:
        raise BadRequestError(
            "output_path is not accepted: the server writes the bundle to its own "
            "evidence directory and returns the path as bundle_path"
        )
    raw = body.get("run_id")
    if raw is None or raw == "":
        raise BadRequestError("run_id is required")
    try:
        run_id = require_path_segment(raw, "run_id")
        # Resolved once here, so the builder and the seal check get a confined real path.
        capsule_path = resolve_inside(
            capsule_dir, safe_child(capsule_dir, run_id, field="run_id"), field="run_id"
        )
        out_path = safe_child(_evidence_dir(), run_id, field="run_id", suffix=".zip")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        raise BadRequestError(path_refusal(exc, field="run_id")) from exc
    if not capsule_is_there(capsule_path, run_id) or not (capsule_path / "capsule.yaml").is_file():
        raise NotFoundError(f"Capsule '{run_id}' not found.")
    return run_id, hold_run_directory(capsule_path), out_path


def _bundle_summary(meta: dict[str, Any], auth: AuthContext) -> dict[str, Any]:
    """The bundle's metadata as answered to *auth*.

    ``bundle_path`` is where the server keeps the bundle, so it is given in full to an admin
    only; any other role is told the file's name (what ``/download`` serves), never a directory.
    """
    path = meta.get("bundle_path")
    if path and not auth.has_role("admin"):
        path = Path(path).name
    return {
        "bundle_id": meta["bundle_id"],
        "run_id": meta["run_id"],
        "created_at": meta["created_at"],
        "size_bytes": meta.get("size_bytes", 0),
        "bundle_path": path,
        "seal_notes": meta.get("seal_notes", []),
    }
