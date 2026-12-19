"""Bounded retry policy for the NovaFabric Python client (ADR-0202 D7).

Idempotent requests (every GET) are retried on a connect failure or a listed
status. A POST is retried only when the server says that no handler saw it
(``503`` marked ``X-Nova-Admission: busy``), at most
:data:`POST_BUSY_MAX_ATTEMPTS` times. Bounded exponential backoff with full
jitter; a ``Retry-After`` header (seconds or HTTP-date) sets the wait, capped at
30 s, and a refused POST adds the jitter on top of it.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Final

_RETRY_AFTER_CAP_S = 30.0

#: Most tries of a POST the server turned away, whatever ``max_attempts`` allows.
POST_BUSY_MAX_ATTEMPTS: Final[int] = 3


@dataclass(frozen=True)
class RetryConfig:
    """Retry policy knobs (spec defaults). ``max_attempts=1`` disables retrying.

    ``jitter="full"`` (the normative default) draws the delay uniformly from
    ``[0, computed]``; ``"none"`` uses the computed delay verbatim (useful for
    deterministic tests).
    """

    max_attempts: int = 3
    backoff_base: float = 0.5
    backoff_factor: float = 2.0
    backoff_max: float = 8.0
    jitter: str = "full"
    retry_statuses: tuple[int, ...] = (429, 502, 503, 504)


def compute_backoff(config: RetryConfig, retry_index: int) -> float:
    """Delay before retry *retry_index* (0-based): capped exponential + jitter.

    The cap applies to the exponential itself: ``2.0 ** 1024`` overflows a
    float, so a long ``max_attempts`` run used to end in a bare
    ``OverflowError`` instead of waiting ``backoff_max``.
    """
    try:
        raw = config.backoff_base * config.backoff_factor**retry_index
    except OverflowError:
        raw = config.backoff_max
    delay = min(config.backoff_max, raw)
    if config.jitter == "full":
        return random.uniform(0.0, delay)
    return delay


def busy_delay(config: RetryConfig, retry_index: int, retry_after: float | None) -> float:
    """The wait before sending a refused POST again.

    ``Retry-After`` is the least the server asked for; full jitter adds to it,
    so that callers turned away together do not all come back together.
    """
    backoff = compute_backoff(config, retry_index)
    if retry_after is None:
        return backoff
    return retry_after + (backoff if config.jitter == "full" else 0.0)


def parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date).

    Returns seconds clamped to ``[0, 30]``, or ``None`` when absent/unparseable.
    The header comes from the server, so no value of it raises: an HTTP-date
    whose zone offset is out of range (``+99999999999999``) makes
    ``timedelta`` raise ``OverflowError``, which is unparseable, not a crash.
    """
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    return min(_RETRY_AFTER_CAP_S, max(0.0, seconds))


def _sleep(seconds: float) -> None:
    """Indirection point so tests can observe/skip real sleeping."""
    if seconds > 0:
        time.sleep(seconds)
