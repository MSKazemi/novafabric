# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Mint a single-use download ticket for one Evidence Bundle.

``POST /api/evidence/{bundle_id}/download-ticket`` (``read`` scope) is
authenticated like any other route, by the ``Authorization: Bearer`` header
the dashboard sends. It answers with a ticket that
``GET /api/evidence/{bundle_id}/download?ticket=…`` accepts in place of the
token, once, for about a minute (see :mod:`novafabric.serve.download_tickets`).

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen
(``tests/serve/test_route_freeze_guard.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Executor
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from novafabric.serve.browser_session import SESSION_SCOPE_KEY
from novafabric.serve.download_tickets import DownloadTicketStore
from novafabric.serve.shown_paths import full_paths


class DownloadTicketResponse(BaseModel):
    """A ticket for one bundle download."""

    ticket: str
    bundle_id: str
    expires_in: int
    """Seconds until the ticket stops being accepted."""
    download_url: str
    """Server-relative download URL with the ticket in its query."""


def build_download_tickets_router(
    verify_token: Callable[..., Any],
    *,
    store: DownloadTicketStore,
    check_bundle: Callable[[str, bool], None],
    credential_digest: Callable[[str | None, str | None], str | None],
    reads: Executor | None = None,
) -> APIRouter:
    """Build the ticket-minting router.

    ``verify_token`` authenticates the request and returns the caller's audit
    fingerprint, which the ticket remembers. ``check_bundle``, given the bundle id
    and whether the caller holds ``admin``, raises the same HTTP errors as the
    download route (400 bad id, 403 withheld, 404 missing, 422 unreadable) so a
    ticket is never minted for a download that would fail.
    ``credential_digest`` maps the request's ``(?token=, Authorization)`` to the
    digest of the issued token that authenticated it, or ``None`` for the server
    token; the ticket keeps it so revoking that token voids the ticket.
    ``reads`` runs ``check_bundle``; without it the loop's shared pool does.
    """
    router = APIRouter(tags=["evidence"])

    @router.post(
        "/api/evidence/{bundle_id}/download-ticket",
        operation_id="dashboardMintEvidenceDownloadTicket",
        responses={200: {"model": DownloadTicketResponse}},
        response_model=None,
    )
    async def mint_download_ticket(
        request: Request,
        bundle_id: str,
        subject: str = Depends(verify_token),
        t: str | None = Query(default=None, alias="token"),
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Mint a single-use ticket for downloading this Evidence Bundle.

        ``GET /api/evidence/{bundle_id}/download?ticket=…`` accepts the ticket in
        place of the token: once, within ``expires_in`` seconds, for this bundle
        only. A used or expired ticket is 401, a ticket for another bundle 403.
        A missing bundle is 404 and an unsafe id 400, as on the download route, and
        a bundle that route refuses below ``admin`` is 403 here too.
        Revoking the issued token that minted a ticket voids the ticket (401).
        """
        full = full_paths(request)
        await asyncio.get_running_loop().run_in_executor(reads, check_bundle, bundle_id, full)
        issued = credential_digest(t, authorization)
        ticket = store.mint(
            bundle_id,
            subject,
            credential_digest=issued,
            session=request.scope.get(SESSION_SCOPE_KEY),
            full=full,
        )
        body = DownloadTicketResponse(
            ticket=ticket,
            bundle_id=bundle_id,
            expires_in=int(store.ttl_s),
            download_url=(
                f"/api/evidence/{quote(bundle_id, safe='')}/download"
                f"?ticket={quote(ticket, safe='')}"
            ),
        )
        # The body carries a credential: never cache it.
        return JSONResponse(
            content=body.model_dump(),
            headers={"Cache-Control": "private, no-store"},
        )

    return router
