"""Browser sessions for ``nova serve``: a cookie instead of a token in the page link.

The link ``nova serve`` prints carries a **link ticket**: single use, valid for a
few minutes. The page exchanges it (``POST /api/session``) for a session cookie
that is HttpOnly, SameSite=Strict and short-lived, and removes it from the address
bar. A request that carries the cookie is then read as if it had sent the
session's token in ``Authorization: Bearer``, so scopes, audit and revocation are
the ones that token already has.

The cookie alone opens nothing. Cookies are not separated by port, so another
service on the same host receives it and could send it back. The exchange
therefore also returns a random **page key** in the response body, which the page
keeps in its own origin's storage (which another port cannot read) and sends as
``X-Nova-Session``. A cookie counts only with its session's key, and only on a
request from a page of this server: ``Sec-Fetch-Site: same-origin`` or, without
fetch metadata, an ``Origin`` that matches ``Host``. A request with neither header
(a client that is not a browser, or a page's plain-HTTP ``GET``) rests on the page
key alone. A request with an ``Authorization`` header ignores the cookie.

Sessions live in the server process, bounded. One ends after :data:`SESSION_IDLE_TTL_S`
without a request, after :data:`SESSION_TTL_S` in any case, when the server restarts,
or when ``nova serve --end-sessions`` ends them all. A link stands for the server
token, or, when it was made with ``--scope``, for an issued token of that scope
(:mod:`novafabric.serve.link_files`).

Signing out and ``--end-sessions`` also end the live streams that session opened, and
signing out revokes the topology-viewer tokens it asked for (``--end-sessions`` revokes
every such token). The time limits do neither: an open stream is not a request, so a page
left on screen would lose it. Signing in again with the page key goes on with what the old
sign-in left open, or, with another token, ends it. Without the key the server cannot tell
that it is the same browser, and leaves it.

The dashboard audit log takes ``session.sign_in``, ``session.sign_out`` and
``session.refused``, without anything that was presented. Refused sign-ins are limited
per source address (:mod:`novafabric.serve.sign_in_limit`). A record that cannot be
written stops neither: the server's log says it was lost.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Receive, Scope, Send

from novafabric.serve import audit, token_store
from novafabric.serve.auth import token_fingerprint, token_matches
from novafabric.serve.authz import ANONYMOUS_SUBJECT
from novafabric.serve.body_limits import BodyLimitMiddleware
from novafabric.serve.download_tickets import DownloadTicketError, DownloadTicketStore
from novafabric.serve.link_files import (
    LINK_TICKET_TTL_S,
    read_end_mark,
    scoped_token,
    take_link,
)
from novafabric.serve.mutation_audit import write_record
from novafabric.serve.sign_in_limit import SignInGuard

logger = logging.getLogger(__name__)

#: The header carrying the session's page key (any value when opening a session).
SESSION_HEADER: Final = "x-nova-session"
#: The route that opens and ends a session; it reads the cookie itself.
SESSION_PATH: Final = "/api/session"
#: ASGI scope key naming the session whose cookie authorised a request
#: (:func:`session_ref`); only :class:`SessionCookieMiddleware` sets it.
SESSION_SCOPE_KEY: Final = "novafabric.browser_session"
#: The session route is public, so its body (one ticket) is held small.
SESSION_BODY_LIMIT: Final = 4096
#: Absolute life of a session; it is not extended by use.
SESSION_TTL_S: Final = 8 * 3600.0
#: How long a session lasts without a request.
SESSION_IDLE_TTL_S: Final = 30 * 60.0
MAX_SESSIONS: Final = 256
#: Most sessions one credential holds; opening past it drops that credential's oldest.
MAX_SESSIONS_PER_SUBJECT: Final = 32

#: The ticket store's "bundle id" and "subject" slots for link tickets.
_LINK_KEY: Final = "dashboard-link"


class SessionRefusedError(Exception):
    """The ticket or token presented does not open a session."""


@dataclass(eq=False)
class _SignIn:
    """What a session leaves open: its streams hold this, also once it has timed out."""

    #: The audit fingerprint of the token the session stood for.
    subject: str
    #: That token's digest: signing in with it again goes on with this one.
    token_digest: bytes = field(repr=False)
    #: True after a sign-out or ``--end-sessions``, never by a time limit.
    ended: bool = False
    #: Digest of each viewer token the session asked for, and when that token expires.
    viewer_tokens: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class _Session:
    token: str = field(repr=False)
    page_key: str = field(repr=False)
    subject: str
    expires_at: float
    used_at: float
    sign_in: _SignIn


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def session_ref(page_key: str) -> str:
    """A name for the session holding *page_key*, safe to keep beside what it made.

    The key, not the cookie value: signing in again from the same browser replaces the
    cookie and keeps the key, so what its other tabs hold stays good.
    """
    return hashlib.sha256(page_key.encode("utf-8", "surrogatepass")).hexdigest()


def cookie_name(headers: Mapping[str, str]) -> str:
    """The session cookie's name for the port this request reached.

    Cookies are not separated by port, so two servers on one host would otherwise
    overwrite each other's.
    """
    try:
        port = urlsplit("//" + headers.get("host", "")).port
    except ValueError:
        port = None
    return f"nova_session_{port}" if port else "nova_session"


def session_cookie(headers: Mapping[str, str]) -> str | None:
    """The session id in the request's ``Cookie`` header, if any."""
    raw = headers.get("cookie")
    if not raw:
        return None
    return cookie_parser(raw).get(cookie_name(headers)) or None


