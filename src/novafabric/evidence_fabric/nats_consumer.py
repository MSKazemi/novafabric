"""NATS JetStream pull consumer for Evidence Fabric scale tier.

Provides the same interface as :class:`EventQueueConsumer` but backed by a
real NATS JetStream subject.  Events are pulled in batches and routed to a
:class:`DuckDBAccumulator` (local mode) or a compatible accumulator that
implements ``ingest_edges`` / ``ingest_capsule_events``.

cap-006 / ADR-0066 (Evidence Fabric v1.0 — scale tier)

Environment variables
---------------------
``NOVA_NATS_URL``
    NATS server URL (default: ``nats://localhost:4222``).
``NOVA_NATS_STREAM``
    JetStream stream name (default: ``NOVA_EVIDENCE``, the stream the Go spool
    forwarder creates). A stream that does not exist fails :meth:`start` with
    :class:`~novafabric.evidence_fabric._nats_names.EvidenceStreamNotFoundError`.
``NOVA_NATS_SUBJECT``
    Subject filter for the consumer (default: ``nova.evidence.>``).
``NOVA_NATS_CONSUMER``
    Durable consumer name (default: ``nova-evidence-consumer``).
``NOVA_NATS_MAX_DELIVER``
    How many times one event is delivered before a failed ingest is dead-lettered
    and terminated instead of nak-ed (default: ``10``; a positive integer). The
    ``max_deliver`` constructor argument overrides it.
``NOVA_COLLECTOR_TENANT``
    The one tenant of this deployment. An event that names no tenant is stored for it, one
    that names another tenant under ``(unknown)``. Unset: ``default``, unless
    ``NOVAFABRIC_SERVE_TENANCY=multi`` or an event names a tenant of its own
    (:mod:`novafabric.evidence_fabric._ingest_tenant`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

from novafabric._dsn import redact_url_credentials
from novafabric.evidence_fabric._event_fields import (
    event_label,
    invalid_fields,
    missing_required_fields,
)
from novafabric.evidence_fabric._ingest_tenant import IngestTenant
from novafabric.evidence_fabric._nats_names import (
    DEFAULT_EVIDENCE_STREAM,
    DEFAULT_EVIDENCE_SUBJECT,
    EvidenceStreamNotFoundError,
)

logger = logging.getLogger(__name__)

_DEAD_LETTER_MAX = 1_000

#: Pause after a batch with failed ingests so a down sink is not hit by an immediate
#: redelivery storm (the failed messages are nak-ed, review trust-evidence-09).
_REDELIVERY_BACKOFF_S = 1.0

#: At most one warning about a failing pull loop per interval.
_FETCH_WARNING_INTERVAL_S = 60.0

#: How long stop() waits for the pull loop to finish its batch before it falls back to
#: cancellation. Cancelling at once landed mid ``run_in_executor``: the executor thread
#: still inserted the rows, but the messages were never acked, so JetStream redelivered
#: them after the ack wait and they were inserted a second time.
_STOP_GRACE_SECONDS = 5.0

#: Default bound on deliveries of one event (``NOVA_NATS_MAX_DELIVER`` overrides it).
#: Without a bound, an event that passed the field checks but failed ingest every time
#: was nak-ed and redelivered forever, and only ever counted in ``errors``.
_DEFAULT_MAX_DELIVER = 10

#: Ceiling of the nak delay, which doubles with each delivery from
#: ``_REDELIVERY_BACKOFF_S``: the default bound then spreads its retries over about four
#: minutes, so a sink restart is retried through rather than dead-lettered in seconds.
_MAX_NAK_DELAY_S = 60.0

#: Seconds between in-progress signals while a failed group is retried one message at a
#: time. Nothing of a fetched batch is acked until every retry is done, so a slow retry
#: phase could outlast the JetStream ack wait (30 s by default) and get the batch
#: redelivered while it is still being worked on. Well under the ack wait, and a throttle
#: so a 100-message batch does not publish 100 signals before each of 100 retries.
_IN_PROGRESS_INTERVAL_S = 1.0

#: Single retries that must all fail with the same connection-class error before the
#: sink is taken to be down and the batch's other retries are skipped. Two: one such
#: failure can be a blip, two in a row with nothing succeeding in between rarely is,
#: and every further retry against a down sink costs a full connect timeout.
_SINK_DOWN_AFTER = 2

# -------------------------------------------------------------------
# Optional import gate
# -------------------------------------------------------------------
try:
    import nats
    from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
    from nats.js.errors import NotFoundError as _JSNotFoundError

    _NATS_AVAILABLE = True
except ImportError:  # pragma: no cover
    _NATS_AVAILABLE = False


def _require_nats() -> None:
    if not _NATS_AVAILABLE:
        raise ImportError(
            "nats-py is required for the NATS JetStream consumer. "
            "Install it with: pip install novafabric[nats]"
        )


def _resolve_max_deliver(explicit: int | None) -> int:
    """Return the delivery bound: the argument, else ``NOVA_NATS_MAX_DELIVER``, else 10.

    Raises:
        ValueError: the value is not a positive integer. An unusable bound is refused
            rather than replaced by the default, so a typo cannot quietly change it.
    """
    value: object
    if explicit is not None:
        value, source = explicit, "max_deliver"
    else:
        raw = os.environ.get("NOVA_NATS_MAX_DELIVER", "").strip()
        if not raw:
            return _DEFAULT_MAX_DELIVER
        source = "NOVA_NATS_MAX_DELIVER"
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(
                f"NOVA_NATS_MAX_DELIVER must be a positive integer, got {raw!r}"
            ) from None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{source} must be a positive integer, got {value!r}")
    return value


def _delivery_count(msg: Any) -> int | None:
    """Return how often JetStream has delivered ``msg``, or None when it cannot tell."""
    try:
        delivered = msg.metadata.num_delivered
    except Exception:  # noqa: BLE001 - not a JetStream reply subject: count unknown
        return None
    if isinstance(delivered, bool) or not isinstance(delivered, int):
        return None
    return delivered


def _raw_label(raw: str) -> str:
    """:func:`event_label` of an event that may not parse."""
    try:
        return event_label(json.loads(raw))
    except (ValueError, RecursionError):
        return event_label(None)


def _nak_delay(delivered: int | None) -> float:
    """Seconds JetStream should wait before redelivering a nak-ed event."""
    if delivered is None or delivered < 1:
        return _REDELIVERY_BACKOFF_S
    # Exponent capped so a large bound cannot overflow the float.
    factor = float(2 ** min(delivered - 1, 16))
    return min(_REDELIVERY_BACKOFF_S * factor, _MAX_NAK_DELAY_S)


def _same_connection_error(errors: list[BaseException | None]) -> bool:
    """True when every entry is a connection-class error, all of one type."""
    first = errors[0] if errors else None
    return _is_connection_error(first) and all(
        _is_connection_error(e) and type(e) is type(first) for e in errors
    )


async def _signal_in_progress(msgs: list[Any]) -> None:
    """Reset JetStream's ack-wait timer of every message in ``msgs``; never raises.

    A failed signal is logged and ignored: it costs at worst a redelivery, which the
    signal only tries to spare, and the ingest it precedes must still run.
    """
    failures = 0
    last: Exception | None = None
    for msg in msgs:
        try:
            await msg.in_progress()
        except Exception as exc:  # noqa: BLE001 - see docstring
            failures += 1
            last = exc
    if failures:
        logger.warning(
            "NATSJetStreamConsumer: in_progress() failed for %d of %d messages: %s",
            failures,
            len(msgs),
            last,
        )


def _is_connection_error(exc: BaseException | None) -> bool:
    """True when ``exc`` says the sink cannot be reached, not that one event is bad.

    ``OSError`` covers ``ConnectionError``, ``TimeoutError`` and socket errors. Both
    sinks wrap their transport failures in a DB-API ``OperationalError``:
    clickhouse-connect raises it when the HTTP request fails, and DuckDB's
    ``IOException`` and ``ConnectionException`` subclass it. Matched by class name so
    neither driver has to be importable here.
    """
    if exc is None:
        return False
    if isinstance(exc, OSError):
        return True
    return any(cls.__name__ == "OperationalError" for cls in type(exc).__mro__)


class NATSJetStreamConsumer:
    """NATS JetStream pull consumer — same interface as EventQueueConsumer.

    Pulls events from a JetStream subject, batches them, and routes them to an
    accumulator.  Events no redelivery can fix (undecodable, not an object,
    missing or invalid fields) are placed on a bounded dead-letter list instead
    of being silently dropped; a fetched event whose ingest failed is counted in
    ``errors`` and nak-ed for redelivery, until its ``max_deliver``-th delivery
    fails too: that one is dead-lettered and terminated, so it is not redelivered
    forever. When a group of fetched events fails ingest, each is retried once on
    its own first, so one poison event does not take its batch-mates with it; the
    batch's messages are kept alive (``in_progress()``) during those retries, and the
    retries stop early when the sink is plainly down.

    Args:
        accumulator:  Any object with ``ingest_edges(list[dict])`` and
                      ``ingest_capsule_events(list[dict])`` methods.  Defaults
                      to ``DuckDBAccumulator(Path(":memory:"))`` if not supplied.
        batch_size:   Maximum events pulled per NATS ``fetch`` call (default 100).
        fetch_timeout: Seconds to wait for a JetStream ``fetch`` batch (default 1.0).
        max_deliver:  Deliveries of one event before a failed ingest is settled
                      as dead-lettered (default ``$NOVA_NATS_MAX_DELIVER`` or 10).

    Raises:
        ValueError: ``max_deliver`` or ``NOVA_NATS_MAX_DELIVER`` is not a positive
            integer.
    """

    def __init__(
        self,
        accumulator: Any = None,
        batch_size: int = 100,
        fetch_timeout: float = 1.0,
        max_deliver: int | None = None,
    ) -> None:
        _require_nats()
        self._max_deliver = _resolve_max_deliver(max_deliver)
        # Lowered in start() to the existing consumer's own bound, if that is smaller.
        self._effective_max_deliver = self._max_deliver

        if accumulator is None:
            from pathlib import Path

            from novafabric.evidence_fabric.duckdb_accumulator import (
                DuckDBAccumulator,
            )

            accumulator = DuckDBAccumulator(Path(":memory:"))

        self._accumulator = accumulator
        self._tenant = IngestTenant()
        self._batch_size = batch_size
        self._fetch_timeout = fetch_timeout

        # Config from env
        self._nats_url = os.environ.get("NOVA_NATS_URL", "nats://localhost:4222")
        self._stream_name = os.environ.get("NOVA_NATS_STREAM", DEFAULT_EVIDENCE_STREAM)
        self._subject = os.environ.get("NOVA_NATS_SUBJECT", DEFAULT_EVIDENCE_SUBJECT)
        self._consumer_name = os.environ.get(
            "NOVA_NATS_CONSUMER", "nova-evidence-consumer"
        )

        # Internal state (Any to avoid NameError when nats-py is absent at parse time)
        self._nc: Any = None
        self._js: Any = None
        self._sub: Any = None
        self._dead_letter: list[dict[str, Any]] = []
        self._processed = 0
        self._errors = 0
        self._dead_letter_dropped = 0
        # The exception of the last failed accumulator call in _process_raw (None when
        # its last call ingested everything): how a single retry tells a down sink.
        self._last_ingest_error: BaseException | None = None
        self._running = False
        self._task: asyncio.Task[None] | None = None

        # Injection queue — used by put() for tests only. Bounded all the
        # same (project rule: no unbounded queues): if a caller ever misuses
        # put() as a production ingest path, a full queue makes put() await
        # (backpressure) instead of growing without limit.
        self._inject_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1024)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Connect to NATS and start the background pull loop."""
        if self._running:
            return
        self._nc = await nats.connect(self._nats_url)
        self._js = self._nc.jetstream()
        # One pull consumer. nats-py's pull_subscribe creates the durable consumer with
        # this config when it does not exist, and binds to an existing one WITHOUT
        # changing it (it calls consumer_info, never update_consumer): a consumer an
        # older version created keeps its server-side settings, max_deliver included,
        # and start() does not fail on it. The bound is enforced here as well, so it
        # holds against such a consumer too: a failed ingest at the limit is
        # dead-lettered and term()-ed (_settle_fetched).
        # A push subscribe() used to run first. On a fresh server it created the
        # durable as a PUSH consumer (deliver_subject set), and a pull fetch on a push
        # consumer gets a 409 that nats-py reads as a timeout: nothing was ever pulled.
        config = ConsumerConfig(
            deliver_policy=DeliverPolicy.NEW,
            ack_policy=AckPolicy.EXPLICIT,
            max_deliver=self._max_deliver,
        )
        try:
            self._sub = await self._js.pull_subscribe(
                self._subject,
                durable=self._consumer_name,
                stream=self._stream_name,
                config=config,
            )
        except _JSNotFoundError as exc:
            # A 404 here is the stream itself (a missing consumer is created):
            # say so instead of failing later, or binding to some other stream.
            await self._close_after_failed_start()
            raise EvidenceStreamNotFoundError(
                self._stream_name, getattr(exc, "description", None)
            ) from exc
        await self._align_with_server_consumer()
        self._running = True
        self._task = asyncio.create_task(
            self._drain_loop(), name="nova-nats-jetstream-consumer"
        )
        logger.debug(
            "NATSJetStreamConsumer: started (url=%s, stream=%s)",
            redact_url_credentials(self._nats_url),
            self._stream_name,
        )

    async def _align_with_server_consumer(self) -> None:
        """Read the bound consumer's server config and warn about one that cannot work.

        Never raises: when the config cannot be read, the client-side bound stands.
        """
        try:
            info = await self._sub.consumer_info()
            server = info.config
        except Exception as exc:  # noqa: BLE001
            logger.debug("NATSJetStreamConsumer: consumer_info failed: %s", exc)
            return
        if getattr(server, "deliver_subject", None):
            logger.warning(
                "NATSJetStreamConsumer: durable consumer %r on stream %r is push-based "
                "(created by an older version); a pull fetch cannot read from it. "
                "Delete it so the next start() recreates it as a pull consumer.",
                self._consumer_name,
                self._stream_name,
            )
        server_max = getattr(server, "max_deliver", None)
        if isinstance(server_max, int) and not isinstance(server_max, bool) and server_max > 0:
            # A smaller server bound stops redelivery before ours would dead-letter the
            # event, which would then be lost without a record: settle at that one.
            self._effective_max_deliver = min(self._max_deliver, server_max)
        else:
            logger.info(
                "NATSJetStreamConsumer: consumer %r has no server-side max_deliver; "
                "a failed event is still terminated after %d deliveries",
                self._consumer_name,
                self._max_deliver,
            )

    async def _close_after_failed_start(self) -> None:
        """Close the connection :meth:`start` opened before it failed (never raises)."""
        nc, self._nc, self._js = self._nc, None, None
        if nc is not None:
            try:
                await nc.close()
            except Exception:  # noqa: BLE001 - the start error is the one to report
                pass

    async def stop(self) -> None:
        """Stop pulling, drain in-flight messages, close NATS connection.

        The pull loop is asked to finish (``_running = False``) and then *awaited*,
        so a batch that is mid-ingest completes and is acked or nak-ed. Cancellation
        is a last resort after ``_STOP_GRACE_SECONDS``: cancelling at once interrupted
        the await on the executor, whose thread still inserted the rows, while the
        messages were never acked, so their redelivery inserted them again.
        """
        self._running = False
        if self._task is not None:
            task = self._task
            try:
                await asyncio.wait_for(task, timeout=_STOP_GRACE_SECONDS)
            except (TimeoutError, asyncio.TimeoutError):
                logger.warning(
                    "NATSJetStreamConsumer: pull loop did not finish within %.1fs; "
                    "cancelling (unacked messages are redelivered by JetStream)",
                    _STOP_GRACE_SECONDS,
                )
            except asyncio.CancelledError:
                pass
            self._task = None

        # Drain the injection queue
        while not self._inject_queue.empty():
            try:
                raw = self._inject_queue.get_nowait()
                await self._process_raw([raw])
            except asyncio.QueueEmpty:
                break

        if self._nc is not None:
            try:
                await self._nc.drain()
            except Exception:  # noqa: BLE001
                pass
            self._nc = None
            self._js = None
            self._sub = None

        logger.debug(
            "NATSJetStreamConsumer: stopped (processed=%d, errors=%d)",
            self._processed,
            self._errors,
        )

    # ------------------------------------------------------------------
    # Test-injection API
    # ------------------------------------------------------------------

    async def put(self, event_json: bytes) -> None:
        """Inject a raw JSON bytes event for testing (bypasses NATS).

        In production use, events arrive via JetStream; this method is
        provided so tests can inject events without a live NATS server.
        """
        await self._inject_queue.put(event_json)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def dead_letter_count(self) -> int:
        """Number of events in the dead-letter list."""
        return len(self._dead_letter)

    @property
    def dead_letter(self) -> list[dict[str, Any]]:
        """A copy of the dead-letter list: ``_raw`` (the event's text) and ``_error`` each.

        Held in memory only, at most ``1000`` entries: read it before the process ends.
        The events themselves stay in the stream, where ``nova collector rebuild`` reads
        them, for as long as the stream keeps them.
        """
        return list(self._dead_letter)

    @property
    def stats(self) -> dict[str, int]:
        """Return consumer statistics."""
        return {
            "processed": self._processed,
            "errors": self._errors,
            "dead_letter": self.dead_letter_count,
            # Records the bounded dead-letter list had no room for (log-only before).
            "dead_letter_dropped": self._dead_letter_dropped,
        }

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _drain_loop(self) -> None:
        """Background task: pull from JetStream and process injection queue."""
        next_warning_at = 0.0
        while self._running:
            # Process injected test events first
            injected: list[bytes] = []
            while not self._inject_queue.empty():
                try:
                    injected.append(self._inject_queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if injected:
                await self._process_raw(injected)

            # Pull from NATS when connected
            if self._sub is not None:
                try:
                    msgs = await self._sub.fetch(
                        self._batch_size, timeout=self._fetch_timeout
                    )
                    raw_batch = [msg.data for msg in msgs]
                    if raw_batch:
                        # Ack only what was ingested: acking first made a ClickHouse
                        # or DuckDB outage permanent loss, as JetStream never
                        # redelivers an acked message (review trust-evidence-09).
                        settled = await self._ingest_fetched(raw_batch, msgs)
                        retry = await self._settle_fetched(msgs, settled)
                        if retry:
                            # Do not hammer a down sink with immediate redeliveries.
                            await asyncio.sleep(_REDELIVERY_BACKOFF_S)
                    else:
                        # A fetch that returns no messages without blocking (e.g. an
                        # empty stream, or a mocked client) must still yield control,
                        # or this loop starves the event loop and stop() can never run.
                        await asyncio.sleep(0)
                except (TimeoutError, asyncio.TimeoutError):  # an idle subject
                    await asyncio.sleep(0.05)
                except Exception as exc:  # noqa: BLE001 — the loop must survive
                    # Said, not swallowed: once nats-py gives up reconnecting,
                    # every fetch fails and nothing is consumed any more.
                    if time.monotonic() >= next_warning_at:
                        next_warning_at = time.monotonic() + _FETCH_WARNING_INTERVAL_S
                        logger.warning(
                            "NATSJetStreamConsumer: pull failed, no events are being "
                            "consumed (%s: %s)",
                            type(exc).__name__,
                            redact_url_credentials(str(exc)),
                        )
                    await asyncio.sleep(0.05)
            else:
                # No NATS connection — idle wait (test mode or not yet connected)
                await asyncio.sleep(0.05)

    async def _ingest_fetched(self, raw_batch: list[bytes], msgs: list[Any]) -> list[bool]:
        """Ingest a fetched batch; retry a failed group one message at a time.

        The accumulator ingests each event type as one group, and one failing event
        fails its whole group. Settling every message of that group by its own
        delivery count then dead-lettered batch-mates that had reached the bound
        together with the one poison event, although they would have ingested on
        their own. So when more than one message failed, each failed message is
        ingested once more on its own: the ones that succeed are settled (acked),
        and only the ones that fail alone go to ``_settle_fetched``'s nak or
        dead-letter. At most one extra ingest per message of the batch: no
        recursion, no loop beyond the batch.

        Nothing of the batch is acked before ``_settle_fetched`` runs after the last
        retry, so a slow retry phase could outlast the JetStream ack wait and the
        batch be redelivered while it is still being worked on (duplicate work, and
        delivery counts pushed toward ``max_deliver``). Before each single retry every
        message of ``msgs`` is therefore signalled ``in_progress()``, which resets its
        ack-wait timer, at most once per ``_IN_PROGRESS_INTERVAL_S``. There is no
        signal before the group ingest: the fetch that just returned started the timer.

        When the first ``_SINK_DOWN_AFTER`` single retries all fail with the same
        connection-class error, the sink is down and the other retries would fail the
        same way, each after its own connect timeout. They are skipped: those messages
        stay failed and ``_settle_fetched`` naks them with its delay. A message on its
        last allowed delivery is still retried, since ``_settle_fetched`` would
        dead-letter it on a group failure that may not be its own.

        ``msgs`` are the fetched messages, in the order of ``raw_batch``.
        """
        settled = await self._process_raw(raw_batch, redeliverable=True)
        failed = [i for i, done in enumerate(settled) if not done]
        if len(failed) < 2:
            # Nothing failed, or one message failed in a group of its own: retrying it
            # alone would repeat the same ingest.
            return settled
        # The group failure is replaced by each message's own outcome below, so
        # ``errors`` counts the events that failed alone, not each one twice.
        self._errors -= len(failed)
        loop = asyncio.get_running_loop()
        last_signal = loop.time()
        probe: list[BaseException | None] = []
        sink_down = False
        skipped = 0
        for i in failed:
            if sink_down and not self._on_last_delivery(msgs[i]):
                # Failed in the group and not retried: counted once, nak-ed when settled.
                self._errors += 1
                skipped += 1
                continue
            if loop.time() - last_signal >= _IN_PROGRESS_INTERVAL_S:
                await _signal_in_progress(msgs)
                last_signal = loop.time()
            single = await self._process_raw([raw_batch[i]], redeliverable=True)
            settled[i] = single[0]
            if len(probe) < _SINK_DOWN_AFTER:
                probe.append(None if single[0] else self._last_ingest_error)
                sink_down = len(probe) == _SINK_DOWN_AFTER and _same_connection_error(probe)
        if skipped:
            logger.warning(
                "NATSJetStreamConsumer: the sink looks down (%s on %d single retries); "
                "%d failed events were not retried and are nak-ed for redelivery",
                type(probe[0]).__name__,
                _SINK_DOWN_AFTER,
                skipped,
            )
        return settled

    def _on_last_delivery(self, msg: Any) -> bool:
        """True when a failed ingest of ``msg`` would be dead-lettered, not nak-ed."""
        delivered = _delivery_count(msg)
        return delivered is not None and delivered >= self._effective_max_deliver

    async def _settle_fetched(self, msgs: list[Any], settled: list[bool]) -> bool:
        """Ack, nak or terminate each fetched message; True when any was nak-ed.

        A failed ingest is nak-ed with a delay that grows with its delivery count,
        until the delivery that reaches the bound: that one is dead-lettered (a settled
        failure) and ``term()``-ed so JetStream stops redelivering it. A message whose
        delivery count cannot be read is nak-ed, never dead-lettered on a guess.
        """
        retry = False
        for msg, done in zip(msgs, settled, strict=True):
            try:
                if done:
                    await msg.ack()
                    continue
                delivered = _delivery_count(msg)
                if delivered is not None and delivered >= self._effective_max_deliver:
                    data = msg.data
                    raw = (
                        data.decode(errors="replace")
                        if isinstance(data, (bytes, bytearray))
                        else str(data)
                    )
                    logger.warning(
                        "NATSJetStreamConsumer: ingest failed on delivery %d of %d; "
                        "dead-lettering the event and terminating its redelivery (%s)",
                        delivered,
                        self._effective_max_deliver,
                        _raw_label(raw),
                    )
                    # Recorded before term(): if term() fails, the record still exists.
                    self._add_to_dead_letter(
                        [
                            {
                                "_raw": raw,
                                "_error": "max_deliver_reached",
                                "_deliveries": delivered,
                            }
                        ]
                    )
                    await msg.term()
                else:
                    await msg.nak(delay=_nak_delay(delivered))
                    retry = True
            except Exception:  # noqa: BLE001
                pass
        return retry

    async def _process_raw(
        self, raw_messages: list[bytes], *, redeliverable: bool = False
    ) -> list[bool]:
        """Decode JSON, route, and ingest a batch of raw event bytes.

        Returns one flag per message: True when it is settled (ingested, or
        undecodable, not a JSON object, or missing a required field and
        dead-lettered, which no redelivery can fix), False when its ingest failed
        and the broker should redeliver it.

        ``redeliverable`` is True for messages fetched from JetStream: a failed
        ingest is nak-ed and retried, so it is counted as an error but not
        dead-lettered here (``_settle_fetched`` dead-letters it once its delivery
        count reaches the bound). Dead-lettering it too appended a copy on every retry of a
        sink outage, filling the bounded list with events that later succeeded and
        crowding out the ones redelivery can never fix. Injected messages
        (``put()``) have no broker to retry them, so their failed ingests are still
        dead-lettered.
        """
        edges: list[dict[str, Any]] = []
        edge_idx: list[int] = []
        capsule_events: list[dict[str, Any]] = []
        event_idx: list[int] = []
        failed: list[bytes] = []
        not_objects: list[bytes] = []
        malformed: list[tuple[bytes, list[str]]] = []
        settled = [True] * len(raw_messages)
        self._last_ingest_error = None

        for i, raw in enumerate(raw_messages):
            try:
                decoded: Any = json.loads(raw)
            # RecursionError: deeply nested JSON. It is not a ValueError, and raising out
            # of here left the whole batch unsettled and redelivered with the bad event.
            except (ValueError, RecursionError) as exc:
                logger.warning(
                    "NATSJetStreamConsumer: failed to decode an event of %d bytes; "
                    "dead-lettered: %s",
                    len(raw),
                    exc,
                )
                failed.append(raw)
                continue
            if not isinstance(decoded, dict):
                # Valid JSON but not an event object (a list, string, number, null).
                # `.get` on it raised AttributeError out of this method, so nothing
                # in the batch was acked or nak-ed and JetStream redelivered the whole
                # batch, poison message included, after every ack wait, forever.
                logger.warning(
                    "NATSJetStreamConsumer: event is JSON %s, not an object; dead-lettered",
                    type(decoded).__name__,
                )
                not_objects.append(raw)
                continue
            event: dict[str, Any] = decoded
            missing = missing_required_fields(event)
            if missing:
                # The accumulator would raise on this one event (KeyError, or a NOT
                # NULL / type error) and fail its whole group: every event in it was
                # nak-ed, redelivered with the bad one, and failed again, forever.
                # Redelivery cannot fix a malformed event, so settle it here alone.
                logger.warning(
                    "NATSJetStreamConsumer: event lacks required field(s) %s; dead-lettered (%s)",
                    ", ".join(missing),
                    event_label(event),
                )
                malformed.append((raw, missing))
                continue
            invalid = invalid_fields(event)
            if invalid:
                # Same failure for a value the accumulator cannot coerce, such as
                # tokens_in "abc" (int() raises): settle this event alone.
                logger.warning(
                    "NATSJetStreamConsumer: event has invalid field(s) %s; dead-lettered (%s)",
                    ", ".join(invalid),
                    event_label(event),
                )
                self._add_to_dead_letter(
                    [
                        {
                            "_raw": raw.decode(errors="replace"),
                            "_error": "invalid_field:" + ",".join(invalid),
                        }
                    ]
                )
                continue
            if event.get("event_type") == "lineage_edge":
                edges.append(event)
                edge_idx.append(i)
            else:
                capsule_events.append(event)
                event_idx.append(i)

        loop = asyncio.get_event_loop()

        if edges:
            try:
                await loop.run_in_executor(
                    None, self._accumulator.ingest_edges, self._tenant.stamp(edges)
                )
                self._processed += len(edges)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "NATSJetStreamConsumer: failed to ingest %d edges: %s",
                    len(edges),
                    exc,
                )
                self._errors += len(edges)
                self._last_ingest_error = exc
                for i in edge_idx:
                    settled[i] = False
                if not redeliverable:
                    self._add_to_dead_letter(
                        [{"_raw": json.dumps(e), "_error": str(exc)} for e in edges]
                    )

        if capsule_events:
            try:
                await loop.run_in_executor(
                    None,
                    self._accumulator.ingest_capsule_events,
                    self._tenant.stamp(capsule_events),
                )
                self._processed += len(capsule_events)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "NATSJetStreamConsumer: failed to ingest %d capsule events: %s",
                    len(capsule_events),
                    exc,
                )
                self._errors += len(capsule_events)
                self._last_ingest_error = exc
                for i in event_idx:
                    settled[i] = False
                if not redeliverable:
                    self._add_to_dead_letter(
                        [{"_raw": json.dumps(e), "_error": str(exc)} for e in capsule_events]
                    )

        for raw in failed:
            self._add_to_dead_letter(
                [{"_raw": raw.decode(errors="replace"), "_error": "json_decode_error"}]
            )
        for raw in not_objects:
            self._add_to_dead_letter(
                [{"_raw": raw.decode(errors="replace"), "_error": "not_a_json_object"}]
            )
        for raw, missing in malformed:
            self._add_to_dead_letter(
                [
                    {
                        "_raw": raw.decode(errors="replace"),
                        "_error": "missing_required_fields",
                        "_missing": missing,
                    }
                ]
            )
        return settled

    def _add_to_dead_letter(self, events: list[dict[str, Any]]) -> None:
        """Add failed event records to the dead-letter list (bounded)."""
        remaining = _DEAD_LETTER_MAX - len(self._dead_letter)
        if remaining <= 0:
            self._dead_letter_dropped += len(events)
            logger.warning(
                "NATSJetStreamConsumer: dead-letter list full (%d); "
                "discarding %d events",
                _DEAD_LETTER_MAX,
                len(events),
            )
            return
        take = min(len(events), remaining)
        self._dead_letter.extend(events[:take])
        if take < len(events):
            self._dead_letter_dropped += len(events) - take
            logger.warning(
                "NATSJetStreamConsumer: dead-letter overflow, discarded %d events",
                len(events) - take,
            )
