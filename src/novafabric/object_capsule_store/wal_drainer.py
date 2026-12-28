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
"""Opt-in background drainer for the deferred-signing WAL (experimental).

A capsule uploaded while NovaSeal was unavailable is parked in the local WAL
with ``PENDING_SIGNATURE`` and stays invisible to ``list_capsules()`` until a
drain signs it and appends its chain commit. ``ObjectCapsuleStore.drain_wal()``
does that work, but only when someone calls it. :class:`WalDrainer` calls it
periodically on one daemon thread.

Nothing starts a drainer automatically: the store is a library and no
NovaFabric process constructs one, so whoever builds the store starts the
drainer (``ObjectCapsuleStore.start_wal_drainer()``).

Bounds:

- each tick drains at most ``max_per_tick`` WAL rows, and stops at the first
  ``NovaSealUnavailable``, or after two rows in a row for which the store gave
  no answer (the remaining rows would fail the same way), or at a failed WAL
  write; ticks work in rounds over the rows waiting when a round began, so new
  rows cannot keep the drain from coming back to the oldest;
- after a tick in which rows were tried and none drained, or the drain itself
  raised, the wait before the next tick grows exponentially, with jitter, up to
  ``max_backoff_s``; a tick that drains a row, or finds nothing pending, resets
  it to ``interval_s``;
- the first tick runs at once, so a store opened over a WAL with pending rows
  gets one bounded drain attempt without the constructor waiting on NovaSeal;
- ``stop()`` wakes the thread at once; a tick in progress finishes the row it
  is on and then returns.

:func:`register_wal_signature_gauges` exposes the WAL backlog and the
dead-lettered rows as three Prometheus gauges, sampled at scrape time, on a
registry the caller owns.
"""

from __future__ import annotations

import logging
import math
import random
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, NamedTuple, Protocol

if TYPE_CHECKING:
    from prometheus_client import CollectorRegistry

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 30.0
DEFAULT_MAX_PER_TICK = 100
DEFAULT_MAX_BACKOFF_S = 600.0
DEFAULT_STOP_TIMEOUT_S = 5.0

# 2**32 x any sane interval is far beyond any cap; stop counting there.
_MAX_FAILURE_EXPONENT = 32

PENDING_SIGNATURES_METRIC = "nova_object_store_pending_signatures"
OLDEST_PENDING_METRIC = "nova_object_store_oldest_pending_signature_seconds"
DEAD_LETTERED_METRIC = "nova_object_store_dead_lettered_signatures"


class DrainResult(NamedTuple):
    """Outcome of one bounded drain pass."""

    attempted: int  # WAL rows a signature was tried for
    drained: int  # rows signed, chain-committed and marked drained


class _PendingSource(Protocol):
    def pending_signature_count(self) -> int: ...

    def oldest_pending_age_s(self) -> float | None: ...

    def dead_lettered_count(self) -> int: ...


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def backoff_delay(
    failures: int,
    *,
    interval_s: float,
    max_backoff_s: float,
    rng: random.Random,
) -> float:
    """Seconds to wait before the next tick after *failures* failed ticks in a row.

    No failure: exactly *interval_s*. Otherwise a uniform draw between
    *interval_s* and ``min(max_backoff_s, interval_s * 2**failures)``: jittered
    so that many stores recovering together do not hit NovaSeal in step, and
    never sooner than the normal interval.
    """
    if failures <= 0:
        return interval_s
    exponent = min(failures, _MAX_FAILURE_EXPONENT)
    ceiling = min(max_backoff_s, interval_s * (2**exponent))
    return rng.uniform(interval_s, ceiling)