def from_own_page(headers: Mapping[str, str]) -> bool:
    """True when the request shows it was made by a page of this server.

    It needs the session header, which another origin cannot set without a
    preflight, and no sign of another origin. A client that is not a browser can
    forge all of it: for the cookie, the page key is what it cannot forge.
    """
    if headers.get(SESSION_HEADER) is None:
        return False
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    origin = headers.get("origin")
    if origin is None:  # not a browser's cross-origin request: those send Origin
        return True
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:  # e.g. an unclosed IPv6 bracket
        return False
    return netloc.lower() == headers.get("host", "").lower()


class BrowserSessions:
    """Link tickets and cookie sessions for one app.

    ``clock`` is a monotonic seconds source; tests replace it to move time.
    ``link_dir`` is where ``nova serve --new-link`` leaves its tickets
    (``link_files``); without it only this process's own tickets work.
    """

    def __init__(
        self,
        server_token: str,
        *,
        max_sessions: int = MAX_SESSIONS,
        clock: Callable[[], float] = time.monotonic,
        link_dir: Path | None = None,
    ) -> None:
        self._server_token = server_token
        self._link_dir = link_dir
        self.max_sessions = max_sessions
        self.clock = clock
        #: The limit on refused sign-ins, on the same clock.
        self.sign_in_guard = SignInGuard(lambda: self.clock())
        #: Called when a sign-in was ended here, for the open streams to re-check at once.
        self.on_sign_out: Callable[[], None] = lambda: None
        self._links = self._new_links()
        self._lock = threading.Lock()
        # Keyed by the session id's digest. Insertion order is opening order.
        self._sessions: OrderedDict[bytes, _Session] = OrderedDict()
        # By session_ref(). An entry lasts as long as something holds its sign-in: its
        # session, a stream it opened, or _holding_tokens.
        self._sign_ins: WeakValueDictionary[str, _SignIn] = WeakValueDictionary()
        # Sign-ins with an unexpired viewer token, so that signing out still revokes it
        # after the session reached its time limit or newer ones pushed it out.
        self._holding_tokens: set[_SignIn] = set()
        # What --end-sessions last wrote; an older mark ends nothing here.
        self._end_mark = read_end_mark(link_dir) if link_dir else b""

    def _new_links(self) -> DownloadTicketStore:
        return DownloadTicketStore(ttl_s=LINK_TICKET_TTL_S, clock=lambda: self.clock())

    def _follow_end(self) -> bool:
        """Apply ``nova serve --end-sessions``; call with the lock held.

        False when the mark cannot be read: nothing is then honoured.
        """
        if self._link_dir is None:
            return True
        mark = read_end_mark(self._link_dir)
        if mark is None:
            return False
        if mark != self._end_mark:
            for sign_in in list(self._sign_ins.values()):
                sign_in.ended = True
            self._sessions.clear()
            self._links = self._new_links()
            self._end_mark = mark
        return True

    # ---------- link tickets ----------

    def mint_link_ticket(self) -> str:
        """A single-use ticket for one printed or opened link (server token)."""
        with self._lock:
            self._follow_end()  # first, so that an earlier end does not void this one
            return self._links.mint(_LINK_KEY, _LINK_KEY)

    def redeem_link_ticket(self, ticket: str) -> str:
        """Consume *ticket* and return the token its session stands for.

        That is the server token, except for a link made with ``--scope``.

        Raises:
            SessionRefusedError: unknown, already used, expired or ended.
        """
        with self._lock:
            followed = self._follow_end()
            links = self._links
        if followed:
            try:
                links.redeem(ticket, _LINK_KEY)
                return self._server_token
            except DownloadTicketError:
                pass
            if self._link_dir is not None:
                if take_link(self._link_dir, ticket):
                    return self._server_token
                if take_link(self._link_dir, ticket, scoped=True):
                    # open() refuses it unless that token is still active.
                    return scoped_token(self._server_token, ticket)
        raise SessionRefusedError("the link ticket is used, expired or unknown")

    # ---------- sessions ----------

    def open(self, token: str, *, page_key: str = "", method: str = "token") -> tuple[str, str]:
        """A new session standing for *token*: ``(cookie value, page key)``.

        *page_key* names the sign-in the page already had, whose session may have timed
        out. With the same token that one goes on under its key, so that other tabs of
        that browser stay signed in; with another token it is ended as by :meth:`end`.
        Its cookie alone does neither, so a replayed one cannot end it. Call it on the
        event loop of the streams. *method* says for the audit record what was
        presented: ``link`` or ``token``.

        Raises:
            SessionRefusedError: neither the server token nor an active issued one.
        """
        if token_matches(token, self._server_token):
            subject = token_fingerprint(self._server_token)
        else:
            record = token_store.find_active(token)
            if record is None:
                raise SessionRefusedError("invalid token")
            subject = str(record.get("fingerprint", ""))
        session_id = secrets.token_urlsafe(32)
        with self._lock:
            if not self._follow_end():
                raise SessionRefusedError("sessions cannot be checked on this server")
            now = self.clock()
            self._sweep(now)
            old = self._sign_ins.get(session_ref(page_key))
            if old is not None and old.ended:
                old = None
            if old is not None:
                self._forget(old)
            if old is not None and hmac.compare_digest(old.token_digest, _digest(token)):
                sign_in, old = old, None
            else:
                page_key = secrets.token_urlsafe(32)
                sign_in = _SignIn(subject, _digest(token))
                self._sign_ins[session_ref(page_key)] = sign_in
                if old is not None:
                    old.ended = True
            mine = [k for k, s in self._sessions.items() if s.subject == subject]
            for key in mine[: max(0, len(mine) - MAX_SESSIONS_PER_SUBJECT + 1)]:
                del self._sessions[key]
            while len(self._sessions) >= self.max_sessions:
                self._sessions.popitem(last=False)
            self._sessions[_digest(session_id)] = _Session(
                token, page_key, subject, now + SESSION_TTL_S, now, sign_in
            )
        if old is not None:
            self._close(old)
        write_record(
            action="session.sign_in",
            args={"method": method},
            cli_equivalent="",
            actor_token_fp=subject,
        )
        return session_id, page_key

    def token_for(self, session_id: str, page_key: str) -> str | None:
        """The token behind a live session, if *page_key* is that session's.

        Counts as use of the session. The caller still checks the token.
        """
        with self._lock:
            if not self._follow_end():
                return None
            now = self.clock()
            self._sweep(now)
            digest = _digest(session_id)
            session = self._sessions.get(digest)
            if session is None or not token_matches(page_key, session.page_key):
                return None
            self._sessions[digest] = replace(session, used_at=now)
        return session.token

    def is_live(self, ref: str) -> bool:
        """True while the session *ref* names has not ended. Not a use of it."""
        with self._lock:
            return self._live(ref) is not None

    def _live(self, ref: str) -> _SignIn | None:
        """The sign-in of the live session *ref* names; call with the lock held."""
        if not self._follow_end():
            return None
        self._sweep(self.clock())
        return next(
            (s.sign_in for s in self._sessions.values() if session_ref(s.page_key) == ref), None
        )

    def watch(self, ref: str) -> Callable[[], bool] | None:
        """For a stream the live session *ref* opens: a function that says if it may go on.

        It answers False once that session was signed out or ended by ``--end-sessions``,
        and while the end mark cannot be read; a time limit does not change it. ``None``
        when there is no such session now.
        """
        with self._lock:
            sign_in = self._live(ref)
        if sign_in is None:
            return None

        def may_go_on() -> bool:
            with self._lock:
                return self._follow_end() and not sign_in.ended

        return may_go_on

    def add_viewer_token(self, ref: str, token_digest: str, ttl_s: float) -> bool:
        """Note a viewer token session *ref* asked for, so that signing out revokes it.

        False when that session has ended: the caller then revokes the token.
        """
        with self._lock:
            sign_in = self._live(ref)
            if sign_in is None:
                return False
            now = self.clock()
            sign_in.viewer_tokens = {
                held: ends for held, ends in sign_in.viewer_tokens.items() if ends > now
            }
            sign_in.viewer_tokens[token_digest] = now + ttl_s
            self._holding_tokens.add(sign_in)
        return True

    def end(self, session_id: str, page_key: str) -> bool:
        """Sign out: forget a session, end its streams and revoke its viewer tokens.

        *page_key* alone decides which, whatever session the cookie *session_id* is of by
        now, and what a timed-out one left open ends too. Call it on the event loop of the
        streams. False when the key ends nothing and *session_id* is still live.
        """
        with self._lock:
            self._sweep(self.clock())
            sign_in = self._sign_ins.get(session_ref(page_key))
            if sign_in is None or sign_in.ended:
                return _digest(session_id) not in self._sessions
            self._forget(sign_in)
            sign_in.ended = True
        self._close(sign_in)
        return True

    def has(self, session_id: str) -> bool:
        """True while the cookie value *session_id* is that of a session. Not a use of it."""
        with self._lock:
            self._sweep(self.clock())
            return _digest(session_id) in self._sessions

    def _forget(self, sign_in: _SignIn) -> None:
        """Drop the session of *sign_in*, if it is live; call with the lock held."""
        for key in [k for k, s in self._sessions.items() if s.sign_in is sign_in]:
            del self._sessions[key]

    def _close(self, sign_in: _SignIn) -> None:
        """End what an ended *sign_in* left open, and record the sign-out; no lock held."""
        _revoke_viewer_tokens(sign_in)
        self.on_sign_out()
        write_record(
            action="session.sign_out",
            args={},
            cli_equivalent="",
            actor_token_fp=sign_in.subject,
        )

    def _sweep(self, now: float) -> None:
        ended = [
            key
            for key, session in self._sessions.items()
            if now >= session.expires_at or now - session.used_at >= SESSION_IDLE_TTL_S
        ]
        for key in ended:
            del self._sessions[key]
        self._holding_tokens = {
            sign_in
            for sign_in in self._holding_tokens
            if not sign_in.ended and any(ends > now for ends in sign_in.viewer_tokens.values())
        }


