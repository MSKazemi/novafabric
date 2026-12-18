"""Credentials on the long-lived streams of ``nova serve``.

A Server-Sent Events stream or a WebSocket outlives the request that opened it,
and neither browser API can set an ``Authorization`` header. This module holds the
two things that follow from that:

* **Stream tickets.** ``POST /api/stream-ticket`` (token in the header) returns a
  short-lived, single-use ticket for one stream, which the URL carries instead of
  the token. ``?token=`` is still accepted on the stream routes, and deprecated.
* **Re-checking.** A Server-Sent Events stream opened by an issued token
  (ADR-0252) asks the token store again every :func:`recheck_seconds`, and at
  once when this server revokes a token, and ends when the token is no longer
  active. The server token has no record and cannot be revoked; the two
  WebSockets accept nothing else.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Final

from novafabric.serve import token_store
from novafabric.serve.auth import token_fingerprint, token_matches
from novafabric.serve.download_tickets import DownloadTicketError, DownloadTicketStore

logger = logging.getLogger(__name__)

RECHECK_ENV: Final = "NOVA_SERVE_STREAM_RECHECK_SECONDS"
DEFAULT_RECHECK_S: Final = 15.0
#: The interval can be shortened, never stretched past this.
MAX_RECHECK_S: Final = 30.0
#: A stream ticket is used as soon as it is received.
STREAM_TICKET_TTL_S: Final = 30.0

#: Stream name (as a ticket request spells it) to route path.
STREAM_PATHS: Final[dict[str, str]] = {
    "runs": "/api/runs/stream",
    "metrics": "/metrics/stream",
    "topology": "/topology/stream",
    "tv5": "/api/tv5/ws",
}
#: The streams that accept only the server token.
SERVER_TOKEN_ONLY: Final = frozenset({"/topology/stream", "/api/tv5/ws"})


class StreamRefusedError(Exception):
    """The credential presented does not open this stream."""


class ServerTokenRequiredError(StreamRefusedError):
    """This stream accepts only the server token."""


def recheck_seconds() -> float:
    """How often an open stream re-checks its token, from :data:`RECHECK_ENV`."""
    raw = os.environ.get(RECHECK_ENV, "").strip()
    if not raw:
        return DEFAULT_RECHECK_S
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not value > 0:
        logger.warning(
            "%s=%r is not a positive number; using %g", RECHECK_ENV, raw, DEFAULT_RECHECK_S
        )
        return DEFAULT_RECHECK_S
    if value > MAX_RECHECK_S:
        logger.warning("%s=%r is above the limit; using %g", RECHECK_ENV, raw, MAX_RECHECK_S)
        return MAX_RECHECK_S
    return value


@dataclass(frozen=True)
class StreamCredential:
    """What opened a stream, without the secret itself."""

    #: :func:`token_store.digest` of an issued token; ``None`` for the server token.
    token_digest: str | None
    #: Audit fingerprint.
    subject: str

    def is_active(self) -> bool:
        """False once the issued token is revoked, or the store cannot be read."""
        if self.token_digest is None:
            return True
        try:
            return token_store.is_active_digest(self.token_digest)
        except (OSError, UnicodeError):
            logger.warning("token store unreadable; ending a stream", exc_info=True)
            return False


class StreamAuth:
    """Tickets and re-checks for one app's streams."""

    def __init__(self, server_token: str, *, recheck_s: float) -> None:
        self._server_token = server_token
        self.recheck_s = recheck_s
        # The store's "bundle id" slot holds the stream's route path.
        self.tickets = DownloadTicketStore(ttl_s=STREAM_TICKET_TTL_S)
        self._wakes: set[asyncio.Event] = set()
        self._warned: set[str] = set()

    # ---------- credentials ----------

    def credential_for(self, token: str) -> StreamCredential:
        """The credential behind *token*.

        Raises:
            StreamRefusedError: neither the server token nor an active issued one.
        """
        if token_matches(token, self._server_token):
            return StreamCredential(None, token_fingerprint(self._server_token))
        record = token_store.find_active(token)
        if record is None:
            raise StreamRefusedError("invalid or missing token")
        return StreamCredential(token_store.digest(token), str(record.get("fingerprint", "")))

    def mint_ticket(self, stream: str, token: str) -> str:
        """A single-use ticket for *stream*, on behalf of *token*.

        Raises:
            StreamRefusedError: the token does not open this stream.
        """
        path = STREAM_PATHS[stream]
        credential = self.credential_for(token)
        if path in SERVER_TOKEN_ONLY and credential.token_digest is not None:
            raise ServerTokenRequiredError("this stream accepts only the server token")
        return self.tickets.mint(
            path, credential.subject, credential_digest=credential.token_digest
        )

    def redeem_ticket(self, ticket: str, path: str) -> StreamCredential:
        """Consume *ticket* for the stream at *path*.

        Raises:
            StreamRefusedError: unknown, used, expired, for another stream, or
                minted by a token that has since been revoked.
        """
        try:
            redeemed = self.tickets.redeem(ticket, path)
        except DownloadTicketError:
            raise StreamRefusedError("invalid or expired stream ticket") from None
        credential = StreamCredential(redeemed.credential_digest, redeemed.subject)
        if not credential.is_active():
            raise StreamRefusedError("the token that minted this ticket has been revoked")
        return credential

    def open(self, path: str, *, token: str | None, ticket: str | None) -> StreamCredential:
        """The credential for a connect that carries its secret in the URL.

        Raises:
            StreamRefusedError: neither opens the stream.
        """
        if token:
            credential = self.credential_for(token)
            if path in SERVER_TOKEN_ONLY and credential.token_digest is not None:
                raise ServerTokenRequiredError("this stream accepts only the server token")
            self.warn_query_token(path)
            return credential
        if ticket:
            return self.redeem_ticket(ticket, path)
        raise StreamRefusedError("invalid or missing token")

    def warn_query_token(self, path: str) -> None:
        """Say once per stream that ``?token=`` is deprecated. Never logs the value."""
        if path in self._warned:
            return
        self._warned.add(path)
        logger.warning(
            "?token= on %s is deprecated and will be removed in the next release; "
            "send the token in the Authorization header, or use a ticket from "
            "POST /api/stream-ticket",
            path,
        )

    # ---------- open streams ----------

    def token_revoked(self) -> None:
        """Make every open stream re-check now."""
        for wake in list(self._wakes):
            wake.set()

    async def _until_inactive(self, credential: StreamCredential, wake: asyncio.Event) -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=self.recheck_s)
            wake.clear()
            if not credential.is_active():
                return

    async def guard(
        self, body: AsyncIterator[str], credential: StreamCredential
    ) -> AsyncGenerator[str, None]:
        """*body*, ended as soon as *credential* is found to be inactive."""
        if credential.token_digest is None:  # nothing can revoke the server token
            async for chunk in body:
                yield chunk
            return
        wake = asyncio.Event()
        self._wakes.add(wake)
        watcher = asyncio.ensure_future(self._until_inactive(credential, wake))
        pending: asyncio.Future[str] | None = None
        try:
            while not watcher.done():
                pending = asyncio.ensure_future(anext(body))
                await asyncio.wait({pending, watcher}, return_when=asyncio.FIRST_COMPLETED)
                if watcher.done():
                    return
                try:
                    chunk = pending.result()
                except StopAsyncIteration:
                    return
                yield chunk
        finally:
            self._wakes.discard(wake)
            watcher.cancel()
            if pending is not None and not pending.done():
                # Cancels the source at its await, so its own cleanup runs. Not
                # awaited: this block may itself be running under a cancellation.
                pending.cancel()
            elif isinstance(body, AsyncGenerator):
                await body.aclose()