class WalDrainer:
    """Run a bounded WAL drain periodically on one daemon thread.

    Built by ``ObjectCapsuleStore.start_wal_drainer()``; use that rather than
    constructing one directly.

    Args:
        drain_batch:   Called once per tick with ``(max_per_tick, should_stop)``;
                       drains at most that many rows and returns a
                       :class:`DrainResult`.
        interval_s:    Wait between ticks when nothing is failing (> 0).
        max_per_tick:  Most WAL rows one tick may try (>= 1).
        max_backoff_s: Longest wait after repeated failures (>= *interval_s*).
        rng:           Source of jitter (tests pass a seeded one).

    Raises:
        ValueError: on an out-of-range argument.
    """

    def __init__(
        self,
        drain_batch: Callable[[int, Callable[[], bool]], DrainResult],
        *,
        interval_s: float = DEFAULT_INTERVAL_S,
        max_per_tick: int = DEFAULT_MAX_PER_TICK,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        rng: random.Random | None = None,
    ) -> None:
        if not _is_finite_number(interval_s) or interval_s <= 0:
            raise ValueError(f"interval_s must be a finite number > 0, got {interval_s!r}")
        if isinstance(max_per_tick, bool) or not isinstance(max_per_tick, int) or max_per_tick < 1:
            raise ValueError(f"max_per_tick must be an int >= 1, got {max_per_tick!r}")
        if not _is_finite_number(max_backoff_s) or max_backoff_s < interval_s:
            raise ValueError(
                f"max_backoff_s must be a finite number >= interval_s ({interval_s!r}), "
                f"got {max_backoff_s!r}"
            )
        self._drain_batch = drain_batch
        self._interval_s = float(interval_s)
        self._max_per_tick = max_per_tick
        self._max_backoff_s = float(max_backoff_s)
        self._rng = rng if rng is not None else random.Random()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._consecutive_failures = 0
        self._last_wait_s = self._interval_s

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """True while the drainer thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def consecutive_failures(self) -> int:
        """Failed ticks in a row (resets on a tick that drains or finds nothing)."""
        return self._consecutive_failures

    @property
    def last_wait_s(self) -> float:
        """The wait chosen after the most recent tick."""
        return self._last_wait_s

    @property
    def max_per_tick(self) -> int:
        return self._max_per_tick

    # ------------------------------------------------------------------
    # One tick (also callable directly, without the thread)
    # ------------------------------------------------------------------

    def tick(self) -> float:
        """Run one bounded drain and return the seconds to wait before the next one.

        Never raises: a drain that raises counts as a failed tick and is logged.
        """
        try:
            result = self._drain_batch(self._max_per_tick, self._stop_event.is_set)
        except Exception as exc:  # noqa: BLE001 — the loop must outlive any one failure
            log.error(
                "WAL drainer: drain pass failed (%s: %s)", type(exc).__name__, exc
            )
            failed = True
        else:
            failed = result.attempted > 0 and result.drained == 0
            if result.drained:
                log.info(
                    "WAL drainer: drained %d of %d tried", result.drained, result.attempted
                )

        if failed:
            self._consecutive_failures = min(
                self._consecutive_failures + 1, _MAX_FAILURE_EXPONENT
            )
        else:
            self._consecutive_failures = 0
        self._last_wait_s = backoff_delay(
            self._consecutive_failures,
            interval_s=self._interval_s,
            max_backoff_s=self._max_backoff_s,
            rng=self._rng,
        )
        if failed:
            log.warning(
                "WAL drainer: %d failed tick(s) in a row; next attempt in %.1fs",
                self._consecutive_failures, self._last_wait_s,
            )
        return self._last_wait_s

    # ------------------------------------------------------------------
    # Thread lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the daemon thread; its first tick runs at once.

        Raises:
            RuntimeError: if this drainer's thread is already running, or was
                          stopped (a stopped drainer is not restarted; start a
                          new one through the store).
        """
        if self._thread is not None:
            raise RuntimeError("this WalDrainer was already started; start a new one")
        self._thread = threading.Thread(
            target=self._run, name="nova-ocs-wal-drainer", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            wait_s = self.tick()
            if self._stop_event.wait(wait_s):
                break
        log.debug("WAL drainer: stopped")

    def stop(self, timeout: float = DEFAULT_STOP_TIMEOUT_S) -> bool:
        """Ask the thread to stop and wait up to *timeout* seconds for it.

        Returns:
            True when the thread has exited (or never started); False if a
            tick in progress is still running after *timeout*.
        """
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        stopped = not thread.is_alive()
        if not stopped:
            log.warning("WAL drainer: still finishing a tick after %.1fs", timeout)
        return stopped


# ---------------------------------------------------------------------------
# Prometheus gauges (optional; prometheus-client ships in the [server] extra)
# ---------------------------------------------------------------------------


def _sample(fn: Callable[[], float]) -> float:
    # A scrape must never fail, and an unreadable WAL must never read as
    # "nothing pending": report NaN instead of 0.
    try:
        return fn()
    except Exception:  # noqa: BLE001
        log.debug("WAL gauge sampling failed", exc_info=True)
        return math.nan


def register_wal_signature_gauges(store: _PendingSource, registry: CollectorRegistry) -> None:
    """Register the WAL backlog gauges for *store* on *registry*.

    ``nova_object_store_pending_signatures`` (rows waiting for a signature) and
    ``nova_object_store_oldest_pending_signature_seconds`` (age of the oldest,
    0 when none) and ``nova_object_store_dead_lettered_signatures`` (rows that are
    no longer retried) are read from the WAL at scrape time. A WAL that cannot be
    read reports NaN, never 0. Pass a dedicated registry, not the
    prometheus-client global one; registering twice on one registry raises
    prometheus-client's duplicate-timeseries ``ValueError``.

    Raises:
        ImportError: if prometheus-client is not installed
                     (``pip install 'novafabric[server]'``).
    """
    from prometheus_client import Gauge  # noqa: PLC0415 — optional dependency

    pending = Gauge(
        PENDING_SIGNATURES_METRIC,
        "Capsules uploaded while NovaSeal was unavailable and still waiting in the "
        "local WAL for a signature (PENDING_SIGNATURE). NaN when the WAL cannot be read.",
        registry=registry,
    )
    pending.set_function(lambda: _sample(lambda: float(store.pending_signature_count())))

    oldest = Gauge(
        OLDEST_PENDING_METRIC,
        "Age in seconds of the oldest capsule waiting in the local WAL for a "
        "signature; 0 when none is waiting, NaN when the WAL cannot be read.",
        registry=registry,
    )
    oldest.set_function(lambda: _sample(lambda: store.oldest_pending_age_s() or 0.0))

    dead = Gauge(
        DEAD_LETTERED_METRIC,
        "Capsules whose WAL row was dead-lettered: uploaded, never committed and not "
        "retried until requeued. NaN when the WAL cannot be read.",
        registry=registry,
    )
    dead.set_function(lambda: _sample(lambda: float(store.dead_lettered_count())))


def age_seconds(uploaded_at_iso: str, now: datetime | None = None) -> float:
    """Seconds between an ISO-8601 timestamp and *now* (UTC), never negative.

    A naive timestamp is read as UTC, the zone ``LocalWal`` writes.
    """
    then = datetime.fromisoformat(uploaded_at_iso)
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    current = now if now is not None else datetime.now(tz=timezone.utc)
    return max(0.0, (current - then).total_seconds())
