"""NovaSeal maker-checker route — /v0/seal.

Implements:
  GET  /v0/seal/policy                     latest promotion policy (or 404)
  GET  /v0/seal/{capsule_id}/proposals     list proposals with status
  POST /v0/seal/{capsule_id}/verify        run five-check SoD verifier
"""

from __future__ import annotations

import base64
import json
import logging
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    require_path_segment,
    safe_child,
)
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.exceptions import BundleNotFoundError, PolicyNotFoundError
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    PROPOSAL_PAYLOAD_TYPE,
    EnvelopeError,
    verify_promote_envelope,
)
from novafabric.promote.verifier import stored_decision, verify_sod
from novafabric.serve.refusal_text import path_refusal
from novafabric.serve.safe_errors import withheld_text
from novafabric.server.auth import AuthContext
from novafabric.server.capsule_lease import keeps_capsules_locally, lend_capsule
from novafabric.server.capsule_store import (
    CapsuleNotStoredError,
    CapsuleStore,
    FilesystemCapsuleStore,
)
from novafabric.server.deps import get_capsule_dir, get_capsule_store
from novafabric.server.errors import (
    BadRequestError,
    NotFoundError,
    PayloadTooLargeError,
    ValidationError,
)
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import MAX_LIST_ROWS
from novafabric.server.schemas import error_responses

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/seal", tags=["seal"])

# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class PolicyResponse(BaseModel):
    version: int
    predicate: dict[str, Any]
    created_at: str


class ProposalSummary(BaseModel):
    uuid: str
    capsule_id: str
    proposer_subject: str
    justification: str
    timestamp: str
    policy_version: str
    has_approval: bool
    approver_subject: str | None = None
    approval_timestamp: str | None = None
    # "approved", "rejected", or "unreadable" (an approval is stored and no decision can
    # be read from it); null when none is stored.
    decision: str | None = None


class VerifyResponse(BaseModel):
    capsule_id: str
    passed: bool
    exit_code: int
    message: str
    check_results: list[dict[str, Any]]
    # Review cli-b-01: the proposal's signed capsule digest was recomputed from the
    # server's copy of the capsule (exit 10 when it changed or is absent).
    content_checked: bool = False
    # On a pass, the environment the proposal (or bypass) was signed for; not checked.
    target_environment: str | None = None


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------


def _data_dir() -> Path:
    """Return the NovaSeal data directory (base for PromoteBundleStore).

    The directory ``nova seal`` uses: ``seal_data_dir()``. Warns once when bundles are
    left under the old ``~/.novafabric``.
    """
    from novafabric.promote.service_data_dir import service_seal_data_dir

    return service_seal_data_dir()


def _fallback_dirs(data_dir: Path) -> tuple[Path, ...]:
    """The older locations read alongside the default store."""
    from novafabric._paths import seal_fallback_data_dirs

    return seal_fallback_data_dirs(data_dir)


def _merkle_db_path() -> Path:
    """Return the NovaSeal Merkle log DB path (used by PolicyStore)."""
    from novafabric.trust.novaseal.config import SealConfigError, resolve_merkle_db_path

    try:
        return resolve_merkle_db_path()
    except SealConfigError as exc:
        # The message names a path of the server's: the log has it, the client does not.
        logger.warning("seal_config_unusable", extra={"error": str(exc)})
        raise ValidationError(
            "The server's NovaSeal configuration cannot be used, so no policy was read."
        ) from None


# ---------------------------------------------------------------------------
# GET /v0/seal/policy
# ---------------------------------------------------------------------------


