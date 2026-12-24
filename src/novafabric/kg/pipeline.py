"""OTel span / capsule event → KG entity extraction pipeline.

Five stages:
  1. event     — receive a dict from a capsule events file
  2. normalise — canonicalise all raw entity strings
  3. resolve   — Tier 2/3 alias table lookup + review queue (optional)
  4. accumulate — update CRDT G-Counter in memory (WAL-backed when configured)
  5. aggregate  — flush() to KGStore (one round-trip per batch)

Supported event_type values:
  ModelCallCompleted, ModelCallStarted  → CALLS edge (Agent → Model)
  ToolCallCompleted, ToolCallStarted    → USES_TOOL edge (Agent → Tool)
  EndpointRouted                        → ROUTES_TO edge (Agent → InferenceEndpoint)

Prometheus metrics
------------------
When prometheus-client is installed the following metrics are exported:
  nova_kg_events_total{event_type}    — counter; events processed
  nova_kg_merge_errors_total          — counter; KGStore write failures
  nova_kg_entity_resolution_queue_depth — gauge; pending entities in Tier-3 queue
  nova_kg_crdt_flush_duration_seconds — histogram; CRDT flush + KGStore write duration
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from novafabric.capture.record_roles import is_transport_record
from novafabric.kg.crdt import CRDTAccumulator
from novafabric.kg.entity_normaliser import EntityNormaliser
from novafabric.kg.store import KGStore

if TYPE_CHECKING:
    from novafabric.kg.alias_resolver import AliasEntry
    from novafabric.kg.review_queue import ReviewItem


@runtime_checkable
class _AliasResolverProtocol(Protocol):
    """Structural protocol for AliasTableResolver (avoids circular imports)."""

    def resolve(self, alias: str, entity_type: str) -> str | None: ...
    def register(self, entry: AliasEntry) -> None: ...


@runtime_checkable
class _ReviewQueueProtocol(Protocol):
    """Structural protocol for HumanReviewQueueWriter (avoids circular imports)."""

    def enqueue(self, item: ReviewItem) -> None: ...
    def has_pending(self, alias: str, entity_type: str) -> bool: ...
    def count_pending(self) -> int: ...

_HEURISTIC_CONFIDENCE_THRESHOLD = 0.7

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prometheus metrics — initialised lazily so prometheus-client is optional
# ---------------------------------------------------------------------------

_nova_kg_events_total: Any = None
_nova_kg_merge_errors_total: Any = None
_nova_kg_queue_depth: Any = None
_nova_kg_flush_duration: Any = None
_metrics_ready: bool = False


def _init_metrics() -> None:
    """Lazily initialise Prometheus metrics.  No-op if prometheus-client absent."""
    global _nova_kg_events_total, _nova_kg_merge_errors_total
    global _nova_kg_queue_depth, _nova_kg_flush_duration, _metrics_ready
    if _metrics_ready:
        return
    try:
        from prometheus_client import Counter, Gauge, Histogram  # noqa: PLC0415

        _nova_kg_events_total = Counter(
            "nova_kg_events_total",
            "KG events processed",
            ["event_type"],
        )
        _nova_kg_merge_errors_total = Counter(
            "nova_kg_merge_errors_total",
            "KG merge errors (KGStore write failures)",
        )
        _nova_kg_queue_depth = Gauge(
            "nova_kg_entity_resolution_queue_depth",
            "Number of entities pending in Tier-3 human review queue",
        )
        _nova_kg_flush_duration = Histogram(
            "nova_kg_crdt_flush_duration_seconds",
            "CRDT flush + KGStore write duration",
        )
        _metrics_ready = True
    except ImportError:
        pass  # prometheus-client not installed — metrics silently disabled
    except ValueError:
        # Duplicated timeseries: this module object was re-created (sys.modules
        # eviction, e.g. mock.patch.dict in tests) while the process-global
        # prometheus REGISTRY still holds the previous incarnation's collectors.
        # Metrics stay disabled for this incarnation instead of crashing ingest.
        _metrics_ready = True
        logger.debug(
            "KG metrics already registered by a previous module incarnation — "
            "metrics disabled for this one"
        )


def _incr_events(event_type: str) -> None:
    if _nova_kg_events_total is not None:
        _nova_kg_events_total.labels(event_type=event_type).inc()


def _incr_merge_errors() -> None:
    if _nova_kg_merge_errors_total is not None:
        _nova_kg_merge_errors_total.inc()


def _set_queue_depth(depth: int) -> None:
    if _nova_kg_queue_depth is not None and depth >= 0:
        _nova_kg_queue_depth.set(depth)

_MODEL_EVENT_TYPES = frozenset({"ModelCallCompleted", "ModelCallStarted"})
_TOOL_EVENT_TYPES = frozenset({"ToolCallCompleted", "ToolCallStarted"})
_ENDPOINT_EVENT_TYPES = frozenset({"EndpointRouted"})


def _normalise_otel_semconv(event: dict[str, Any]) -> dict[str, Any]:
    """Map an OTel GenAI semconv model-calls.jsonl record to the internal KG event schema.

    nova capture writes model-calls.jsonl using OTel GenAI semconv 1.30 field names
    (``gen_ai.request.model``, ``gen_ai.system``, ``endpoint``, ``parent_span_id``)
    rather than the internal KG event schema (``event_type``, ``agent_id``, ``model_id``).
    This function bridges the gap so existing capsules are usable without migration.

    agent_id proxy: ``parent_span_id`` identifies the trace context that issued the call.
    For single-agent capsules all calls share one parent span ID; for multi-agent captures
    (LangGraph supervisor/workers) each sub-agent has its own parent span.
    """
    out: dict[str, Any] = dict(event)  # shallow copy — do not mutate caller's dict
    out.setdefault("event_type", "ModelCallCompleted")
    # agent_id: prefer explicit field; fall back to trace-scoped proxy
    if not out.get("agent_id"):
        out["agent_id"] = (
            event.get("parent_span_id")
            or event.get("model_call_id")
            or ""
        )
    # model_id: map from OTel semconv request/response model field
    if not out.get("model_id"):
        out["model_id"] = (
            event.get("gen_ai.request.model")
            or event.get("gen_ai.response.model")
            or event.get("model")
            or ""
        )
    return out


def _normalise_tool_call(event: dict[str, Any]) -> dict[str, Any]:
    """Map a capture ``tool-calls.jsonl`` record to the internal KG event schema.

    The twin of :func:`_normalise_otel_semconv` for tool calls: a capture record
    (``tool-call.schema.json``) carries ``tool_call_id``, ``tool_name`` and
    ``parent_span_id`` but no ``event_type`` or ``agent_id``. The agent proxy is
    the same trace-scoped ``parent_span_id``, so a model call and a tool call
    from one agent meet on one Agent node.
    """
    out: dict[str, Any] = dict(event)
    out.setdefault("event_type", "ToolCallCompleted")
    if not out.get("agent_id"):
        out["agent_id"] = event.get("parent_span_id") or event.get("tool_call_id") or ""
    return out


def _storable(event_type: str, **names: str) -> bool:
    """Whether the store can hold *names*: text with a lone surrogate has no UTF-8 form.

    ``json.loads`` accepts one (``"\\ud800"``), and the write then fails on every retry, so
    from the NATS drain the event's whole batch was handed back for ever.
    """
    for name, value in names.items():
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            logger.warning(
                "Skipping a %s event whose %s is not text that can be stored (UTF-8)",
                ascii(event_type), name,
            )
            return False
    return True


class KGIngestionPipeline:
    """Five-stage pipeline: event → normalise → resolve → accumulate → aggregate."""

    def __init__(
        self,
        store: KGStore,
        *,
        wal_path: str | None = None,
        alias_resolver: _AliasResolverProtocol | None = None,
        review_queue: _ReviewQueueProtocol | None = None,
    ) -> None:
        _init_metrics()
        self._store = store
        self._normaliser = EntityNormaliser()
        self._accumulator = CRDTAccumulator(wal_path=wal_path)
        # Tier 2: optional AliasTableResolver
        self._alias_resolver: _AliasResolverProtocol | None = alias_resolver
        # Tier 3: optional HumanReviewQueueWriter
        self._review_queue: _ReviewQueueProtocol | None = review_queue
        # (entity_type, alias) already pending review: queued once, not per event.
        self._queued_for_review: set[tuple[str, str]] = set()
        # Keyed deltas the store refused, held under the contribution key they
        # belong to — (key, src, dst, edge_type) → delta — and retried with that
        # key. Kept out of the accumulator: re-queued there, a later capsule's
        # events would merge into them and its keyed flush would record them as
        # that capsule's contribution. In memory only; the capsule on disk is
        # their durable source (re-ingesting it recomputes its contribution).
        self._held: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Tier 2+3 resolution helper
    # ------------------------------------------------------------------

    def _resolve_entity(
        self,
        name: str,
        entity_type: str,
        capsule_id: str,
    ) -> str:
        """Apply Tier-2 alias lookup and Tier-3 review-queue routing.

        Returns the canonical name to use (may be the original if unresolved).
        """
        if self._alias_resolver is None:
            return name

        try:
            canonical = self._alias_resolver.resolve(name, entity_type)
        except Exception as exc:  # noqa: BLE001
            logger.debug("AliasTableResolver.resolve error: %s", exc)
            canonical = None

        if canonical is not None:
            return canonical

        # Not found — apply heuristic confidence estimate.
        # The EntityNormaliser already stripped known version suffixes for models,
        # so any name reaching here is unknown.  We assign 0.5 as a neutral
        # heuristic score; callers may override by passing a pre-computed score.
        heuristic_confidence = 0.5

        if self._review_queue is not None:
            if heuristic_confidence >= _HEURISTIC_CONFIDENCE_THRESHOLD:
                # Strong enough heuristic — auto-register
                try:
                    from datetime import datetime, timezone

                    from novafabric.kg.alias_resolver import AliasEntry

                    self._alias_resolver.register(
                        AliasEntry(
                            alias=name,
                            canonical=name,
                            entity_type=entity_type,
                            confidence=heuristic_confidence,
                            source="heuristic",
                            created_at=datetime.now(timezone.utc),
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Auto-register alias error: %s", exc)
            else:
                # Low confidence — enqueue for human review, once per alias: every
                # event naming it used to add a row (fresh UUID) and rescan the queue.
                self._enqueue_for_review(name, entity_type, capsule_id, heuristic_confidence)

        return name

    def _enqueue_for_review(
        self, name: str, entity_type: str, capsule_id: str, confidence: float
    ) -> None:
        """Queue *name* for review unless it is already pending (here or in the queue)."""
        assert self._review_queue is not None
        key = (entity_type, name)
        if key in self._queued_for_review:
            return
        try:
            if not self._review_queue.has_pending(name, entity_type):
                from novafabric.kg.review_queue import ReviewItem

                self._review_queue.enqueue(
                    ReviewItem(
                        alias=name,
                        entity_type=entity_type,
                        context={"capsule_id": capsule_id},
                        suggested_canonical=None,
                        confidence=confidence,
                    )
                )
                _set_queue_depth(self._review_queue.count_pending())
            self._queued_for_review.add(key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("ReviewQueue.enqueue error: %s", exc)

    # ------------------------------------------------------------------
    # Stage 1+2+3+4 — ingest one event
    # ------------------------------------------------------------------

    def ingest_event(self, event: dict[str, Any], *, novaseal_valid: bool = False) -> bool:
        """Process one capsule event dict and accumulate KG edges.

        Accepts the internal KG event schema (event_type + agent_id + model_id),
        the OTel GenAI semconv model-call records nova capture writes
        (gen_ai.request.model, parent_span_id, endpoint) and its tool-call records
        (tool_call_id, tool_name, parent_span_id).

        Returns ``True`` when the event added an edge observation and ``False``
        when it was skipped (missing required fields, an unknown event type, a
        transport record) — callers count the two apart.

        A model-call record marked ``transport`` (ADR-0305: the wire hook's copy
        of an HTTP attempt under an SDK call) is not a model call and adds no
        edge. Whole-file ingest paths also drop the unmarked pre-ADR-0305
        duplicates via :func:`~novafabric.capture.record_roles.non_counting_model_call_ids`.
        """
        if is_transport_record(event):
            return False
        # Normalise the capture record formats to the internal schema.
        if not event.get("event_type"):
            if event.get("gen_ai.request.model"):
                event = _normalise_otel_semconv(event)
            elif event.get("tool_call_id") and event.get("tool_name"):
                event = _normalise_tool_call(event)

        # ADR-0220 follow-up: a real Event Envelope v1 (from the NATS/spool
        # path) nests event-type-specific data under "payload" rather than at
        # the top level the rest of this method reads from — fall back into
        # it for the two fields this pipeline needs that the envelope schema
        # has no dedicated slot for. A no-op for local-dir events, which are
        # already flat and never carry a "payload" sub-dict. A payload that is not
        # a mapping (a producer that JSON-encoded it twice, say) has nothing to
        # fall back into: read it as empty, so the event is skipped like any
        # other event missing its field instead of raising AttributeError, which
        # aborted a whole capsule ingest and stopped the NATS loop on redelivery.
        raw_payload = event.get("payload")
        payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}

        capsule_id = str(event.get("capsule_id", ""))
        raw_agent = str(event.get("agent_id") or "")  # null is not an agent named "None"
        if not raw_agent:
            logger.debug("Skipping event with no agent_id: %r", event.get("event_type"))
            return False
        event_type = str(event.get("event_type", ""))
        if not _storable(event_type, agent_id=raw_agent, capsule_id=capsule_id):
            return False

        agent_id = self._normaliser.normalise("agent", raw_agent)
        agent_id = self._resolve_entity(agent_id, "agent", capsule_id)

        if event_type in _MODEL_EVENT_TYPES:
            raw_model = str(
                event.get("model_id")
                or event.get("model")
                or payload.get("model_id")
                or payload.get("model")
                or ""
            )
            if not raw_model:
                logger.debug("Skipping %s with no model_id/model field", event_type)
                return False
            if not _storable(event_type, model=raw_model):
                return False
            model_id = self._normaliser.normalise("model", raw_model)
            model_id = self._resolve_entity(model_id, "model", capsule_id)
            self._accumulator.accumulate(
                agent_id, model_id, "CALLS", capsule_id, novaseal_valid=novaseal_valid
            )
            _incr_events(event_type)

        elif event_type in _TOOL_EVENT_TYPES:
            raw_tool = str(
                event.get("tool_name")
                or event.get("tool_id")
                or payload.get("tool_name")
                or payload.get("tool_id")
                or ""
            )
            if not raw_tool:
                logger.debug("Skipping %s with no tool_name/tool_id field", event_type)
                return False
            if not _storable(event_type, tool=raw_tool):
                return False
            # MCP server extraction: "filesystem:read_file" → server="filesystem", tool="read_file"
            mcp_server_raw: str | None = None
            if ":" in raw_tool:
                server_part, tool_part = raw_tool.split(":", 1)
                if server_part and tool_part:
                    mcp_server_raw = server_part
                    raw_tool = tool_part
            tool_id = self._normaliser.normalise("tool", raw_tool)
            tool_id = self._resolve_entity(tool_id, "tool", capsule_id)
            self._accumulator.accumulate(
                agent_id, tool_id, "USES_TOOL", capsule_id, novaseal_valid=novaseal_valid
            )
            if mcp_server_raw is not None:
                server_id = self._normaliser.normalise("mcp_server", mcp_server_raw)
                server_id = self._resolve_entity(server_id, "mcp_server", capsule_id)
                self._accumulator.accumulate(
                    tool_id, server_id, "SERVED_BY", capsule_id, novaseal_valid=False
                )
                self._accumulator.accumulate(
                    agent_id, server_id, "USES_SERVER", capsule_id,
                    novaseal_valid=novaseal_valid,
                )
            # Every tool call, named server or not: see KGStore.query_agent_mcp_servers.
            self._accumulator.accumulate(
                agent_id, tool_id, "ATTRIBUTED_TOOL", capsule_id, novaseal_valid=novaseal_valid
            )
            _incr_events(event_type)

        elif event_type in _ENDPOINT_EVENT_TYPES:
            raw_url = str(
                event.get("url")
                or event.get("endpoint")
                or payload.get("url")
                or payload.get("endpoint")
                or ""
            )
            if not raw_url:
                logger.debug("Skipping %s with no url/endpoint field", event_type)
                return False
            if not _storable(event_type, endpoint=raw_url):
                return False
            endpoint_id = self._normaliser.normalise("endpoint", raw_url)
            endpoint_id = self._resolve_entity(endpoint_id, "endpoint", capsule_id)
            self._accumulator.accumulate(
                agent_id,
                endpoint_id,
                "ROUTES_TO",
                capsule_id,
                novaseal_valid=novaseal_valid,
            )
            _incr_events(event_type)

        else:
            logger.debug("Skipping event of unknown type %r", event_type)
            return False
        return True

    # ------------------------------------------------------------------
    # Stage 5 — flush accumulated deltas to KGStore
    # ------------------------------------------------------------------

    def flush_to_store(self, *, contribution_key: str | None = None) -> int:
        """Flush accumulated deltas to KuzuDB.  Returns number of edges written.

        With *contribution_key* (a capsule's identity) every delta is that one
        capsule's whole contribution: it **replaces** what the same key added to
        each edge before, so re-ingesting a capsule leaves the counts unchanged.
        Without it (a stream that spans capsules, e.g. NATS) deltas are added.

        A keyed delta the store refuses is held under its own key and retried
        with that key by the next flush, before anything newer — never folded
        into a later capsule's contribution. An unkeyed one is re-queued in the
        accumulator (and its WAL) as before.
        """
        t0 = time.monotonic()
        written = 0
        # Held keyed deltas first, so a newer contribution of the same key to the
        # same edge (a re-ingest) is the one that is left standing.
        for held_key, delta in list(self._held.items()):
            outcome = self._write_delta(delta, contribution_key=held_key[0])
            if outcome is not None:
                del self._held[held_key]
                written += int(outcome)

        # Confirmed only after the writes (eval-adapters-query-15): a crash in
        # between replays the WAL, and a delta the store refused is re-queued.
        deltas = self._accumulator.pending()
        if not deltas:
            return written

        together = (
            None if contribution_key is None
            else self._write_together(deltas, contribution_key)
        )
        written += together or 0
        failed: list[dict[str, Any]] = []
        for delta in deltas if together is None else []:
            outcome = self._write_delta(delta, contribution_key=contribution_key)
            if outcome is None:
                if contribution_key is None:
                    failed.append(delta)
                else:
                    edge = (str(delta["src"]), str(delta["dst"]), str(delta["edge_type"]))
                    self._held[(contribution_key, *edge)] = delta
            else:
                written += int(outcome)
        self._accumulator.confirm(requeue=failed)

        elapsed = time.monotonic() - t0
        if _nova_kg_flush_duration is not None:
            _nova_kg_flush_duration.observe(elapsed)

        return written

    def _write_together(self, deltas: list[dict[str, Any]], key: str) -> int | None:
        """Write one capsule's deltas in one transaction; the edges written.

        A process that dies on the way leaves none of the capsule in the store. Kuzu also
        holds about a third of the memory that single commits cost it. ``None``: a delta
        was refused, so nothing was written; one by one, only that delta is lost.
        """
        try:
            with self._store.transaction():
                return sum(self._store_delta(delta, contribution_key=key) for delta in deltas)
        except Exception as exc:  # noqa: BLE001 — each is tried again, and reported, alone
            logger.info("KG: the edges of %s are written one by one: %s", key, exc)
            return None

    def _write_delta(
        self, delta: dict[str, Any], *, contribution_key: str | None
    ) -> bool | None:
        """:meth:`_store_delta`, or None when the store refused the delta."""
        try:
            return self._store_delta(delta, contribution_key=contribution_key)
        except Exception as exc:
            _incr_merge_errors()
            logger.warning(
                "Failed to write KG edge %r → %r (kept for retry): %s",
                delta.get("src"),
                delta.get("dst"),
                exc,
            )
            return None

    def _store_delta(self, delta: dict[str, Any], *, contribution_key: str | None) -> bool:
        """Write one delta: True written, False not counted.

        Not counted: an unknown type (skipped), or an attribution edge (written,
        but bookkeeping rather than one of the graph's edges).
        """
        edge_type = str(delta["edge_type"])
        src = str(delta["src"])
        dst = str(delta["dst"])
        cc = int(delta["call_count"])
        vc = int(delta["verified_count"])
        conf = float(delta["confidence"])
        cid = str(delta["representative_capsule_id"])

        if edge_type == "CALLS":
            self._store.upsert_calls_edge(
                agent_id=src,
                model_id=dst,
                call_count=cc,
                verified_count=vc,
                confidence=conf,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
        elif edge_type == "USES_TOOL":
            self._store.upsert_uses_tool_edge(
                agent_id=src,
                tool_id=dst,
                call_count=cc,
                verified_count=vc,
                confidence=conf,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
        elif edge_type == "ROUTES_TO":
            self._store.upsert_routes_to_edge(
                agent_id=src,
                endpoint_id=dst,
                call_count=cc,
                verified_count=vc,
                confidence=conf,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
        elif edge_type == "SERVED_BY":
            self._store.upsert_served_by_edge(
                tool_id=src,
                server_id=dst,
                call_count=cc,
                verified_count=vc,
                confidence=conf,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
        elif edge_type == "USES_SERVER":
            self._store.upsert_uses_server_edge(
                agent_id=src,
                server_id=dst,
                call_count=cc,
                verified_count=vc,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
            return False
        elif edge_type == "ATTRIBUTED_TOOL":
            self._store.upsert_attributed_tool_edge(
                agent_id=src,
                tool_id=dst,
                call_count=cc,
                verified_count=vc,
                capsule_id=cid,
                contribution_key=contribution_key,
            )
            return False
        else:
            logger.warning("Unknown edge_type %r — skipping delta", edge_type)
            return False
        return True

    # ------------------------------------------------------------------
    # Convenience property
    # ------------------------------------------------------------------

    @property
    def pending_count(self) -> int:
        """Number of pending (not yet flushed) observations, held keyed deltas included."""
        held = sum(int(d["call_count"]) for d in self._held.values())
        return len(self._accumulator) + held
