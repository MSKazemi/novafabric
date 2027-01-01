"""Webhook delivery dispatcher (ADR-0205 D4/D5, experimental).

One in-process dispatcher per server app: a **bounded** ``queue.Queue`` fed by
non-blocking :meth:`WebhookDispatcher.enqueue_event` calls from server-side
event sources, drained by a single daemon worker thread that matches events
against enabled subscriptions and writes delivery rows. Up to
``DispatchConfig.senders`` short-lived daemon threads, never two for one
webhook, sign the exact body bytes (Stripe-style ``t=...,v1=...``) and POST them
via the existing ADR-0137 :class:`~novafabric.events.sinks.WebhookSink` (one POST
per scheduled attempt; the sink's in-call retry loop is disabled so the log's
attempt count stays meaningful).

Hard invariants, inherited from ADR-0137 D4:

- ``enqueue_event`` never blocks and never raises into the request path; on a
  full queue the event is dropped **with** a hash-chained
  ``webhook.queue.overflow`` audit entry (at most one per bounded window) and
  a counter — never silently, never blocking.
- A delivery-log write that fails (a locked database) is retried a few times
  and never cancels a scheduled retry; an event that cannot be logged for one
  webhook still goes to the others, and the loss is audited.
- A webhook disabled after an event was queued gets no further POSTs; its open
  rows end ``failed`` and can be redelivered once it is enabled again.
- Scheduled retries live in dispatcher memory (P1 restart semantics) and are not
  auto-resumed on startup. A shutdown ends ``failed`` the rows waiting and the
  ones being sent, so they can be redelivered; a row a killed process left
  ``pending``/``retrying`` can be once it is :data:`STALE_AFTER_S` overdue.
- One slow endpoint holds one sender; the other webhooks' deliveries go on.
- Each webhook has at most ``queue_max`` deliveries waiting for their first
  attempt and ``queue_max`` for a retry. Past that its row ends ``failed``
  instead of growing the dispatcher's memory, and other webhooks are unaffected.

The 5-attempt backoff schedule (``0s/30s/2m/10m/1h``) is spec-normative in
shape; only the total attempt count is configurable (1-10). The schedule is
injectable for tests.
"""

from __future__ import annotations

import heapq
import itertools
import json
import logging
import queue
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from novafabric._stored_record import StoredRecordError
from novafabric.events.hygiene import sanitize_record
from novafabric.events.model import LifecycleEvent
from novafabric.events.sinks import MAX_ERROR_CHARS, DeliveryResult, WebhookSink
from novafabric.serve import audit as serve_audit
from novafabric.server import webhooks as store
from novafabric.trust.novaseal.signing_backend import KeyWrappingBackend

logger = logging.getLogger(__name__)

#: Spec-normative backoff offsets from enqueue (seconds): 0s/30s/2m/10m/1h.
DEFAULT_SCHEDULE_S: tuple[float, ...] = (0.0, 30.0, 120.0, 600.0, 3600.0)

#: Tries (and the pause between them) for one delivery-log read or write.
STORE_TRIES = 3
STORE_RETRY_PAUSE_S = 0.1

#: An open row this far past its due time belongs to no running chain.
STALE_AFTER_S = 3600.0

#: At most one overflow audit entry per this window (seconds).
OVERFLOW_AUDIT_WINDOW_S = 60.0

_HEADER_SIGNATURE = "X-NovaFabric-Signature"
_HEADER_HOOK_ID = "X-NovaFabric-Webhook-Id"
_HEADER_DELIVERY_ID = "X-NovaFabric-Delivery-Id"
_HEADER_EVENT_ID = "X-NovaFabric-Event-Id"
_HEADER_EVENT_TYPE = "X-NovaFabric-Event-Type"