@router.get("/policy", response_model=PolicyResponse, responses=error_responses(404))
async def get_seal_policy(
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> PolicyResponse:
    """Return the latest promotion policy predicate, or 404 if none exists."""
    db_path = _merkle_db_path()
    # Inside a sealed capsule the store is read without writing anything.
    policy_store = PolicyStore(db_path, read_only=sealed_capsule_containing(db_path) is not None)
    try:
        try:
            version = policy_store.get_latest_version()
            bundle_json = policy_store.get_latest()
        except PolicyNotFoundError:
            raise NotFoundError("No promotion policy found — run `nova policy sign` to create one.")
        created_at = policy_store.get_latest_created_at()
    finally:
        policy_store.close()

    # bundle_json may be a raw predicate or a DSSE envelope
    bundle = json.loads(bundle_json)
    if "payloadType" in bundle and "payload" in bundle:
        raw = bundle["payload"]
        pad = 4 - len(raw) % 4
        if pad != 4:
            raw += "=" * pad
        predicate: dict[str, Any] = json.loads(base64.urlsafe_b64decode(raw))
    else:
        predicate = bundle

    return PolicyResponse(
        version=version,
        predicate=predicate,
        created_at=created_at,
    )


# ---------------------------------------------------------------------------
# GET /v0/seal/{capsule_id}/proposals
# ---------------------------------------------------------------------------


@router.get(
    "/{capsule_id}/proposals",
    response_model=list[ProposalSummary],
    responses=error_responses(400, 413),
)
async def list_seal_proposals(
    capsule_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> list[ProposalSummary]:
    """List all proposals for a capsule with their approval status.

    ``capsule_id`` names a directory of the promote bundle store, so it must be
    one safe path segment (no ``..``, separator or NUL): 400 otherwise, before
    the store is read. More than ``MAX_LIST_ROWS`` of them are a 413: the answer is a
    bare array, which cannot say that it is cut.
    """
    try:
        capsule_id = require_path_segment(capsule_id, "capsule_id")
    except UnsafePathSegmentError as exc:
        raise BadRequestError(str(exc)) from exc
    data_dir = _data_dir()
    bundle_store = PromoteBundleStore(data_dir, fallback_dirs=_fallback_dirs(data_dir))

    proposal_uuids = bundle_store.list_proposals(capsule_id)
    if len(proposal_uuids) > MAX_LIST_ROWS:
        raise PayloadTooLargeError(
            f"more than {MAX_LIST_ROWS:,} proposals: no part of them is returned",
            code="too_many_proposals",
        )
    summaries: list[ProposalSummary] = []

    for proposal_uuid in proposal_uuids:
        # Default values if parsing fails
        proposer_subject = ""
        justification = ""
        timestamp = ""
        policy_version = ""

        try:
            proposal_bytes = bundle_store.get_proposal(capsule_id, proposal_uuid)
            payload_bytes, ps = verify_promote_envelope(proposal_bytes, PROPOSAL_PAYLOAD_TYPE)
            proposer_subject = ps
            predicate = json.loads(payload_bytes)
            justification = predicate.get("justification", "")
            timestamp = predicate.get("timestamp", "")
            policy_version = str(predicate.get("policy_version", ""))
        except (BundleNotFoundError, EnvelopeError, json.JSONDecodeError):
            # Envelope unreadable — still include with defaults
            pass

        # A signed "rejected" is stored in the same place and is not an approval.
        stored = stored_decision(capsule_id, proposal_uuid, bundle_store)

        summaries.append(
            ProposalSummary(
                uuid=proposal_uuid,
                capsule_id=capsule_id,
                proposer_subject=proposer_subject,
                justification=justification,
                timestamp=timestamp,
                policy_version=policy_version,
                has_approval=stored.decision == "approved",
                approver_subject=stored.approver_subject,
                approval_timestamp=stored.timestamp,
                decision=stored.decision,
            )
        )

    return summaries


# ---------------------------------------------------------------------------
# POST /v0/seal/{capsule_id}/verify
# ---------------------------------------------------------------------------

_CHECK_NAMES = [
    "Proposal signature + proposer in policy",
    "Approval signature + approver in policy",
    "proposal_digest match",
    "No self-approval",
    "Timestamp ordering (approval > proposal)",
]

# exit_code → which check failed (0-indexed)
_EXIT_CODE_TO_CHECK: dict[int, int] = {3: 0, 4: 1, 5: 2, 6: 3, 7: 4}


@router.post(
    "/{capsule_id}/verify",
    response_model=VerifyResponse,
    responses=error_responses(400),
)
async def verify_seal_chain(
    capsule_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    store: Annotated[CapsuleStore, Depends(get_capsule_store)] = None,  # type: ignore[assignment]
) -> VerifyResponse:
    """Run the five-check SoD verifier for a capsule's promote bundles.

    The proposal's signed capsule digest is recomputed from the server's capsule
    (review cli-b-01): content changed since the proposal, or a capsule the server
    does not hold, fails with ``exit_code`` 10. With another capsule store the
    capsule is lent as a checked temporary copy: 503 when the store does not
    answer, 500 when what it holds fails a check, never the local directory.
    """
    if store is None:  # called outside the app: the capsule directory is the store
        store = FilesystemCapsuleStore(capsule_dir)
    if keeps_capsules_locally(store):
        try:
            capsule_path = safe_child(capsule_dir, capsule_id, field="capsule_id")
        except (UnsafePathSegmentError, PathEscapeError) as exc:
            raise BadRequestError(path_refusal(exc, field="capsule_id")) from exc
        return _verify_chain(capsule_id, capsule_path)
    try:
        lease = await lend_capsule(store, capsule_id, field="capsule_id")
    except CapsuleNotStoredError:
        # The same checks as for a capsule the filesystem store does not hold (the
        # trust root first, then exit 10), on a path that cannot exist.
        with tempfile.TemporaryDirectory(prefix="absent-") as empty:
            return _verify_chain(capsule_id, Path(empty) / "none", held=False)
    with lease as lent:
        return _verify_chain(capsule_id, lent)


def _verify_chain(capsule_id: str, capsule_path: Path, *, held: bool = True) -> VerifyResponse:
    data_dir = _data_dir()
    db_path = _merkle_db_path()

    bundle_store = PromoteBundleStore(data_dir, fallback_dirs=_fallback_dirs(data_dir))
    policy_store = PolicyStore(db_path, read_only=True)

    try:
        result = verify_sod(capsule_id, policy_store, bundle_store, capsule_dir=capsule_path)
    finally:
        policy_store.close()

    message = result.message
    if not held and result.exit_code == 10:
        message = f"capsule {capsule_id!r} is not held by this server"
    elif result.public_message is not None:
        message = withheld_text(
            result.message,
            where=f"approval check of capsule {capsule_id!r}",
            message=result.public_message,
        )

    check_results: list[dict[str, Any]]
    if result.bypass_used:
        # A bypass skips the five checks: none ran, so none is reported as passed.
        check_results = []
    elif result.passed:
        # All 5 checks passed
        check_results = [
            {"check": i + 1, "name": name, "passed": True, "message": "ok"}
            for i, name in enumerate(_CHECK_NAMES)
        ]
    else:
        failed_check_idx = _EXIT_CODE_TO_CHECK.get(result.exit_code, -1)
        check_results = []
        for i, name in enumerate(_CHECK_NAMES):
            if i < failed_check_idx:
                check_results.append(
                    {"check": i + 1, "name": name, "passed": True, "message": "ok"}
                )
            elif i == failed_check_idx:
                check_results.append(
                    {"check": i + 1, "name": name, "passed": False, "message": message}
                )
            else:
                # Not reached
                break

        # If exit_code is 8 (missing approval) or 9 (missing proposal), no check entries
        if failed_check_idx == -1:
            check_results = []

    return VerifyResponse(
        capsule_id=capsule_id,
        passed=result.passed,
        exit_code=result.exit_code,
        message=message,
        check_results=check_results,
        content_checked=result.content_checked,
        target_environment=result.target_environment,
    )
