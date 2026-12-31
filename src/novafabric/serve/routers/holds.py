"""Legal-holds route group (ADR-0031) — first ADR-0183 strangler-migration wave.

Extracted verbatim from the inline ``@app.*`` decorators in ``serve/app.py``.
Paths, methods, auth, response shapes, and status codes are unchanged:

- ``GET  /api/holds``                    — list active holds per registry, and
  apart from them the holds that retention bindings declare
- ``POST /api/holds``                    — place a hold
- ``POST /api/holds/{hold_id}/release``  — release a hold

The router is built by a factory so the caller injects its own auth
dependency: ``serve`` passes its shared-token ``verify_token`` closure;
``server`` can mount the same routes behind OIDC/RBAC (ADR-0183 §3).

Storage: the one legal-hold store shared with ``nova hold``
(:mod:`novafabric.retention.holds`, ``$NOVAFABRIC_HOME/registries/<registry>/
holds.jsonl``). Holds this router wrote before that store existed —
``<capsule_dir>/../registries/<registry>/holds.jsonl`` — are still listed and can
still be released, and every deletion gate keeps honouring them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel

from novafabric.retention.binding_holds import declared_binding_holds
from novafabric.retention.holds import (
    MAX_REASON_CHARS,
    HoldAuditUnavailableError,
    HoldLocations,
    HoldLockError,
    HoldNotFoundError,
    InvalidRegistryNameError,
    LedgersTooLargeError,
    place_hold,
    read_holds_cut,
)
from novafabric.retention.holds import (
    release_hold as _store_release_hold,
)
from novafabric.serve.documented_refusals import documented_refusals
from novafabric.serve.mutation_audit import unrecorded
from novafabric.serve.reader_text import clean_record
from novafabric.serve.refusal_text import hold_lock_refusal
from novafabric.serve.shown_paths import full_paths

logger = logging.getLogger(__name__)

#: Prefix of the actor recorded in the hash-chained audit log for holds placed or
#: released here. The full actor is ``serve-api:<credential fingerprint>``: the
#: fingerprint ``verify_token`` returns (a digest, never the token), so a release
#: names the credential that made it. With issued tokens (ADR-0252) more than one
#: credential can place and release holds; a bare ``serve-api`` named none of them.
_API_ACTOR = "serve-api"

#: The most ledger bytes one list reads, about 60,000 holds. A released hold stays in its
#: ledger. Only this list has the limit: what a hold protects does not depend on it.
MAX_LEDGER_BYTES = 16 * 1024 * 1024


def _actor(credential_fp: str) -> str:
    """The audit actor for a hold change made with the credential *credential_fp*."""
    return f"{_API_ACTOR}:{credential_fp}" if credential_fp else _API_ACTOR


class PlaceHoldRequest(BaseModel):
    registry: str
    reason: str
    duration_days: int | None = None


class HoldRecord(BaseModel):
    """One legal hold as stored in ``holds.jsonl`` (the shared hold store)."""

    hold_id: str
    registry: str
    reason: str
    duration_days: int | None = None
    created_at: str
    released_at: str | None = None


class RegistryHolds(BaseModel):
    name: str
    holds: list[HoldRecord]


class BindingHoldRecord(BaseModel):
    """A retention binding with ``legal_hold: true``. What it matches is not listed."""

    hold_id: str
    registry: str
    binding_id: str


class UnknownBindingHoldRecord(BaseModel):
    """A retention policy, or one of its bindings, whose hold cannot be read."""

    registry: str
    binding_id: str | None = None
    reason: str


class HoldsListResponse(BaseModel):
    total_active: int
    registries: list[RegistryHolds]
    #: Holds of retention bindings, not counted in ``total_active``.
    binding_holds: list[BindingHoldRecord]
    #: Not empty: more runs may be held than ``binding_holds`` says.
    binding_holds_unknown: list[UnknownBindingHoldRecord]


class HoldCreatedResponse(BaseModel):
    hold_id: str
    registry: str
    reason: str
    duration_days: int | None = None
    created_at: str


class HoldReleasedResponse(BaseModel):
    released: bool
    hold_id: str
    registry: str


def build_holds_router(
    verify_token: Callable[..., Any],
    *,
    locations: HoldLocations,
) -> APIRouter:
    """Build the legal-holds router.

    ``verify_token`` is the auth dependency guarding every route. New holds go
    to the shared store (``$NOVAFABRIC_HOME/registries``); ``locations``
    are the pre-unification ones beside the capsule store, still read and released
    from. They are worked out on every request, so a hold whose storage goes away is
    listed as unreadable (``__corrupt__:<registry>``), never dropped from the list.
    """
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["holds"])

    @router.get(
        "/api/holds",
        operation_id="dashboardListHolds",
        responses={
            200: {"model": HoldsListResponse},
            413: {"description": "The ledgers are too large for one list; no part is returned."},
        },
        response_model=None,
    )
    async def list_holds(request: Request) -> dict[str, Any]:
        by_registry: dict[str, list[dict[str, Any]]] = {}
        try:
            holds = await asyncio.to_thread(read_holds_cut, MAX_LEDGER_BYTES, locations)
        except LedgersTooLargeError:
            raise HTTPException(
                status_code=413,
                detail="the legal-hold ledgers are over the size limit of one list "
                f"({MAX_LEDGER_BYTES // 2**20} MiB), and no part of them is returned. Every hold "
                "stays in force; `nova hold list REGISTRY` on the server lists them",
            ) from None
        for hold in holds:
            bucket = by_registry.setdefault(hold.registry, [])
            if hold.active:
                bucket.append(hold.as_dict())
        registries = [
            {"name": name, "holds": holds} for name, holds in sorted(by_registry.items())
        ]
        total_active = sum(len(r["holds"]) for r in registries)
        declared = await asyncio.to_thread(declared_binding_holds, extra_roots=locations)
        listed = {
            "total_active": total_active,
            "registries": registries,
            "binding_holds": list({h.hold_id: h.as_dict() for h in declared.holds}.values()),
            "binding_holds_unknown": [u.as_dict() for u in declared.unknown],
        }
        if full_paths(request):
            return listed
        # A reason is what somebody wrote: below ``admin`` it is cleaned, as the
        # other record reads do. Off the loop, the ledgers can be large.
        cleaned: dict[str, Any] = await asyncio.to_thread(clean_record, listed)
        return cleaned

    @router.post(
        "/api/holds",
        operation_id="dashboardPlaceHold",
        responses={200: {"model": HoldCreatedResponse}},
        response_model=None,
    )
    async def create_hold(
        body: PlaceHoldRequest = Body(...),
        # The router-level dependency already ran; FastAPI caches it per request,
        # so this only reads the fingerprint it returned.
        credential_fp: Any = Depends(verify_token),
    ) -> dict[str, Any]:
        for param, val in (("registry", body.registry),):
            if "/" in val or ".." in val:
                raise HTTPException(
                    status_code=400,
                    detail=f"invalid {param}: must not contain '/' or '..'",
                )
        if not body.registry.strip():
            raise HTTPException(status_code=422, detail="registry must not be empty")
        if not body.reason.strip():
            raise HTTPException(status_code=422, detail="reason must not be empty")
        if len(body.reason) > MAX_REASON_CHARS:
            raise HTTPException(
                status_code=400,
                detail=f"reason must be at most {MAX_REASON_CHARS:,} characters, not "
                f"{len(body.reason):,}; no hold was placed. Keep a longer text elsewhere and "
                "name it here",
            )
        lost: list[str] = []
        try:
            # Off the loop: it waits for a delete that is running.
            record = await asyncio.to_thread(
                place_hold,
                body.registry,
                body.reason,
                body.duration_days,
                actor=_actor(str(credential_fp or "")),
                not_recorded=lost.append,
            )
        except HoldAuditUnavailableError:
            raise HTTPException(
                status_code=503, detail="the audit log cannot be written, so no hold was placed"
            ) from None
        except HoldLockError as exc:
            logger.error("no hold was placed: %s", exc)  # the whole path stays in the log
            raise HTTPException(
                status_code=503, detail=f"no hold was placed. {hold_lock_refusal(exc)}"
            ) from None
        except InvalidRegistryNameError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        placed = {k: v for k, v in record.as_dict().items() if k != "released_at"}
        return unrecorded(placed) if lost else placed

    @router.post(
        "/api/holds/{hold_id}/release",
        operation_id="dashboardReleaseHold",
        responses={200: {"model": HoldReleasedResponse}, **documented_refusals(422)},
        response_model=None,
    )
    async def release_hold(
        hold_id: str,
        credential_fp: Any = Depends(verify_token),
    ) -> dict[str, Any]:
        if "/" in hold_id or ".." in hold_id:
            raise HTTPException(status_code=400, detail="invalid hold_id")
        lost: list[str] = []
        try:
            registries = _store_release_hold(
                hold_id,
                actor=_actor(str(credential_fp or "")),
                extra_roots=locations,
                not_recorded=lost.append,
            )
        except HoldAuditUnavailableError:
            raise HTTPException(
                status_code=503, detail="the audit log cannot be written, so no hold was released"
            ) from None
        except HoldLockError as exc:
            logger.error("the hold release did not finish: %s", exc)
            raise HTTPException(
                status_code=503,
                detail="the release did not finish; list the holds. " + hold_lock_refusal(exc),
            ) from None
        except InvalidRegistryNameError:
            raise HTTPException(status_code=400, detail="invalid hold_id") from None
        except HoldNotFoundError:
            raise HTTPException(
                status_code=404, detail=f"hold not found or already released: {hold_id}"
            ) from None
        released = {"released": True, "hold_id": hold_id, "registry": registries[0]}
        return unrecorded(released) if lost else released

    return router