def record_refused_sign_in(method: str, reason: str) -> None:
    """Record one refusal. *reason* is a fixed text, never what was presented."""
    write_record(
        action="session.refused",
        args={"method": method},
        cli_equivalent="",
        actor_token_fp=ANONYMOUS_SUBJECT,
        result="denied",
        error=reason,
    )


def _revoke_viewer_tokens(sign_in: _SignIn) -> None:
    """Revoke and audit each. A failure is logged: the session itself has ended."""
    for token_digest in sign_in.viewer_tokens:
        args: dict[str, str] = {}
        try:
            record = token_store.find_by_digest(token_digest)
            if record is None:
                continue
            args["fingerprint"] = record["fingerprint"]
            if not token_store.revoke_digest(token_digest):
                continue
            audit.append(
                action="revoke_topology_credential",
                args=args,
                cli_equivalent="",
                actor_token_fp=sign_in.subject,
            )
        except (OSError, UnicodeError) as exc:
            logger.warning(
                "a sign-in was ended, but revoking a token of a topology viewer, or recording it, "
                "failed (token id %s); the token expires within 15 minutes",
                args.get("fingerprint", "not read"),
                exc_info=True,
            )
            _record_failed_revocation(args, sign_in.subject, type(exc).__name__)


def _record_failed_revocation(args: dict[str, str], subject: str, reason: str) -> None:
    try:
        audit.append(
            action="revoke_topology_credential",
            args=args,
            cli_equivalent="",
            actor_token_fp=subject,
            result="error",
            error=reason,
        )
    except (OSError, UnicodeError):
        logger.warning("a failed revocation could not be recorded either")