@dataclass(frozen=True)
class DispatchConfig:
    """Resolved dispatcher configuration (``server.webhooks.*``)."""

    queue_max: int = 1000
    max_attempts: int = 5
    timeout_s: float = 5.0
    retention_days: int = store.DEFAULT_RETENTION_DAYS
    retention_rows: int = store.DEFAULT_RETENTION_ROWS
    # Injectable for tests; the geometric shape is otherwise fixed (spec).
    schedule_s: tuple[float, ...] = DEFAULT_SCHEDULE_S
    overflow_audit_window_s: float = OVERFLOW_AUDIT_WINDOW_S
    #: POSTs running at once, each to a different webhook.
    senders: int = 4
    # ADR-0192 dedup discipline for ops.* events (bounded map).
    dedup_window_s: float = 300.0
    dedup_max_entries: int = 10_000
    # server.webhooks.allow_insecure_url / allow_internal_targets: the URL policy
    # registration applies, re-applied before every delivery attempt.
    allow_insecure_url: bool = False
    allow_internal_targets: bool = False

    def delay_for(self, chain_attempt: int) -> float:
        """Offset (from chain start) of *chain_attempt* (0-based)."""
        if chain_attempt < len(self.schedule_s):
            return self.schedule_s[chain_attempt]
        return self.schedule_s[-1]


@dataclass
class _EventTask:
    event_record: dict[str, Any]
    workspace: str | None = None


@dataclass(order=True)
class _Attempt:
    due: float
    seq: int
    delivery_id: str = field(compare=False)
    hook_id: str = field(compare=False)
    event_id: str = field(compare=False)
    event_type: str = field(compare=False)
    body: bytes = field(compare=False)
    chain_attempt: int = field(compare=False)  # 0-based within this chain
    chain_start: float = field(compare=False)


_STOP = object()

_T = TypeVar("_T")


def _with_retries(operation: Callable[[], _T]) -> _T:
    """Run one delivery-log operation, retrying a database error a bounded number
    of times. Each operation is one transaction, so a failed one wrote nothing."""
    for _ in range(STORE_TRIES - 1):
        try:
            return operation()
        except sqlite3.Error:
            time.sleep(STORE_RETRY_PAUSE_S)
    return operation()


def _is_whole_json(payload: str) -> bool:
    """False for a stored payload cut short: a prefix of a JSON object never parses.

    The ``payload_truncated`` mark on ``last_error`` cannot tell: a later failure
    writes its own error over it.
    """
    try:
        json.loads(payload)
    except (ValueError, RecursionError):
        return False
    return True


