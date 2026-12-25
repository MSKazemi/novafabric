"""Credentials on the long-lived streams of ``nova serve``.

A Server-Sent Events stream or a WebSocket outlives the request that opened it,
and neither browser API can set an ``Authorization`` header. This module holds the
two things that follow from that:

* **Stream tickets.** ``POST /api/stream-ticket`` (token in the header) returns a
  short-lived, single-use ticket for one stream, which the URL carries instead of
  the token. ``?token=`` is refused; a client that can set headers sends
  ``Authorization: Bearer`` instead.
* **Re-checking.** A Server-Sent Events stream opened by an issued token
  (ADR-0252) asks the token store again every :func:`recheck_seconds`, and at
  once when this server revokes a token, and ends when the token is no longer
  active, which includes a token whose lifetime is over. The server token has no
  record and cannot be revoked. A stream that a browser session opened also ends when
  that session is signed out (at once) or ended by ``nova serve --end-sessions`` (at the
  next re-check), whichever token is behind it; not when the session times out.
* **WebSockets.** The topology viewer's two WebSockets accept the server token or an
  issued token that holds at least ``read``, such as the short-lived one
  ``POST /api/topology/credential`` mints for a viewer on another origin. An open
  socket is closed (4401) by the same re-check as an event stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from typing import Final

from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocket

from novafabric.serve import authz, token_store
from novafabric.serve.auth import token_fingerprint, token_matches
from novafabric.serve.download_tickets import DownloadTicketError, DownloadTicketStore
from novafabric.serve.stream_guard import StreamGuard

logger = logging.getLogger(__name__)

RECHECK_ENV: Final = "NOVA_SERVE_STREAM_RECHECK_SECONDS"
DEFAULT_RECHECK_S: Final = 15.0
#: The interval can be shortened, never stretched past this.
MAX_RECHECK_S: Final = 30.0
MAX_STREAMS_ENV: Final = "NOVA_SERVE_MAX_STREAMS_PER_CREDENTIAL"
#: Open event streams and WebSockets together. A dashboard tab holds one, a
#: topology viewer up to three.
DEFAULT_MAX_STREAMS: Final = 32
#: A stream ticket is used as soon as it is received.
STREAM_TICKET_TTL_S: Final = 30.0

#: Stream name (as a ticket request spells it) to route path.
STREAM_PATHS: Final[dict[str, str]] = {
    "runs": "/api/runs/stream",
    "metrics": "/metrics/stream",
    "topology": "/topology/stream",
    "tv5": "/api/tv5/ws",
}
#: The WebSockets: they open for an issued token only if it holds ``read`` or more.
WEBSOCKET_PATHS: Final = frozenset({"/topology/stream", "/api/tv5/ws"})


class StreamRefusedError(Exception):
    """The credential presented does not open this stream."""


class ScopeRequiredError(StreamRefusedError):
    """The token is known but holds no scope that opens this stream."""


class TooManyStreamsError(StreamRefusedError):
    """This credential already holds as many streams as it may."""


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


def max_streams() -> int:
    """How many streams one credential may hold open, from :data:`MAX_STREAMS_ENV`."""
    raw = os.environ.get(MAX_STREAMS_ENV, "").strip()
    if not raw:
        return DEFAULT_MAX_STREAMS
    if raw.isascii() and raw.isdigit() and int(raw) > 0:
        return int(raw)
    logger.warning(
        "%s=%r is not a positive integer; using %d", MAX_STREAMS_ENV, raw, DEFAULT_MAX_STREAMS
    )
    return DEFAULT_MAX_STREAMS


class _SlotResponse(StreamingResponse):
    """An event stream that gives its place back however it ends."""

    def __init__(
        self, body: AsyncIterator[str], release: Callable[[], None], headers: Mapping[str, str]
    ) -> None:
        super().__init__(body, media_type="text/event-stream", headers=headers)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


@dataclass(frozen=True)
class StreamCredential:
    """What opened a stream, without the secret itself."""

    #: :func:`token_store.digest` of an issued token; ``None`` for the server token.
    token_digest: str | None
    #: Audit fingerprint.
    subject: str
    #: Says whether the browser session that opened the stream lets it go on
    #: (``BrowserSessions.watch``); ``None`` when no session did.
    session_allows: Callable[[], bool] | None = field(default=None, repr=False)

    def can_end(self) -> bool:
        """False for the server token on its own: nothing revokes it."""
        return self.token_digest is not None or self.session_allows is not None

    def full_paths(self) -> bool:
        """True for ``admin``: the server token, or an issued token of that scope."""
        if self.token_digest is None:
            return True
        record = token_store.find_by_digest(self.token_digest)
        return record is not None and authz.record_scope(record) is authz.Scope.admin

    def holds_read(self) -> bool:
        """True for the server token, or an issued token holding ``read`` or more."""
        if self.token_digest is None:
            return True
        record = token_store.find_by_digest(self.token_digest)
        held = authz.record_scope(record) if record is not None else None
        return held is not None and authz.satisfies(held, authz.Scope.read)

    def is_active(self) -> bool:
        """False once the token is revoked or has expired, or its session was ended.

        Also while the token store cannot be read.
        """
        if self.session_allows is not None and not self.session_allows():
            return False
        if self.token_digest is None:
            return True
        try:
            return token_store.is_active_digest(self.token_digest)
        except (OSError, UnicodeError):
            logger.warning("token store unreadable; ending a stream", exc_info=True)
            return False


class StreamAuth:
    """Tickets and re-checks for one app's streams."""

    def __init__(
        self,
        server_token: str,
        *,
        recheck_s: float,
        watch_session: Callable[[str], Callable[[], bool] | None] | None = None,
    ) -> None:
        self._server_token = server_token
        # ``BrowserSessions.watch``; without it a session opens no stream.
        self._watch_session = watch_session
        self.recheck_s = recheck_s
        # The store's "bundle id" slot holds the stream's route path.
        self.tickets = DownloadTicketStore(ttl_s=STREAM_TICKET_TTL_S)
        self._guard = StreamGuard(recheck_s=recheck_s)
        self.max_streams = max_streams()
        # Keyed by token digest; None is the server token.
        self._open: Counter[str | None] = Counter()

    # ---------- credentials ----------

    def _session_allows(self, session: str | None) -> Callable[[], bool] | None:
        if session is None:
            return None
        allows = self._watch_session(session) if self._watch_session is not None else None
        if allows is None:
            raise StreamRefusedError("the browser session behind this request has ended")
        return allows

    def credential_for(self, token: str, *, session: str | None = None) -> StreamCredential:
        """The credential behind *token*, sent by the browser session *session* if one did.

        Raises:
            StreamRefusedError: neither the server token nor an active issued one, or the
                session has ended.
        """
        allows = self._session_allows(session)
        if token_matches(token, self._server_token):
            return StreamCredential(None, token_fingerprint(self._server_token), allows)
        record = token_store.find_active(token)
        if record is None:
            raise StreamRefusedError("invalid or missing token")
        return StreamCredential(
            token_store.digest(token), str(record.get("fingerprint", "")), allows
        )

    def mint_ticket(self, stream: str, token: str, *, session: str | None = None) -> str:
        """A single-use ticket for *stream*, on behalf of *token*.

        *session* names the browser session that asked, if one did; the ticket ends with it.

        Raises:
            StreamRefusedError: the token does not open this stream.
        """
        path = STREAM_PATHS[stream]
        credential = self.credential_for(token)
        if path in WEBSOCKET_PATHS and not credential.holds_read():
            raise ScopeRequiredError("this token holds no scope that opens this stream")
        return self.tickets.mint(
            path, credential.subject, credential_digest=credential.token_digest, session=session
        )

    def redeem_ticket(self, ticket: str, path: str) -> StreamCredential:
        """Consume *ticket* for the stream at *path*.

        Raises:
            StreamRefusedError: unknown, used, expired, for another stream, minted
                by a token that has since been revoked, or by a browser session
                that has since ended.
        """
        try:
            redeemed = self.tickets.redeem(ticket, path)
        except DownloadTicketError:
            raise StreamRefusedError("invalid or expired stream ticket") from None
        credential = StreamCredential(
            redeemed.credential_digest,
            redeemed.subject,
            self._session_allows(redeemed.session),
        )
        if not credential.is_active():
            raise StreamRefusedError("the token that minted this ticket has been revoked")
        return credential

    def open(self, path: str, *, token: str | None, ticket: str | None) -> StreamCredential:
        """The credential for a WebSocket: *token* from its header, or a URL ticket.

        Raises:
            StreamRefusedError: neither opens the stream.
        """
        if token:
            credential = self.credential_for(token)
            if path in WEBSOCKET_PATHS and not credential.holds_read():
                raise ScopeRequiredError("this token holds no scope that opens this stream")
            return credential
        if ticket:
            return self.redeem_ticket(ticket, path)
        raise StreamRefusedError("invalid or missing token")

    # ---------- open streams ----------

    def reserve(self, credential: StreamCredential) -> Callable[[], None]:
        """Count one more stream for *credential*; the result gives the place back.

        Call both on the event loop.

        Raises:
            TooManyStreamsError: it already holds :attr:`max_streams`.
        """
        key = credential.token_digest
        if self._open[key] >= self.max_streams:
            logger.warning("refusing a stream: %d already open", self._open[key])
            raise TooManyStreamsError(f"over {self.max_streams} open streams for this token")
        self._open[key] += 1
        held = [key]

        def release() -> None:
            if held:
                self._open[held.pop()] -= 1

        return release

    def event_stream(
        self,
        body: AsyncIterator[str],
        credential: StreamCredential,
        release: Callable[[], None],
        headers: Mapping[str, str],
    ) -> StreamingResponse:
        """The guarded event stream of *body*, which calls *release* when it ends."""
        return _SlotResponse(self.guard(body, credential), release, headers)

    def token_revoked(self) -> None:
        """Make every open stream re-check now."""
        self._guard.wake()

    def watch_socket(
        self, websocket: WebSocket, credential: StreamCredential
    ) -> Callable[[], None]:
        """Close *websocket* (4401) once *credential* is no longer active.

        The server token without a browser session is never closed this way. Otherwise the
        socket is re-checked every ``recheck_s`` seconds, and at once on a revocation or a
        sign-out, so one that is no longer active ends within that interval.
        Returns the function that stops watching; call it when the socket is done.
        """
        if not credential.can_end():
            return lambda: None

        async def still_active() -> bool:
            return credential.is_active()

        async def close_when_inactive() -> None:
            # A revocation since the socket was opened woke nobody here: ask before
            # waiting. No await between this answer and watch() listening for wake-ups.
            if credential.is_active():
                await self._guard.watch(still_active)
            with contextlib.suppress(Exception):
                await websocket.close(code=4401)

        watcher = asyncio.ensure_future(close_when_inactive())

        def stop() -> None:
            watcher.cancel()

        return stop

    async def guard(
        self, body: AsyncIterator[str], credential: StreamCredential
    ) -> AsyncGenerator[str, None]:
        """*body*, ended as soon as *credential* is found to be inactive."""
        if not credential.can_end():
            async for chunk in body:
                yield chunk
            return

        async def still_active() -> bool:
            return credential.is_active()

        # The token was last checked at admission, and a revocation since then woke
        # nobody here: ask before the first chunk, not one interval later. No await
        # between this answer and the guard listening for wake-ups.
        if not credential.is_active():
            return

        # aclosing: closing this generator closes the guard, and its watcher, too.
        async with contextlib.aclosing(self._guard.guard(body, still_active)) as guarded:
            async for chunk in guarded:
                yield chunk