class SessionCookieMiddleware:
    """Give a same-origin cookie request the ``Authorization`` header of its session.

    Every check downstream (scopes, ``verify_token``, tickets, audit) then applies
    unchanged. HTTP only: the live streams use their own tickets.
    """

    def __init__(self, app: ASGIApp, *, sessions: BrowserSessions) -> None:
        self.app = app
        self.sessions = sessions

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            # endswith: a root_path prefix must not let a cookie renew its own session.
            if scope.get("path", "").rstrip("/").endswith(SESSION_PATH):
                bounded = BodyLimitMiddleware(self.app, limit=SESSION_BODY_LIMIT)
                await bounded(scope, receive, send)
                return
            headers = Headers(scope=scope)
            if headers.get("authorization") is None and from_own_page(headers):
                session_id = session_cookie(headers)
                page_key = headers[SESSION_HEADER]
                token = self.sessions.token_for(session_id, page_key) if session_id else None
                if token is not None:
                    scope[SESSION_SCOPE_KEY] = session_ref(page_key)
                    # In place: outer middleware reads what routing adds to this scope.
                    scope["headers"] = [
                        *scope["headers"],
                        (b"authorization", f"Bearer {token}".encode("latin-1", "replace")),
                    ]
        await self.app(scope, receive, send)
