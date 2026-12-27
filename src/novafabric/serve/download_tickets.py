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
"""Short-lived, single-use download tickets for Evidence Bundle downloads.

A browser download is a navigation, and a navigation cannot carry an
``Authorization`` header. Putting the dashboard token in the download URL
leaks it into browser history, server and proxy logs (RFC 6750 §2.3, §5.3).
A ticket is the narrow substitute: minted by a header-authenticated request,
bound to one bundle id, valid for about a minute, and consumed on first use.
A ticket that leaks through history or a log is already spent or expired.

The store is in memory, per server process, and bounded. Expired tickets are
swept on every call. Each subject (the minting credential's audit fingerprint)
holds at most :data:`DEFAULT_MAX_PER_SUBJECT` tickets: minting past that drops
*that subject's* oldest ticket, so one caller minting in a loop cannot evict
anyone else's. A global cap is the backstop and drops the oldest ticket overall.

The ticket itself is never stored. It is kept, and looked up, by its SHA-256
digest: a dictionary lookup's timing can depend only on that digest, never on
how many leading characters of a guess match a real ticket.

A ticket also remembers the digest of the issued token that minted it (none for
the server token, which has no revocable record), so redemption can refuse a
ticket whose minting token has been revoked since.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

#: How long a ticket stays redeemable, in seconds.
DEFAULT_TTL_S = 60.0

#: Most tickets held at once, across all subjects (the backstop).
DEFAULT_MAX_TICKETS = 256

#: Most tickets one subject holds at once; minting past it drops that subject's oldest.
DEFAULT_MAX_PER_SUBJECT = 16

#: Longer than any ticket :meth:`DownloadTicketStore.mint` issues; refused unhashed.
_MAX_TICKET_LEN = 128


class DownloadTicketError(Exception):
    """A ticket could not be redeemed."""


class TicketInvalidError(DownloadTicketError):
    """Unknown, already used, expired, or evicted."""


class TicketBundleMismatchError(DownloadTicketError):
    """The ticket was minted for a different bundle (it is consumed anyway)."""


@dataclass(frozen=True)
class RedeemedTicket:
    """What a redeemed ticket carried."""

    subject: str
    """Audit fingerprint of the credential that minted it."""

    credential_digest: str | None
    """``token_store.digest`` of the issued token that minted it; ``None`` for the
    server token, which has no record and cannot be revoked."""

    session: str | None = None
    """The browser session that asked for it (``browser_session.session_ref``), if one did."""

    full: bool = False
    """True when the credential that minted it holds ``admin``: a ticket carries no
    scope of its own to ask at redemption."""


@dataclass(frozen=True)
class _Ticket:
    bundle_id: str
    subject: str
    credential_digest: str | None
    expires_at: float
    session: str | None = None
    full: bool = False


def _digest(ticket: str) -> bytes:
    return hashlib.sha256(ticket.encode("utf-8")).digest()


class DownloadTicketStore:
    """Bounded in-memory store of single-use download tickets.

    ``clock`` is a monotonic seconds source; tests replace it to move time.
    """

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_TTL_S,
        max_tickets: int = DEFAULT_MAX_TICKETS,
        max_per_subject: int = DEFAULT_MAX_PER_SUBJECT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        if max_tickets < 1:
            raise ValueError("max_tickets must be at least 1")
        if max_per_subject < 1:
            raise ValueError("max_per_subject must be at least 1")
        self.ttl_s = ttl_s
        self.max_tickets = max_tickets
        self.max_per_subject = max_per_subject
        self.clock = clock
        self._lock = threading.Lock()
        # Keyed by the ticket's SHA-256 digest. Insertion order is expiry order
        # (one TTL, monotonic clock), so the sweep stops at the first live ticket.
        self._tickets: OrderedDict[bytes, _Ticket] = OrderedDict()
        self._per_subject: dict[str, int] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._tickets)

    def held_by(self, subject: str) -> int:
        """How many live-or-unswept tickets *subject* holds."""
        with self._lock:
            return self._per_subject.get(subject, 0)

    def _drop(self, digest: bytes) -> _Ticket | None:
        entry = self._tickets.pop(digest, None)
        if entry is not None:
            left = self._per_subject.get(entry.subject, 0) - 1
            if left > 0:
                self._per_subject[entry.subject] = left
            else:
                self._per_subject.pop(entry.subject, None)
        return entry

    def _sweep(self, now: float) -> None:
        while self._tickets:
            digest, oldest = next(iter(self._tickets.items()))
            if oldest.expires_at > now:
                return
            self._drop(digest)

    def _drop_oldest_of(self, subject: str) -> None:
        for digest, entry in self._tickets.items():
            if entry.subject == subject:
                self._drop(digest)
                return

    def mint(
        self,
        bundle_id: str,
        subject: str,
        *,
        credential_digest: str | None = None,
        session: str | None = None,
        full: bool = False,
    ) -> str:
        """Issue a ticket for *bundle_id* on behalf of *subject* (an audit fingerprint).

        *credential_digest* names the issued token that minted it (``None`` for the
        server token); redemption re-checks that it has not been revoked. *session*
        is carried to the redeemer, which decides what an ended session means; *full*
        says whether the minting credential holds ``admin``.
        """
        ticket = secrets.token_urlsafe(32)
        digest = _digest(ticket)
        with self._lock:
            now = self.clock()
            self._sweep(now)
            while self._per_subject.get(subject, 0) >= self.max_per_subject:
                self._drop_oldest_of(subject)
            while len(self._tickets) >= self.max_tickets:
                self._drop(next(iter(self._tickets)))
            self._tickets[digest] = _Ticket(
                bundle_id=bundle_id,
                subject=subject,
                credential_digest=credential_digest,
                expires_at=now + self.ttl_s,
                session=session,
                full=full,
            )
            self._per_subject[subject] = self._per_subject.get(subject, 0) + 1
        return ticket

    def redeem(self, ticket: str, bundle_id: str) -> RedeemedTicket:
        """Consume *ticket* for *bundle_id* and return what it carried.

        The caller still checks that ``credential_digest`` names an active token.

        Raises:
            TicketInvalidError: unknown, already used, expired, or evicted.
            TicketBundleMismatchError: minted for another bundle. The ticket is
                consumed either way, so a wrong guess cannot be retried.
        """
        if not ticket or len(ticket) > _MAX_TICKET_LEN:
            raise TicketInvalidError("invalid or expired download ticket")
        with self._lock:
            now = self.clock()
            entry = self._drop(_digest(ticket))
            self._sweep(now)
        if entry is None or entry.expires_at <= now:
            raise TicketInvalidError("invalid or expired download ticket")
        if entry.bundle_id != bundle_id:
            raise TicketBundleMismatchError("download ticket was issued for another bundle")
        return RedeemedTicket(
            subject=entry.subject,
            credential_digest=entry.credential_digest,
            session=entry.session,
            full=entry.full,
        )
