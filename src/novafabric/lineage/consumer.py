"""NATS JetStream LineageConsumer — requires nats-py (optional extra).

cap-006 / ADR-0066.

Modes:
- In-process (no NATS): call ``run_once(events)`` directly.
- NATS JetStream pull consumer: call ``run_from_nats()``.
  Requires NOVA_NATS_URL env var and ``nats-py`` package (``novafabric[scale]``).

Bulk insertion to KuzuDB uses a DuckDB Arrow accumulator → Parquet → KuzuDB
COPY path for high-throughput edge ingestion.  Requires ``pyarrow``.
``run_from_nats()`` owns a ``kuzu.Connection`` (opened from ``self.kuzu_path``)
and flushes accumulated edges into it via ``bulk_insert_edges`` on a
size-or-time trigger (``flush_batch_size`` / ``flush_interval_s``) — batches
of 2,000 (the default) stored more edges per second than batches of 500, and one
small NATS fetch is far below either. The measured rate at the default misses our own objective of
10,000 edges/s (``lineage.bulk-copy.throughput`` in ``docs/slo.md``).

A message whose event yields an edge is acked only after the flush that writes
that edge. After a failed flush each message is written alone; one that fails for any
reason but its own data is left unacked and JetStream redelivers it after
``ack_wait``; a stopped consumer's unflushed messages are redelivered too.
Delivery is at-least-once; an edge already stored (same source, target and type)
is not written again, so a redelivery after a crash adds nothing.

SCALE-ADR-001 dedup: at-least-once JetStream delivery is compensated for on
two levels — server-side, the stream this consumer creates carries an
explicit, operator-configurable ``Nats-Msg-Id`` duplicate window
(``duplicate_window_s`` / ``NOVA_NATS_DUPLICATE_WINDOW_S``, default 120s);
consumer-side, ``run_once()`` dedups by ``event_id`` (ULID) against a bounded
cache that persists across fetch() batches for the consumer's lifetime, not
just within one batch. Whether the *default* window is sufficient for real
HPC reconnect latency remains an open, genuinely hardware-gated benchmark —
this module only makes the window and the dedup cache size configurable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import time
from collections import OrderedDict
from typing import Any, Callable

from novafabric._dsn import redact_url_credentials
from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.evidence_fabric._nats_names import connect_for_command

logger = logging.getLogger(__name__)

# SCALE-ADR-001: consumer-side ULID dedup compensates for NATS JetStream's
# at-least-once delivery (a message can be redelivered across separate
# fetch() batches, e.g. after an ack is lost or a nak-timeout). Bounded FIFO
# eviction (not an unbounded set) per the project rule "bounded queues, bounded
# retries" — a long-running consumer must not leak memory over its lifetime.
DEFAULT_DEDUP_CACHE_SIZE = 50_000

# ADR-0219 (BL-016): edge endpoints are not homogeneous — PRODUCED/CONSUMED_BY
# put an artifact on one side and a run on the other. This maps edge_type ->
# (src_kind, dst_kind) so bulk_insert_edges can populate the generic
# LineageNode table's `kind` discriminator column. Unknown edge types default
# to "unknown" for both sides rather than raising, since new edge types may be
# added to _process_event() without this mapping being updated in lockstep.
_NODE_KINDS_BY_EDGE_TYPE: dict[str, tuple[str, str]] = {
    "SPAWNED_BY": ("run", "run"),
    "PRODUCED": ("run", "artifact"),
    "CONSUMED_BY": ("artifact", "run"),
}


#: JetStream's own ``max_ack_pending`` default: assumed when the server will not say.
_DEFAULT_MAX_ACK_PENDING = 1000
#: Shortest ``ack_wait`` given to a consumer this class creates.
_MIN_ACK_WAIT_S = 60.0

#: Pause after a failed NATS fetch, so a down broker is not a busy loop.
_FETCH_ERROR_BACKOFF_S = 1.0


#: Longest duplicate window accepted, in seconds: JetStream counts it in int64 ns.
_MAX_DUPLICATE_WINDOW_S = 9_000_000_000.0


def _duplicate_window_from_env() -> float:
    """``NOVA_NATS_DUPLICATE_WINDOW_S`` in seconds, 120 when unset.

    Raises:
        ValueError: it is not a number above 0 that JetStream can hold. As with
            ``NOVA_NATS_MAX_DELIVER``, a typo is refused, not replaced.
    """
    raw = os.environ.get("NOVA_NATS_DUPLICATE_WINDOW_S", "").strip()
    if not raw:
        return 120.0
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not 0 < value <= _MAX_DUPLICATE_WINDOW_S:
        raise ValueError(
            f"NOVA_NATS_DUPLICATE_WINDOW_S={raw!r} is not a number of seconds above 0"
        )
    return value


def _event_digest(event: dict[str, Any]) -> str | None:
    """A digest of *event* that ignores key order; ``None`` when it cannot be taken."""
    try:
        text = json.dumps(event, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EdgeDataError(ValueError):
    """The rows cannot be built from these edges, so no retry will ever write them."""


class LineageConsumer:
    """Pulls capsule events from NATS JetStream and derives lineage edges into KuzuDB.

    Requires: NOVA_NATS_URL env var and nats-py package (novafabric[scale]).
    """

    def __init__(
        self,
        nats_url: str | None = None,
        kuzu_path: str | None = None,
        dedup_cache_size: int = DEFAULT_DEDUP_CACHE_SIZE,
        duplicate_window_s: float | None = None,
    ) -> None:
        #: Whether somebody named a server. The default is shown, never connected to.
        self._url_named = bool(nats_url or os.getenv("NOVA_NATS_URL"))
        self.nats_url = nats_url or os.getenv(
            "NOVA_NATS_URL", "nats://localhost:4222"
        )
        self.kuzu_path = kuzu_path or os.getenv(
            "NOVA_KUZU_PATH", ".nova/kg/lineage.kuzu"
        )
        #: Why ``run_from_nats`` will not run; None when the path may be written.
        self.refusal: str | None = None
        try:
            refuse_database_in_sealed_capsule(self.kuzu_path or "")
        except SealedCapsuleError as exc:
            self.refusal = str(exc)
            logger.warning("lineage consumer not consuming: %s", exc)
        self._edge_handlers: dict[str, Callable[..., Any]] = {}
        #: Events skipped because they were not objects or lacked a required id.
        self.malformed_events = 0
        #: Events skipped because another one with the same event_id, and other content,
        #: was processed first. A redelivery is not one of them: it is the same event.
        self.conflicting_duplicates = 0
        #: Messages acked without being written because their rows cannot be built.
        self.poison_messages = 0
        # Persists across run_once() calls (i.e. across NATS fetch batches)
        # for the consumer's lifetime — see SCALE-ADR-001 dedup note above.
        self._dedup_cache_size = dedup_cache_size
        #: event_id -> digest of the event processed under it.
        self._seen_event_ids: OrderedDict[str, str | None] = OrderedDict()
        # Server-side JetStream Nats-Msg-Id dedup window for the stream this
        # consumer creates (SCALE-ADR-001). NATS' own default is 2 minutes;
        # exposed here so an operator can widen it once real HPC reconnect
        # latency is benchmarked — that benchmark itself remains open pending
        # real cluster hardware, this only makes the window configurable.
        self.duplicate_window_s = duplicate_window_s or _duplicate_window_from_env()
        logger.info(
            "LineageConsumer configured: nats=%s kuzu=%s dedup_cache_size=%d "
            "duplicate_window_s=%.0f",
            redact_url_credentials(self.nats_url),
            self.kuzu_path,
            self._dedup_cache_size,
            self.duplicate_window_s,
        )

    async def _process_event(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """Extract lineage edges from a single capsule event."""
        edges: list[dict[str, Any]] = []
        event_type = event.get("event_type", "")

        # A root run says parent_run_id null or leaves it out: no edge, not malformed.
        if event_type == "RunStarted" and event.get("parent_run_id") is not None:
            edges.append(
                {
                    "src": event["parent_run_id"],
                    "dst": event["run_id"],
                    "edge_type": "SPAWNED_BY",
                    "source_event_id": event.get("event_id"),
                }
            )
        elif event_type == "ArtifactProduced":
            edges.append(
                {
                    "src": event["run_id"],
                    "dst": event["artifact_id"],
                    "edge_type": "PRODUCED",
                    "source_event_id": event.get("event_id"),
                }
            )
        elif event_type == "ArtifactConsumed":
            edges.append(
                {
                    "src": event["artifact_id"],
                    "dst": event["run_id"],
                    "edge_type": "CONSUMED_BY",
                    "source_event_id": event.get("event_id"),
                }
            )

        # The flush writes these into string columns: one non-string endpoint
        # fails the whole COPY and drops every buffered edge. Refuse the event.
        # A string that cannot be encoded as UTF-8 (a lone surrogate such as "\ud800"
        # passes json.loads) fails the Parquet build the same way, and the whole batch
        # would be redelivered for ever.
        for edge in edges:
            for key in ("src", "dst", "source_event_id"):
                value = edge[key]
                if key == "source_event_id" and value is None:
                    continue
                if not isinstance(value, str):
                    raise ValueError(
                        f"{event_type} {key} is {type(value).__name__}, not a string"
                    )
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError(
                        f"{event_type} {key} is not text that can be stored (UTF-8)"
                    ) from None
                # Every "" endpoint is the same graph node, which joins unrelated runs.
                if key != "source_event_id" and not value:
                    raise ValueError(f"{event_type} {key} is an empty id")
        return edges

    async def run_once(
        self, events: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Process a batch of events; return extracted edges.

        Deduplicates by event_id (ULID) against a bounded cache that persists
        across calls for this consumer's lifetime — not just within one
        batch — so a message redelivered in a *later* NATS fetch() (JetStream
        at-least-once semantics) is still caught (SCALE-ADR-001). Safe to
        call without NATS (for testing).
        """
        all_edges: list[dict[str, Any]] = []

        for event in events:
            if not isinstance(event, dict):
                self.malformed_events += 1
                logger.warning(
                    "Skipping a lineage event that is a %s, not an object", type(event).__name__
                )
                continue
            event_id: str | None = event.get("event_id")
            if event_id is not None and not isinstance(event_id, str):
                # Checked before the dedup lookup: an unhashable id (a list, an
                # object) raised TypeError out of the batch, so from the NATS loop
                # the unacked message was redelivered into the same crash forever.
                self.malformed_events += 1
                logger.warning(
                    "Skipping a lineage event whose event_id is a %s, not a string",
                    type(event_id).__name__,
                )
                continue
            # "" names no event: deduplicating on it dropped every one after the first.
            event_id = event_id or None
            digest = _event_digest(event) if event_id is not None else None
            if event_id is not None and event_id in self._seen_event_ids:
                first = self._seen_event_ids[event_id]
                if first is None or digest is None or first == digest:
                    logger.debug("Deduplicating event_id=%s (redelivered)", event_id)
                    continue
                self.conflicting_duplicates += 1
                logger.warning(
                    "Skipping lineage event %r (run %r): an event with the same event_id and "
                    "different content was processed first; its producer reuses event ids",
                    event_id,
                    event.get("run_id"),
                )
                continue

            # One bad event must not abort the batch (and, from the NATS loop, be
            # redelivered into the same crash forever): skip it, keep the rest.
            try:
                edges = await self._process_event(event)
            except Exception as exc:  # noqa: BLE001 — derivation is pure; one event never aborts the batch
                self.malformed_events += 1
                logger.warning(
                    "Skipping malformed lineage event %r (%s: %s)",
                    event_id if event_id is not None else event.get("event_type"),
                    type(exc).__name__,
                    exc,
                )
                continue
            # Remembered only once processed: a resend of a rejected event id, now
            # well-formed, is not a duplicate (review replay-lineage-registry-12).
            if event_id is not None:
                self._seen_event_ids[event_id] = digest
                if len(self._seen_event_ids) > self._dedup_cache_size:
                    self._seen_event_ids.popitem(last=False)
            all_edges.extend(edges)

        return all_edges

    async def run_from_nats(
        self,
        subject: str = "novafabric.lineage.>",
        batch_size: int = 500,
        fetch_timeout: float = 1.0,
        flush_batch_size: int = 2000,
        flush_interval_s: float = 15.0,
    ) -> None:
        """Pull lineage events from NATS JetStream in a continuous loop.

        Requires NOVA_NATS_URL env var to be set and nats-py installed
        (``pip install novafabric[scale]``).

        The consumer creates the ``novafabric-lineage`` stream if it does not
        already exist and uses a durable ``novafabric-lineage-consumer``
        consumer so restarts do not re-process acknowledged events.

        Extracted edges are buffered in memory and flushed into KuzuDB via
        ``bulk_insert_edges`` when either ``flush_batch_size`` edges have
        accumulated or ``flush_interval_s`` seconds have elapsed since the
        last flush — see the module docstring for why this is a
        size-or-time trigger rather than one-flush-per-NATS-fetch. A message is
        acked after the flush that writes its edges; a flush failure is logged,
        leaves what still cannot be written unacked for redelivery (see
        :class:`EdgeDataError`) and never crashes the loop.
        A flush also happens when the unacked messages reach the consumer's
        ``max_ack_pending``, past which the server delivers nothing more.

        Args:
            subject:          NATS subject pattern to subscribe to.
            batch_size:       Maximum messages to pull per NATS fetch call.
            fetch_timeout:    Seconds to wait for each fetch before retrying.
            flush_batch_size: Edges to accumulate before a KuzuDB COPY flush.
            flush_interval_s: Max seconds between flushes even if
                              ``flush_batch_size`` hasn't been reached.
        """
        if self.refusal is not None:
            return  # nothing fetched, so nothing is acknowledged and lost
        nats_url = self.nats_url
        if not self._url_named or not nats_url:
            env_url = os.getenv("NOVA_NATS_URL")
            if not env_url:
                raise RuntimeError(
                    "NOVA_NATS_URL not set; LineageConsumer.run_from_nats() requires NATS. "
                    "Pass --nats-url or set NOVA_NATS_URL."
                )
            nats_url = env_url

        try:
            import nats  # noqa: F401 — whether nats-py is installed
            from nats.errors import TimeoutError as NatsTimeoutError
        except ImportError as exc:
            raise RuntimeError(
                "nats-py not installed; install with: pip install novafabric[scale]"
            ) from exc

        try:
            import kuzu
        except ImportError as exc:
            raise RuntimeError(
                "kuzu not installed; install with: pip install novafabric[scale-kg]"
            ) from exc

        logger.info("Connecting to NATS at %s", redact_url_credentials(nats_url))
        nc = await connect_for_command(nats_url)
        js = nc.jetstream()

        kuzu_conn = kuzu.Connection(kuzu.Database(self.kuzu_path))

        # Ensure stream exists for the subject.
        stream_name = "novafabric-lineage"
        try:
            await js.find_stream_name_by_subject(subject)
            logger.info("NATS stream '%s' already exists", stream_name)
        except Exception:
            logger.info(
                "Creating NATS stream '%s' for subject '%s' (duplicate_window=%.0fs)",
                stream_name,
                subject,
                self.duplicate_window_s,
            )
            await js.add_stream(
                name=stream_name,
                subjects=[subject],
                # Seconds as a number: nats-py multiplies it by 1e9, so a timedelta raised.
                duplicate_window=float(self.duplicate_window_s),
            )

        # Acks are held until the flush, so a new consumer is allowed a whole
        # batch unacked. An existing consumer keeps the limits it was made with.
        options: dict[str, Any] = {}
        try:
            from nats.js.api import ConsumerConfig
        except ImportError:
            pass
        else:
            options["config"] = ConsumerConfig(
                ack_wait=max(_MIN_ACK_WAIT_S, 4 * flush_interval_s),
                max_ack_pending=max(_DEFAULT_MAX_ACK_PENDING, 2 * flush_batch_size),
            )
        sub = await js.pull_subscribe(subject, "novafabric-lineage-consumer", **options)
        max_unacked = _DEFAULT_MAX_ACK_PENDING
        try:
            limit = (await sub.consumer_info()).config.max_ack_pending
        except Exception as exc:  # noqa: BLE001 — the server's default is assumed
            logger.debug("consumer info unavailable: %s", exc)
        else:
            if isinstance(limit, int) and limit > 0:
                max_unacked = limit
        logger.info(
            "NATS JetStream pull consumer started: subject=%s batch=%d "
            "flush_batch_size=%d flush_interval_s=%.0f",
            subject,
            batch_size,
            flush_batch_size,
            flush_interval_s,
        )

        pending_edges: list[dict[str, Any]] = []
        #: Messages waiting for the flush, the edges each one carries, and its event id.
        unacked: list[Any] = []
        unacked_edges: list[list[dict[str, Any]]] = []
        unacked_ids: list[str | None] = []
        unflushed_ids: set[str] = set()
        last_flush = time.monotonic()

        def _isolate() -> tuple[list[Any], list[str]]:
            """After a failed flush: write each message alone. ``(messages to ack, written ids)``.

            A message that writes is acked. One whose rows cannot be built
            (:class:`EdgeDataError`) would fail for ever: it is acked and counted. Any
            other failure leaves its message for redelivery, because the store may have
            come back or gone away between two writes. A message with no edges is a second
            delivery of one waiting here: it is left too, and handled when it comes again.
            """
            acks: list[Any] = []
            written_ids: list[str] = []
            for msg, edges, event_id in zip(unacked, unacked_edges, unacked_ids):
                if not edges:
                    continue
                try:
                    self.bulk_insert_edges(edges, kuzu_conn)
                except EdgeDataError as exc:
                    self.poison_messages += 1
                    logger.error(
                        "lineage event %r cannot be written: acked without its edges "
                        "(poison message): %s",
                        event_id,
                        exc,
                    )
                except Exception as exc:  # noqa: BLE001 — never crash the loop
                    logger.warning("lineage message failed alone: %s", exc)
                    continue
                else:
                    if event_id is not None:
                        written_ids.append(event_id)
                acks.append(msg)
            return acks, written_ids

        async def _flush() -> None:
            nonlocal pending_edges, unacked, unacked_edges, unacked_ids, last_flush
            written = True
            isolated: list[Any] = []
            if pending_edges:
                try:
                    self.bulk_insert_edges(pending_edges, kuzu_conn)
                except Exception as exc:  # noqa: BLE001 — never crash the loop
                    written = False
                    logger.error(
                        "bulk_insert_edges flush failed; %d edges not written, their "
                        "%d NATS messages left unacked for redelivery: %s",
                        len(pending_edges),
                        len(unacked),
                        exc,
                    )
                    isolated, ok_ids = _isolate()
                    # Or the redelivery would be dropped as a duplicate.
                    digests = {
                        event_id: self._seen_event_ids.pop(event_id, None)
                        for event_id in unflushed_ids
                    }
                    for event_id in ok_ids:  # written alone: a redelivery is a duplicate
                        self._seen_event_ids[event_id] = digests.get(event_id)
            acks = unacked if written else isolated
            pending_edges = []
            unacked = []
            unacked_edges = []
            unacked_ids = []
            unflushed_ids.clear()
            last_flush = time.monotonic()
            for msg in acks:
                await msg.ack()

        while True:
            try:
                msgs = await sub.fetch(batch=batch_size, timeout=fetch_timeout)
            except NatsTimeoutError:
                # No messages available — normal idle condition. Still honor
                # the time-based flush trigger so edges don't sit unflushed
                # indefinitely during a quiet period.
                if time.monotonic() - last_flush >= flush_interval_s:
                    await _flush()
                continue
            except Exception as exc:
                logger.warning(
                    "NATS fetch error (will retry in %.0fs): %s", _FETCH_ERROR_BACKOFF_S, exc
                )
                # Without a pause a down broker is a busy loop.
                await asyncio.sleep(_FETCH_ERROR_BACKOFF_S)
                continue

            found = 0
            for msg in msgs:
                try:
                    event = json.loads(msg.data)
                except (ValueError, RecursionError) as exc:  # too deeply nested to parse
                    self.malformed_events += 1
                    logger.warning("Skipping malformed NATS message: %s", exc)
                    await msg.ack()
                    continue
                event_id = event.get("event_id") if isinstance(event, dict) else None
                if not isinstance(event_id, str) or not event_id:
                    event_id = None
                edges = await self.run_once([event])
                if edges:
                    pending_edges.extend(edges)
                    found += len(edges)
                    if event_id is not None:
                        unflushed_ids.add(event_id)
                elif event_id not in unflushed_ids:
                    await msg.ack()  # nothing of it is waiting to be written
                    continue
                unacked.append(msg)
                unacked_edges.append(edges)
                unacked_ids.append(event_id)
            logger.debug(
                "NATS batch: %d messages → %d edges (%d pending flush)",
                len(msgs),
                found,
                len(pending_edges),
            )

            if (
                len(pending_edges) >= flush_batch_size
                or len(unacked) >= max_unacked
                or time.monotonic() - last_flush >= flush_interval_s
            ):
                await _flush()

    @staticmethod
    def _new_edges(
        edges: list[dict[str, Any]], kuzu_conn: Any
    ) -> list[dict[str, Any]]:
        """*edges* without ``(src, dst, type)`` repeats of each other or of stored ones.

        A relationship ``COPY`` always appends, so a redelivered event or an input
        read twice would be stored again. The event id is not part of the identity.
        Types this consumer does not derive are passed through.
        """
        known = [e for e in edges if e["edge_type"] in _NODE_KINDS_BY_EDGE_TYPE]
        if not known:
            return edges
        seen: set[tuple[Any, Any, Any]] = set()
        try:
            res = kuzu_conn.execute(
                "MATCH (a:LineageNode)-[e:LineageEdge]->(b:LineageNode) "
                "WHERE e.edge_type IN $types AND a.id IN $srcs AND b.id IN $dsts "
                "RETURN a.id, b.id, e.edge_type",
                {
                    "types": sorted({e["edge_type"] for e in known}),
                    "srcs": sorted({e["src"] for e in known}),
                    "dsts": sorted({e["dst"] for e in known}),
                },
            )
        except (ValueError, TypeError) as exc:  # endpoints that cannot be bound
            raise EdgeDataError(f"edge rows cannot be built: {exc}") from exc
        while res.has_next() is True:
            src, dst, edge_type = res.get_next()
            seen.add((src, dst, edge_type))
        kept: list[dict[str, Any]] = []
        for edge in edges:
            if edge["edge_type"] in _NODE_KINDS_BY_EDGE_TYPE:
                key = (edge["src"], edge["dst"], edge["edge_type"])
                if key in seen:
                    continue
                seen.add(key)
            kept.append(edge)
        return kept

    def bulk_insert_edges(
        self,
        edges: list[dict[str, Any]],
        kuzu_conn: Any,
    ) -> int:
        """Bulk-insert lineage edges into KuzuDB via DuckDB Arrow → Parquet → COPY.

        ADR-0219: a KuzuDB ``REL TABLE`` COPY requires its FROM/TO columns to
        reference *existing* node primary keys, so this is a two-phase COPY —
        (1) a deduplicated node landing COPY into ``LineageNode`` (a single
        generic node table covering both run and artifact IDs, discriminated
        by ``kind``), then (2) the edge COPY into ``LineageEdge``. Both target
        tables are created idempotently (``IF NOT EXISTS``) on every call,
        since *this* method — unlike ``KuzuLineageStore`` — does not own the
        connection's lifecycle to create them once at construction time.

        Idempotency across repeated calls (e.g. once per NATS fetch batch, per
        ``run_from_nats()``): ``COPY ... (IGNORE_ERRORS=true)`` on a node table
        silently skips rows whose primary key already exists rather than
        raising — verified empirically against KuzuDB 0.11.3 — so a run_id or
        artifact_id recurring across batches is safe without a per-row MERGE.

        Uses DuckDB as an in-process Arrow accumulator, writes temp Parquet
        files, then issues KuzuDB COPY statements for efficient bulk
        ingestion.

        Args:
            edges:     List of edge dicts with keys: src, dst, edge_type,
                       source_event_id (optional).
            kuzu_conn: An open ``kuzu.Connection`` instance.

        Returns:
            Number of edges inserted (0 if there were none that are new).

        Raises:
            ImportError: if pyarrow is not installed.
            EdgeDataError: if the rows cannot be built from *edges*.
        """
        if not edges:
            return 0

        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError as exc:
            raise ImportError(
                "pyarrow required for bulk_insert_edges; "
                "install with: pip install novafabric[scale]"
            ) from exc

        kuzu_conn.execute(
            "CREATE NODE TABLE IF NOT EXISTS LineageNode("
            "id STRING, kind STRING, PRIMARY KEY(id))"
        )
        kuzu_conn.execute(
            "CREATE REL TABLE IF NOT EXISTS LineageEdge("
            "FROM LineageNode TO LineageNode, edge_type STRING, event_id STRING)"
        )

        edges = self._new_edges(edges, kuzu_conn)
        if not edges:
            return 0

        # Only here: the same exception types from the store say nothing about the data.
        try:
            node_kinds: dict[str, str] = {}
            for e in edges:
                src_kind, dst_kind = _NODE_KINDS_BY_EDGE_TYPE.get(
                    e["edge_type"], ("unknown", "unknown")
                )
                node_kinds.setdefault(e["src"], src_kind)
                node_kinds.setdefault(e["dst"], dst_kind)

            node_table = pa.table(
                {
                    "id": pa.array(list(node_kinds.keys()), type=pa.string()),
                    "kind": pa.array(list(node_kinds.values()), type=pa.string()),
                }
            )
            edge_table = pa.table(
                {
                    "src_run_id": pa.array([e["src"] for e in edges], type=pa.string()),
                    "dst_run_id": pa.array([e["dst"] for e in edges], type=pa.string()),
                    "edge_type": pa.array([e["edge_type"] for e in edges], type=pa.string()),
                    "event_id": pa.array(
                        [e.get("source_event_id") or "" for e in edges], type=pa.string()
                    ),
                }
            )
        except (ValueError, TypeError) as exc:  # UnicodeError and Arrow's included
            raise EdgeDataError(f"edge rows cannot be built: {exc}") from exc

        node_parquet_path: str | None = None
        edge_parquet_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".parquet", delete=False, prefix="nova_lineage_nodes_"
            ) as f:
                node_parquet_path = f.name
            with tempfile.NamedTemporaryFile(
                suffix=".parquet", delete=False, prefix="nova_lineage_edges_"
            ) as f:
                edge_parquet_path = f.name

            pq.write_table(node_table, node_parquet_path)
            pq.write_table(edge_table, edge_parquet_path)
            logger.debug(
                "bulk_insert_edges: wrote %d nodes + %d edges to Parquet",
                len(node_kinds),
                len(edges),
            )

            # KuzuDB rejects `header=true` for Parquet COPY (CSV-only option;
            # Parquet already carries its own schema) — verified empirically
            # against KuzuDB 0.11.3 while writing the ADR-0219 live test.
            kuzu_conn.execute(
                f"COPY LineageNode FROM '{node_parquet_path}' (IGNORE_ERRORS=true)"
            )
            kuzu_conn.execute(
                f"COPY LineageEdge FROM '{edge_parquet_path}' (IGNORE_ERRORS=true)"
            )
            logger.info("bulk_insert_edges: copied %d edges into KuzuDB", len(edges))
            return len(edges)

        except Exception as exc:
            logger.error("bulk_insert_edges failed: %s", exc)
            raise
        finally:
            for path in (node_parquet_path, edge_parquet_path):
                if path is not None:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