class WebhookDispatcher:
    """Bounded-queue webhook delivery engine (ADR-0205 D4)."""

    def __init__(
        self,
        *,
        db_path: Path | None,
        config: DispatchConfig | None = None,
        audit_log_path: Path | None = None,
        wrapping_backend: KeyWrappingBackend | None = None,
    ) -> None:
        self._db_path = db_path
        self._config = config or DispatchConfig()
        self._audit_log_path = audit_log_path
        self._backend = wrapping_backend
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=self._config.queue_max)
        # One heap per webhook, so a busy webhook's backlog is not walked to find
        # another's next attempt. Guarded by _lock.
        self._attempts: dict[str, list[_Attempt]] = {}
        # hook_id -> delivery_id of the POST running, guarded by _lock
        self._in_flight: dict[str, str] = {}
        self._stopping = False  # guarded by _lock: nothing is sent or retried once set
        self._lock = threading.Lock()
        self._seq = itertools.count()
        self._thread: threading.Thread | None = None
        self._count_lock = threading.Lock()  # enqueue_event runs on request threads
        self._dropped = 0
        self._last_overflow_audit = float("-inf")
        self._backlogged: dict[str, int] = {}  # worker thread only, like the dict below
        self._last_backlog_audit: dict[str, float] = {}
        # (event_type, subject_ref) -> monotonic time of last delivery match.
        self._dedup: OrderedDict[tuple[str, str], float] = OrderedDict()

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        with self._lock:
            self._stopping = False
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="nova-webhook-dispatch"
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        deadline = time.monotonic() + timeout
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:  # drain path still sees _STOP eventually
            with self._queue.mutex:
                self._queue.queue.appendleft(_STOP)
                self._queue.not_empty.notify()
        self._thread.join(timeout=timeout)
        finished = not self._thread.is_alive()
        self._thread = None
        # What is already due still goes out, within the same time limit.
        while time.monotonic() < deadline and self._busy_or_due():
            self._dispatch_due()
            time.sleep(0.02)
        with self._lock:
            self._stopping = True
        self._fail_waiting(drain_queue=finished)

    def _busy_or_due(self) -> bool:
        with self._lock:
            if self._in_flight:
                return True
            now = time.monotonic()
            return any(heap[0].due <= now for heap in self._attempts.values())

    def _queued(self) -> Iterator[_Attempt]:
        """Every attempt not yet started. Holds _lock."""
        return itertools.chain.from_iterable(self._attempts.values())

    def _push(self, attempt: _Attempt) -> None:
        """Queue *attempt* for its webhook. Holds _lock."""
        heapq.heappush(self._attempts.setdefault(attempt.hook_id, []), attempt)

    def _holds(self, delivery_id: str) -> bool:
        """True while this process still means to send the delivery, or is sending it."""
        with self._lock:
            return delivery_id in self._in_flight.values() or any(
                attempt.delivery_id == delivery_id for attempt in self._queued()
            )

    def _fail_waiting(self, *, drain_queue: bool) -> None:
        """End what this process has not finished: nothing resumes it after a restart.

        A POST that outlived the time limit is ended too; if its sender still gets an
        answer, that outcome is written over this one.
        """
        with self._lock:
            waiting = [attempt.delivery_id for attempt in self._queued()]
            sending = [each for each in self._in_flight.values() if each not in waiting]
            self._attempts.clear()
        unmatched = 0
        # Only of a worker that has ended: a running one still needs its stop marker.
        while drain_queue:
            try:
                unmatched += self._queue.get_nowait() is not _STOP
            except queue.Empty:
                break
        if unmatched:
            logger.warning("webhook: %d events were not sent at shutdown", unmatched)
            self._audit(
                "webhook.queue.overflow",
                actor="webhook-dispatcher",
                resource_id="shutdown",
                details={"reason": "server stopped", "dropped_total": unmatched},
            )
        self._fail_open(waiting, "the server stopped before delivery")
        self._fail_open(sending, "the server stopped while this delivery was being sent")

    def _fail_open(self, delivery_ids: list[str], error: str) -> None:
        if not delivery_ids:
            return
        try:
            _with_retries(
                partial(
                    store.fail_open_deliveries,
                    delivery_ids,
                    error=error,
                    db_path=self._db_path,
                )
            )
        except Exception as exc:  # noqa: BLE001 -- a shutdown goes on
            logger.warning(
                "webhook: %d open deliveries could not be marked failed (%s)",
                len(delivery_ids),
                type(exc).__name__,
            )

    @property
    def dropped_count(self) -> int:
        """Events dropped on queue overflow since start (bounded-loss counter)."""
        return self._dropped

    def pending_attempts(self) -> int:
        with self._lock:
            return sum(len(heap) for heap in self._attempts.values())

    # -- request-path API (never blocks, never raises) ---------------------

    def enqueue_event(
        self, event: LifecycleEvent, *, workspace: str | None = None
    ) -> None:
        """Non-blocking enqueue from server-side event sources (ADR-0137 D4).

        *workspace* is the event's workspace attribution (None = unattributed:
        delivered only to unscoped webhooks — ADR-0205 D2 honesty bound).
        """
        try:
            record = sanitize_record(event.to_record())
            task = _EventTask(event_record=record, workspace=workspace)
            try:
                self._queue.put_nowait(task)
            except queue.Full:
                self._on_overflow(event.type.value, event.event_id)
        except Exception as exc:  # noqa: BLE001 — must never reach the request path
            logger.warning("webhook enqueue failed: %s", exc)

    def ping(self, hook_id: str, *, requested_by: str) -> str:
        """Send a synthetic ``webhook.ping`` through the full delivery path.

        Targets exactly one subscription (bypassing the event-type filter so a
        filtered hook is still testable); returns the delivery row id. Appends
        one ``webhook.ping`` audit entry (actor = *requested_by*, resource =
        the delivery id) before the attempt is scheduled.
        """
        from novafabric.events.model import EventType, Subject, SubjectKind

        store.get_webhook(hook_id, db_path=self._db_path)  # 404 before enqueue
        event = LifecycleEvent(
            type=EventType.WEBHOOK_PING,
            subject=Subject(kind=SubjectKind.OPS, ref=hook_id),
            payload={"hook_id": hook_id, "requested_by": requested_by},
        )
        record = sanitize_record(event.to_record())
        body = json.dumps(record, ensure_ascii=False).encode("utf-8")
        delivery_id = store.insert_delivery(
            hook_id,
            event_id=event.event_id,
            event_type=event.type.value,
            payload=body.decode("utf-8"),
            status="pending",
            next_attempt_at=self._iso_now(),
            retention_days=self._config.retention_days,
            retention_rows=self._config.retention_rows,
            db_path=self._db_path,
        )
        # Spec "Audit": every ping appends to the hash-chained log under the
        # requesting principal. The per-attempt ``webhook.delivery`` entries
        # name only the dispatcher, so without this the log could not say who
        # made the server POST to the endpoint. Before scheduling, like
        # redeliver: evidence first, then the outbound request.
        self._audit(
            "webhook.ping",
            actor=requested_by,
            resource_id=delivery_id,
            details={"hook_id": hook_id, "event_id": event.event_id},
        )
        self._schedule_chain(
            delivery_id=delivery_id,
            hook_id=hook_id,
            event_id=event.event_id,
            event_type=event.type.value,
            body=body,
        )
        return delivery_id

    def redeliver(
        self, hook_id: str, delivery_id: str, *, actor: str = "webhook-dispatcher"
    ) -> None:
        """Re-enqueue a stored terminal-failed delivery as a fresh attempt chain.

        Allowed only on terminal ``failed`` (or ``dropped``-with-payload) rows
        (spec), or on a ``pending``/``retrying`` row left behind by a process
        that was killed, never one this process still holds; the stored payload is
        re-posted on the same row and ``redelivery_of`` records the manual
        redelivery. A payload the log could not hold whole is refused: it would
        reach the receiver as cut JSON.
        """
        # Asked before the row is read: a sender writes the outcome before it lets
        # go, so a row read after "not held" cannot still be the open one it sends.
        held = self._holds(delivery_id)
        row = store.get_delivery(delivery_id, db_path=self._db_path)
        if row["hook_id"] != hook_id:
            raise store.UnknownDeliveryError(
                f"delivery '{delivery_id}' does not belong to webhook '{hook_id}'"
            )
        closed = row["status"] in ("failed", "dropped")
        # A long backlog makes a row overdue while it still waits here: not left behind.
        left = self._left_behind(row) and not held
        if not (closed or left) or not row["payload"]:
            raise store.NotRedeliverableError(
                f"delivery '{delivery_id}' is {row['status']!r}; only terminal "
                f"'failed' (or 'dropped' with a stored payload) rows, and open rows "
                f"more than an hour overdue, can be redelivered"
            )
        if not _is_whole_json(row["payload"]):
            raise store.NotRedeliverableError(
                f"delivery '{delivery_id}' cannot be redelivered: its stored payload is not "
                f"complete JSON. The delivery log keeps only the first "
                f"{store.PAYLOAD_CAP_BYTES // 1024} KiB of a payload; nothing was sent"
            )
        store.mark_delivery(
            delivery_id,
            status="pending",
            next_attempt_at=self._iso_now(),
            redelivery_of=delivery_id,
            db_path=self._db_path,
        )
        self._audit(
            "webhook.redeliver",
            actor=actor,
            resource_id=delivery_id,
            details={"hook_id": hook_id, "event_id": row["event_id"]},
        )
        self._schedule_chain(
            delivery_id=delivery_id,
            hook_id=hook_id,
            event_id=row["event_id"],
            event_type=row["event_type"],
            body=row["payload"].encode("utf-8"),
        )

    @staticmethod
    def _left_behind(row: dict[str, Any]) -> bool:
        """True for an open row too long overdue to belong to a running chain."""
        if row["status"] not in ("pending", "retrying"):
            return False
        try:
            due = datetime.fromisoformat(row["next_attempt_at"] or row["updated_at"])
            return (datetime.now(timezone.utc) - due).total_seconds() > STALE_AFTER_S
        except (TypeError, ValueError):
            return False

    # -- worker ------------------------------------------------------------

    def _run(self) -> None:
        while True:
            timeout = self._dispatch_due()
            try:
                task = self._queue.get(timeout=timeout)
            except queue.Empty:
                continue
            if task is _STOP:
                return
            try:
                self._process_event(task)
            except Exception as exc:  # noqa: BLE001 — the worker must survive
                logger.warning("webhook event processing failed: %s", exc)

    def _dispatch_due(self) -> float:
        """Start a sender for each due attempt whose webhook has none running.

        Returns how long the worker may wait before the next look.
        """
        while True:
            with self._lock:
                if self._stopping or len(self._in_flight) >= self._config.senders:
                    return 0.2
                attempt, wait = self._pop_ready()
                if attempt is None:
                    return wait
                self._in_flight[attempt.hook_id] = attempt.delivery_id
            sender = threading.Thread(
                target=self._send_one,
                args=(attempt,),
                daemon=True,
                name="nova-webhook-send",
            )
            try:
                sender.start()
            except RuntimeError as exc:  # no thread to be had: try again later
                logger.warning("webhook sender could not start: %s", exc)
                with self._lock:
                    self._in_flight.pop(attempt.hook_id, None)
                    self._push(attempt)
                return 0.2

    def _pop_ready(self) -> tuple[_Attempt | None, float]:
        """The oldest due attempt of an idle webhook, or how long to wait. Holds _lock."""
        heads = [
            heap[0] for hook_id, heap in self._attempts.items() if hook_id not in self._in_flight
        ]
        if not heads:
            return None, 0.2
        first = min(heads)
        now = time.monotonic()
        if first.due > now:
            return None, min(first.due - now, 0.2)
        heap = self._attempts[first.hook_id]
        heapq.heappop(heap)
        if not heap:
            del self._attempts[first.hook_id]
        return first, 0.2

    def _send_one(self, attempt: _Attempt) -> None:
        try:
            self._attempt(attempt)
        except Exception as exc:  # noqa: BLE001 — recorded in the log, the hook is freed
            logger.warning(
                "webhook delivery attempt failed internally (delivery=%s): %s",
                attempt.delivery_id,
                type(exc).__name__,
            )
        finally:
            with self._lock:
                self._in_flight.pop(attempt.hook_id, None)
            self._dispatch_due()  # not left to the worker's next look

    def _waiting(self, hook_id: str, *, retries: bool) -> int:
        """Attempts of *hook_id* not yet started: retries, or first attempts. Holds _lock."""
        return sum(
            1
            for attempt in self._attempts.get(hook_id, ())
            if (attempt.chain_attempt > 0) == retries
        )

    def _process_event(self, task: _EventTask) -> None:
        record = task.event_record
        event_type = str(record.get("type", ""))
        event_id = str(record.get("event_id", ""))
        subject_ref = str((record.get("subject") or {}).get("ref", ""))
        if event_type.startswith("ops.") and self._suppressed(
            event_type, subject_ref
        ):
            return
        body = json.dumps(record, ensure_ascii=False).encode("utf-8")
        damaged: list[tuple[dict[str, Any], StoredRecordError]] = []

        def read_hooks() -> list[dict[str, Any]]:
            damaged.clear()  # a retry reads every row again
            return store.list_webhooks(db_path=self._db_path, damaged=damaged)

        try:
            hooks = _with_retries(read_hooks)
        except Exception as exc:  # noqa: BLE001 — a lost event is recorded, not silent
            self._record_lost_event(event_type, event_id, None, exc)
            return
        for hook, unreadable in damaged:
            # Its filter is unknown, so the event may have been for it: recorded as lost.
            if self._matches(hook, event_type, task.workspace):
                self._record_lost_event(event_type, event_id, hook["hook_id"], unreadable)
        for hook in hooks:
            if not self._matches(hook, event_type, task.workspace):
                continue
            hook_id = hook["hook_id"]
            with self._lock:
                backlogged = self._waiting(hook_id, retries=False) >= self._config.queue_max
            # Per hook: one that cannot be logged must not cost the others the event.
            try:
                delivery_id = _with_retries(
                    partial(
                        store.insert_delivery,
                        hook_id,
                        event_id=event_id,
                        event_type=event_type,
                        payload=body.decode("utf-8"),
                        status="pending",
                        next_attempt_at=self._iso_now(),
                        retention_days=self._config.retention_days,
                        retention_rows=self._config.retention_rows,
                        db_path=self._db_path,
                    )
                )
            except Exception as exc:  # noqa: BLE001 — recorded, then the next hook
                self._record_lost_event(event_type, event_id, hook_id, exc)
                continue
            if backlogged:
                self._on_backlog(hook_id, event_type, event_id)
                self._end_unsent(delivery_id)
                continue
            self._schedule_chain(
                delivery_id=delivery_id,
                hook_id=hook_id,
                event_id=event_id,
                event_type=event_type,
                body=body,
            )

    def _end_unsent(self, delivery_id: str) -> None:
        """Close a new row its webhook's backlog has no room for; it can be redelivered."""
        try:
            _with_retries(
                partial(
                    store.mark_delivery,
                    delivery_id,
                    status="failed",
                    error=f"not sent, {self._config.queue_max} deliveries to this webhook "
                    "already wait",
                    db_path=self._db_path,
                )
            )
        except Exception as exc:  # noqa: BLE001 — the next webhook still gets the event
            logger.warning(
                "webhook delivery could not be marked failed (delivery=%s): %s",
                delivery_id,
                type(exc).__name__,
            )

    def _record_lost_event(
        self, event_type: str, event_id: str, hook_id: str | None, exc: Exception
    ) -> None:
        """An event that got no delivery row: say so in the log and the audit trail."""
        error = f"event not queued for delivery ({type(exc).__name__})"
        logger.warning("webhook %s: %s (event=%s)", hook_id or "*", error, event_id)
        self._audit(
            "webhook.delivery",
            actor="webhook-dispatcher",
            resource_id=event_id,
            details={
                "hook_id": hook_id,
                "event_type": event_type,
                "outcome": "error",
                "attempt": 0,
                "error": error,
            },
        )

    @staticmethod
    def _matches(
        hook: dict[str, Any], event_type: str, workspace: str | None
    ) -> bool:
        if bool(hook["disabled"]):
            return False
        if hook["event_types"] is not None and event_type not in hook["event_types"]:
            return False
        if hook["workspace"] is not None:
            # Scoped webhooks receive only events attributed to their
            # workspace; unattributed events go to unscoped webhooks only.
            return bool(workspace == hook["workspace"])
        return True

    def _suppressed(self, event_type: str, subject_ref: str) -> bool:
        """ADR-0192 dedup discipline: one delivery per (type, subject, window)."""
        key = (event_type, subject_ref)
        now = time.monotonic()
        last = self._dedup.get(key)
        if last is not None and (now - last) < self._config.dedup_window_s:
            self._dedup.move_to_end(key)
            return True
        self._dedup[key] = now
        self._dedup.move_to_end(key)
        while len(self._dedup) > self._config.dedup_max_entries:
            self._dedup.popitem(last=False)
        return False

    # -- one HTTP POST per scheduled attempt -------------------------------

    def _schedule_chain(
        self,
        *,
        delivery_id: str,
        hook_id: str,
        event_id: str,
        event_type: str,
        body: bytes,
    ) -> None:
        now = time.monotonic()
        attempt = _Attempt(
            due=now + self._config.delay_for(0),
            seq=next(self._seq),
            delivery_id=delivery_id,
            hook_id=hook_id,
            event_id=event_id,
            event_type=event_type,
            body=body,
            chain_attempt=0,
            chain_start=now,
        )
        with self._lock:
            stopped = self._stopping
            if not stopped:
                self._push(attempt)
        if stopped:  # a worker that outlived stop(): nothing will send this
            self._fail_open([delivery_id], "the server stopped before delivery")

    def _attempt(self, attempt: _Attempt) -> None:
        try:
            result = self._send(attempt)
        except Exception as exc:  # noqa: BLE001 — every failure is recorded on the row
            # The type only: the text may quote the URL, userinfo included.
            kind = type(exc).__name__
            logger.warning(
                "webhook delivery could not be attempted (delivery=%s): %s",
                attempt.delivery_id,
                kind,
            )
            result = DeliveryResult(
                ok=False, attempts=0, error=f"delivery could not be attempted ({kind})"
            )
        if result is not None:
            self._record_result(attempt, result)

    def _send(self, attempt: _Attempt) -> DeliveryResult | None:
        """One POST for *attempt*; None when the row is already recorded as failed."""
        try:
            hook = store.get_webhook(attempt.hook_id, db_path=self._db_path)
            secret = store.load_secret(
                attempt.hook_id,
                db_path=self._db_path,
                wrapping_backend=self._backend,
            )
        except (store.UnknownWebhookError, store.SecretUnavailableError) as exc:
            store.record_attempt(
                attempt.delivery_id,
                status="failed",
                status_code=None,
                error=str(exc),
                next_attempt_at=None,
                db_path=self._db_path,
            )
            return None

        # Checked per attempt, not only when the event was matched: retries run
        # for up to an hour, and disabling is how an operator stops them. A ping
        # is an explicit test of one hook and is sent either way.
        if hook["disabled"] and attempt.event_type != "webhook.ping":
            store.mark_delivery(
                attempt.delivery_id,
                status="failed",
                error="webhook is disabled; not sent",
                db_path=self._db_path,
            )
            return None

        # The SSRF guard ran only at registration, so a name resolving to a
        # public address then and to 169.254.169.254 or 10.x now (DNS
        # rebinding) received every signed delivery (review server-17). Resolve
        # and classify again before each POST; a refused attempt is recorded
        # and retried like any failed one, and nothing is sent. The host is
        # resolved ONCE and the POST goes to an address that lookup returned: a
        # second lookup by the HTTP client could answer with an address that was
        # never checked.
        try:
            target = store.resolve_delivery_target(
                hook["url"],
                allow_insecure_url=self._config.allow_insecure_url,
                allow_internal_targets=self._config.allow_internal_targets,
            )
        except store.InvalidWebhookUrlError as exc:
            return DeliveryResult(ok=False, attempts=0, error=str(exc)[:MAX_ERROR_CHARS])

        timestamp = int(time.time())
        headers = {
            _HEADER_SIGNATURE: store.sign_delivery(secret, attempt.body, timestamp),
            _HEADER_HOOK_ID: attempt.hook_id,
            _HEADER_DELIVERY_ID: attempt.delivery_id,
            _HEADER_EVENT_ID: attempt.event_id,
            _HEADER_EVENT_TYPE: attempt.event_type,
        }
        # One POST per scheduled attempt: the sink's in-call retry loop is
        # disabled (max_retries=0) so the persisted attempt count is exact.
        sink = WebhookSink(
            hook["url"],
            timeout_s=self._config.timeout_s,
            max_retries=0,
            connect_addresses=target.addresses,
        )
        return sink.deliver({}, headers=headers, body=attempt.body)

    def _record_result(self, attempt: _Attempt, result: DeliveryResult) -> None:
        chain_attempt = attempt.chain_attempt + 1  # 1-based count so far

        # Evidence before state, deliberately.
        #
        # The audit append used to run *after* the store write. The store row is the
        # durable, queryable signal, so any observer -- the API, an operator, a test --
        # naturally synchronises on it; and it could report a terminal ``failed`` while
        # the hash-chained log did not yet contain the attempt explaining it. Worse, a
        # crash in that window left the gap **permanently**: a delivery marked failed
        # with no audit record of its final attempt.
        #
        # Ordering it this way inverts which failure is possible. An audit entry whose
        # store write never lands is an over-record -- visible, self-describing, and
        # recoverable. A state change with no evidence is an unexplainable hole. For an
        # append-only evidence trail the first is strictly the better failure.
        #
        # Safe to move earlier: ``_audit`` swallows every exception by contract (D4 --
        # auditing must never break dispatch), so this cannot fail the delivery path.
        self._audit_attempt(attempt, result, chain_attempt)

        status, error, next_at = "delivered", None, None
        if not result.ok:
            status, error = "failed", result.error
            if chain_attempt < self._config.max_attempts:
                due = attempt.chain_start + self._config.delay_for(chain_attempt)
                retry = replace(
                    attempt, due=due, seq=next(self._seq), chain_attempt=chain_attempt
                )
                # Scheduled before the row is written: a write that keeps failing
                # must not cancel the retry and leave the delivery ``pending``.
                with self._lock:
                    stopping = self._stopping
                    full = (
                        self._waiting(attempt.hook_id, retries=True) >= self._config.queue_max
                    )
                    if not (stopping or full):
                        self._push(retry)
                if stopping:
                    error = f"the server stopped before a retry: {result.error}"
                elif full:
                    error = (
                        f"not retried, {self._config.queue_max} deliveries to this webhook "
                        f"already wait: {result.error}"
                    )
                    logger.warning(
                        "webhook delivery not retried (delivery=%s): too many are waiting",
                        attempt.delivery_id,
                    )
                else:
                    status = "retrying"
                    next_at = self._iso_in(max(due - time.monotonic(), 0.0))
        _with_retries(
            partial(
                store.record_attempt,
                attempt.delivery_id,
                status=status,
                status_code=result.status_code,
                error=error,
                next_attempt_at=next_at,
                db_path=self._db_path,
            )
        )
        if status == "retrying":
            # A shutdown between the push and the write above ended the row, and
            # the write opened it again with no attempt behind it.
            with self._lock:
                stopped = self._stopping
            if stopped:
                self._fail_open([attempt.delivery_id], "the server stopped before a retry")

    # -- overflow + audit --------------------------------------------------

    def _on_overflow(self, event_type: str, event_id: str) -> None:
        """Drop with audit: one ``webhook.queue.overflow`` entry per window."""
        with self._count_lock:
            self._dropped += 1
            dropped = self._dropped
            now = time.monotonic()
            if now - self._last_overflow_audit < self._config.overflow_audit_window_s:
                return
            self._last_overflow_audit = now
        self._audit(
            "webhook.queue.overflow",
            actor="webhook-dispatcher",
            resource_id=event_id,
            details={
                "event_type": event_type,
                "queue_max": self._config.queue_max,
                "dropped_total": dropped,
            },
        )

    def _on_backlog(self, hook_id: str, event_type: str, event_id: str) -> None:
        """Audit a delivery closed because its webhook's backlog is full.

        Its own window, per webhook: one slow endpoint must not use up the entry
        that says an event was dropped for every webhook. Worker thread only.
        """
        closed = self._backlogged[hook_id] = self._backlogged.get(hook_id, 0) + 1
        now = time.monotonic()
        last = self._last_backlog_audit.get(hook_id, float("-inf"))
        if now - last < self._config.overflow_audit_window_s:
            return
        self._last_backlog_audit[hook_id] = now
        self._audit(
            "webhook.queue.overflow",
            actor="webhook-dispatcher",
            resource_id=event_id,
            details={
                "hook_id": hook_id,
                "reason": "backlog full",
                "event_type": event_type,
                "queue_max": self._config.queue_max,
                "closed_total": closed,
            },
        )

    def _audit_attempt(
        self, attempt: _Attempt, result: DeliveryResult, chain_attempt: int
    ) -> None:
        self._audit(
            "webhook.delivery",
            actor="webhook-dispatcher",
            resource_id=attempt.event_id,
            details={
                "hook_id": attempt.hook_id,
                "delivery_id": attempt.delivery_id,
                "event_type": attempt.event_type,
                "outcome": "delivered" if result.ok else "error",
                "attempt": chain_attempt,
                **({"error": result.error} if result.error is not None else {}),
            },
        )

    def _audit(
        self,
        event_type_value: str,
        *,
        actor: str,
        resource_id: str,
        details: dict[str, Any],
    ) -> None:
        """Hash-chained audit append; failures logged, never raised (D4)."""
        try:
            from novafabric.audit import AuditEventType, AuditLog, _paths

            path = self._audit_log_path or _paths.resolve_audit_log_path()
            AuditLog(path).append(
                event_type=AuditEventType(event_type_value),
                actor=actor,
                resource_id=resource_id,
                details=details,
            )
        except Exception as exc:  # noqa: BLE001 — audit must never break dispatch
            logger.warning("webhook audit append failed: %s", exc)
            serve_audit.note_lost(event_type_value, exc)

    # -- small helpers -----------------------------------------------------

    @staticmethod
    def _iso_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _iso_in(seconds: float) -> str:
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
