"""The limit on refused dashboard sign-ins (``POST /api/session``).

Counted per source address and only for refusals, so signing in successfully never
uses it up. Also bounds what an unauthenticated caller can append to the audit log.
Everything is held in memory, with a fixed bound, and a restart forgets it.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from ipaddress import IPv6Address, IPv6Network, ip_address
from typing import Final

logger = logging.getLogger(__name__)

#: Refused sign-ins one source may make in :data:`REFUSAL_WINDOW_S`.
REFUSAL_LIMIT: Final = 10
REFUSAL_WINDOW_S: Final = 60.0
#: Sources remembered at once; past it, the one longest unheard from is forgotten.
MAX_SOURCES: Final = 1024
#: Refused sign-ins written to the audit log in one window, from all sources together.
#: The log is append-only and not rotated, and these callers have no credential.
MAX_REFUSAL_RECORDS: Final = 100
#: The same for refused requests of another origin. They present no credential, so they
#: have a budget of their own and cannot keep refused credentials out of the log.
MAX_FOREIGN_REFUSAL_RECORDS: Final = 20
_SOURCE_CHARS: Final = 64


def source_of(host: str | None) -> str:
    """The key a request from *host* is counted under.

    Every loopback address is one source: a local user can connect from any of
    127.0.0.0/8 and would otherwise get a new limit with each. An IPv6 host commonly
    holds a whole /64, so that network is one source. *host* is
    the address the server itself takes the request to come from: ``X-Forwarded-For``
    changes it only for a proxy named in ``FORWARDED_ALLOW_IPS``.
    """
    if not host:
        return "unknown"
    try:
        address = ip_address(host)
    except ValueError:
        return host[:_SOURCE_CHARS]
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback:
        return "loopback"
    if isinstance(address, IPv6Address):
        return str(IPv6Network((address.packed[:8] + bytes(8), 64)))
    return str(address)


class RefusalWindow:
    """At most *limit* events for one key in any *window_s*, for at most *max_keys* keys."""

    def __init__(
        self,
        limit: int,
        window_s: float,
        *,
        max_keys: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self.max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        # Ordered by last use, oldest first.
        self._times: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._times)

    def _current(self, key: str, now: float) -> deque[float] | None:
        """The events of *key* still in the window; call with the lock held."""
        times = self._times.get(key)
        if times is None:
            return None
        while times and now - times[0] >= self.window_s:
            times.popleft()
        if not times:
            del self._times[key]
            return None
        return times

    def take(self, key: str) -> bool:
        """Count one event for *key*; False, and nothing counted, when it has none left."""
        with self._lock:
            now = self._clock()
            times = self._current(key, now)
            if times is None:
                times = self._times[key] = deque()
                while len(self._times) > self.max_keys:
                    self._times.popitem(last=False)
            self._times.move_to_end(key)
            if len(times) >= self.limit:
                return False
            times.append(now)
            return True

    def retry_after(self, key: str) -> int:
        """Whole seconds until *key* has an event left; 0 when it has one now."""
        with self._lock:
            now = self._clock()
            times = self._current(key, now)
            if times is None or len(times) < self.limit:
                return 0
            return max(1, math.ceil(times[0] + self.window_s - now))


class SignInGuard:
    """One app's sign-in limit, and which refusals go to the audit log."""

    def __init__(self, clock: Callable[[], float]) -> None:
        def window(limit: int, max_keys: int = MAX_SOURCES) -> RefusalWindow:
            return RefusalWindow(limit, REFUSAL_WINDOW_S, max_keys=max_keys, clock=clock)

        self._refused = window(REFUSAL_LIMIT)
        # Requests of another origin try no credential, so they use up no sign-in: a
        # web page could otherwise lock out the person whose browser it runs in.
        self._foreign = window(REFUSAL_LIMIT)
        self._over_limit = window(1)
        self._records = window(MAX_REFUSAL_RECORDS, 1)
        self._records_full = window(1, 1)
        self._foreign_records = window(MAX_FOREIGN_REFUSAL_RECORDS, 1)
        self._foreign_records_full = window(1, 1)

    def retry_after(self, source: str) -> int:
        """0, or for how many seconds *source* gets no further attempt."""
        return self._refused.retry_after(source)

    def refused(self, source: str) -> bool:
        """Count a refused credential; True when it is to be recorded."""
        self._refused.take(source)
        return self._may_record()

    def refused_over_limit(self, source: str) -> bool:
        """For a 429: True for the first one of a window, which is to be recorded."""
        return self._over_limit.take(source) and self._may_record()

    def refused_foreign(self, source: str) -> bool:
        """For a request of another origin: True while it is to be recorded."""
        if not self._foreign.take(source):
            return False
        if self._foreign_records.take(""):
            return True
        if self._foreign_records_full.take(""):
            _warn_full(MAX_FOREIGN_REFUSAL_RECORDS, "sign-in requests of another origin")
        return False

    def _may_record(self) -> bool:
        if self._records.take(""):
            return True
        if self._records_full.take(""):
            _warn_full(MAX_REFUSAL_RECORDS, "refused sign-ins")
        return False


def _warn_full(limit: int, what: str) -> None:
    logger.warning(
        "more than %d %s within %d s: further ones are not written to the dashboard "
        "audit log until the window has passed",
        limit,
        what,
        int(REFUSAL_WINDOW_S),
    )
