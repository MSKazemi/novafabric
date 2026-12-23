"""Capture→spool write integration (ADR-0092 slice C / C0).

``SpoolSink`` converts a captured event into a schema-valid EventEnvelope v1
record and writes it to a NovaFabric spool — the Go-backed durable queue that a
resident drain forwards to the collector tier. It is the edge-side write half of
slice C; the drain/forward half is the ``novafabric-spool-forwarder`` Go binary.

Design contract (mirrors the rest of the capture path):
- **Fail-open.** A spool write failure must never surface to the agent workflow.
- **Bounded (experimental).** The committed segments in the spool directory are
  held under ``NOVAFABRIC_SPOOL_MAX_MB`` (default 256 MiB). Before a write that
  would cross it, acknowledged segments are evicted oldest-first; if only
  unforwarded segments remain, the new event is dropped — counted in
  :attr:`SpoolSink.dropped` and logged (``capture.record_dropped``, reason
  ``spool_full_bytes``, rate-limited). An unforwarded segment is never evicted
  and the workload is never blocked.
- **Edge stays keyless.** No signing happens here; envelopes are forwarded
  unsigned and signed at the hub (ADR-0092 §slice C, OQ-C-1 hub-sign default).
- Local-mode capture is unaffected: the sink is only constructed when spool
  emission is explicitly enabled.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Union

from novafabric._capsule_fs import read_capsule_text_or_none
from novafabric._lines import split_lines
from novafabric.capture._locks import CaptureLock
from novafabric.capture._ulid import new_span_id, new_ulid
from novafabric.capture.event_recorder import get_current_recorder
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.record_roles import read_logical_model_calls
from novafabric.collector_cffi.spool import NovaPySpool
from novafabric.cost.pricing_catalog import measured_tokens

_log = logging.getLogger(__name__)

_ENVELOPE_VERSION = "1"
_SCHEMA_VERSION = "event-envelope/1"

#: Operator-set bound on the bytes of committed segments in one spool directory.
SPOOL_MAX_MB_ENV = "NOVAFABRIC_SPOOL_MAX_MB"
#: Default bound, in MiB. Small enough for a tmpfs ``$TMPDIR`` on a diskless node.
DEFAULT_SPOOL_MAX_MB = 256
#: Smallest accepted bound, in MiB. There is no "unbounded" value.
MIN_SPOOL_MAX_MB = 16
_MIB = 1024 * 1024
#: Each committed segment carries a 16-byte header (collector/internal/spool/segment.go).
_SEGMENT_HEADER_BYTES = 16
#: ``checkpoint.json`` is a few dozen bytes; anything larger is not one.
_MAX_CHECKPOINT_BYTES = 64 * 1024
#: Go's "never acknowledged" sentinel (``math.MaxUint64``) and anything near it.
_NEVER_ACKED = 2**63
#: After a rescan finds the spool full of unforwarded segments, further writes
#: are dropped without rescanning for this long, so a full spool costs one
#: directory scan per interval rather than one per event.
_FULL_RECHECK_INTERVAL_S = 1.0
#: At most one ``spool_full_bytes`` WARNING per interval; the rest go to DEBUG.
_FULL_WARNING_INTERVAL_S = 60.0


class SpoolSizeConfigError(ValueError):
    """``NOVAFABRIC_SPOOL_MAX_MB`` (or ``max_mb=``) is not an integer >= 16."""


def resolve_spool_max_mb(max_mb: int | str | None = None) -> int:
    """Return the spool byte bound in MiB: *max_mb*, else the env var, else 256.

    An empty environment value counts as unset. Anything else must be a decimal
    integer of at least :data:`MIN_SPOOL_MAX_MB`.

    Raises:
        SpoolSizeConfigError: the value is not an integer, or is below the minimum.
    """
    raw: int | str | None = max_mb
    source = "max_mb"
    if raw is None:
        raw = os.environ.get(SPOOL_MAX_MB_ENV)
        source = SPOOL_MAX_MB_ENV
        if raw is None or not raw.strip():
            return DEFAULT_SPOOL_MAX_MB
    if isinstance(raw, bool):
        raise SpoolSizeConfigError(f"{source} must be an integer number of MiB, not a bool")
    if isinstance(raw, str):
        text = raw.strip()
        if not (text.isascii() and text.isdigit()):
            raise SpoolSizeConfigError(
                f"{source}={raw[:32]!r} is not a whole number of MiB "
                f"(minimum {MIN_SPOOL_MAX_MB}, default {DEFAULT_SPOOL_MAX_MB})"
            )
        value = int(text)
    elif isinstance(raw, int):
        value = raw
    else:
        raise SpoolSizeConfigError(f"{source} must be an integer number of MiB")
    if value < MIN_SPOOL_MAX_MB:
        raise SpoolSizeConfigError(
            f"{source}={value} is below the minimum of {MIN_SPOOL_MAX_MB} MiB; "
            "there is no unbounded setting, set a larger number instead"
        )
    return value


def _segment_bytes(data: bytes) -> int:
    """On-disk size of the segment the spool commits for *data* (header + line)."""
    return _SEGMENT_HEADER_BYTES + len(data) + (0 if data.endswith(b"\n") else 1)


def _scan_segments(spool_dir: Path) -> list[tuple[int, Path, int]]:
    """Committed ``<seq>.jsonl`` segments as ``(seq, path, size)``, oldest first.

    Staging ``.jsonl.tmp`` files, ``checkpoint.json`` and anything that is not a
    regular file are ignored. An unreadable directory reads as empty: the write
    that follows fails on its own and is counted there.
    """
    found: list[tuple[int, Path, int]] = []
    try:
        with os.scandir(spool_dir) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(".jsonl"):
                    continue
                stem = name[: -len(".jsonl")]
                if not (stem.isascii() and stem.isdigit()):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue  # removed under us (the forwarder reclaims acked segments)
                found.append((int(stem), Path(entry.path), size))
    except OSError:
        return []
    found.sort()
    return found


def _set_aside_bytes(spool_dir: Path) -> int:
    """Bytes of the segments the forwarder set aside (``*.unreadable``).

    They hold events that were never forwarded and nothing deletes them, so they
    count toward the spool's bound.
    """
    total = 0
    try:
        with os.scandir(spool_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".unreadable"):
                    continue
                try:
                    total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue  # moved by an operator while we looked
    except OSError:
        return 0
    return total


def _read_acked_seq(spool_dir: Path) -> int | None:
    """The forwarder's last acknowledged sequence, or ``None`` (none, or unreadable).

    The same rules as the pure-Python spool writer: an oversized, malformed or
    sentinel checkpoint acknowledges nothing, so nothing is evicted on its word.
    """
    try:
        with open(spool_dir / "checkpoint.json", "rb") as fh:
            raw = fh.read(_MAX_CHECKPOINT_BYTES + 1)
        doc = json.loads(raw) if len(raw) <= _MAX_CHECKPOINT_BYTES else None
    except (OSError, ValueError):
        return None
    seq = doc.get("last_ack_seq") if isinstance(doc, dict) else None
    if isinstance(seq, bool) or not isinstance(seq, int) or not 0 <= seq < _NEVER_ACKED:
        return None
    return seq


def _recorded_time(value: Any) -> str | None:
    """*value* when it is an ISO-8601 time with a zone, else ``None``."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


def _new_trace_id() -> str:
    """Return a 32-hex-char W3C trace id."""
    return os.urandom(16).hex()


def _utc_now() -> str:
    """Return an RFC 3339 / ISO-8601 UTC timestamp (schema ``date-time``)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


class SpoolSink:
    """Writes captured events to a NovaFabric spool as EventEnvelope v1 records.

    Args:
        spool_dir: The spool directory (created if missing).
        max_mb: Byte bound on the committed segments, in MiB. Overrides
            ``NOVAFABRIC_SPOOL_MAX_MB``; default 256, minimum 16. Applies with
            either spool backend (the Go library or the pure-Python writer).

    Raises:
        SpoolSizeConfigError: the bound is not an integer >= 16. Raised before the
            spool directory is touched.
    """

    def __init__(self, spool_dir: Union[str, Path], *, max_mb: int | None = None) -> None:
        try:
            max_mb_value = resolve_spool_max_mb(max_mb)
        except SpoolSizeConfigError as exc:
            # The capture orchestrator disables the sink on any construction
            # error; this warning is what makes that visible.
            _log.warning(
                "capture: spool emission disabled: %s",
                exc,
                extra={"nova_event": "capture.spool_config_invalid", "setting": SPOOL_MAX_MB_ENV},
            )
            raise
        self._spool_dir = Path(spool_dir)
        from novafabric.capsule._manifest_write import (  # noqa: PLC0415
            SealedCapsuleError,
            say_skipped,
        )

        try:
            self._spool = NovaPySpool(self._spool_dir)
        except SealedCapsuleError as exc:
            say_skipped(str(exc))  # the orchestrator goes on without the sink
            raise
        self._max_bytes = max_mb_value * _MIB
        #: Eviction frees acknowledged segments down to this mark, not just one
        #: event's worth, so a spool at the bound is not rescanned on every write.
        self._low_water_bytes = self._max_bytes - self._max_bytes // 10
        self._lock = CaptureLock()
        #: Running estimate of the bytes counted against the bound (committed and
        #: set-aside segments), from one scan now.
        #: Writes add to it; a rescan (only when a write would cross the bound)
        #: corrects it for segments the forwarder or another writer changed.
        self._spool_bytes = sum(size for _, _, size in _scan_segments(self._spool_dir))
        self._spool_bytes += _set_aside_bytes(self._spool_dir)
        self._full_recheck_at = 0.0
        self._next_full_warning_at = 0.0
        self._full_drops_since_warning = 0
        #: Events that could not be written (a full spool, an I/O error); each is
        #: also logged (``capture.record_dropped``). Never silent.
        self.dropped = 0
        #: Acknowledged segments this sink evicted to stay under the bound.
        self.evicted = 0

    @property
    def max_bytes(self) -> int:
        """The byte bound on the committed and set-aside segments in the spool."""
        return self._max_bytes

    @property
    def spool_bytes(self) -> int:
        """The running estimate of the committed and set-aside segments' bytes."""
        return self._spool_bytes

    def _make_room(self, size: int) -> bool:
        """Return whether a *size*-byte segment fits under the bound (caller holds the lock).

        Cheap while the running total says it fits. Otherwise rescans the
        directory, evicts acknowledged segments oldest-first, and stops at the
        first unacknowledged one: those are never evicted.
        """
        if self._spool_bytes + size <= self._max_bytes:
            return True
        now = time.monotonic()
        if now < self._full_recheck_at:
            return False
        segments = _scan_segments(self._spool_dir)
        total = sum(seg_size for _, _, seg_size in segments) + _set_aside_bytes(self._spool_dir)
        if total + size > self._max_bytes:
            acked = _read_acked_seq(self._spool_dir)
            for seq, path, seg_size in segments:
                if total + size <= self._low_water_bytes:
                    break
                if acked is None or seq > acked:
                    break  # oldest-first: everything from here on is unforwarded
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass  # the forwarder reclaimed it first
                except OSError:
                    break  # cannot evict: fall through to the drop below
                else:
                    self.evicted += 1
                total -= seg_size
        self._spool_bytes = total
        if total + size <= self._max_bytes:
            return True
        self._full_recheck_at = now + _FULL_RECHECK_INTERVAL_S
        return False

    def _note_full_drop(self) -> None:
        """Count and report one event dropped by the byte bound. Never raises."""
        self.dropped += 1
        self._full_drops_since_warning += 1
        try:
            extra = {
                "nova_event": "capture.record_dropped",
                "hook": "spool-sink",
                "stream": "spool",
                "reason": "spool_full_bytes",
                "spool_bytes": self._spool_bytes,
                "max_bytes": self._max_bytes,
                "dropped_total": self.dropped,
            }
            now = time.monotonic()
            if now >= self._next_full_warning_at:
                _log.warning(
                    "capture fail-open: the spool at %s holds %d bytes of unforwarded "
                    "events (bound %d, %s); %d event(s) dropped since the last warning, "
                    "%d in total. The workload continues.",
                    self._spool_dir, self._spool_bytes, self._max_bytes, SPOOL_MAX_MB_ENV,
                    self._full_drops_since_warning, self.dropped,
                    extra=extra,
                )
                self._next_full_warning_at = now + _FULL_WARNING_INTERVAL_S
                self._full_drops_since_warning = 0
            else:
                _log.debug("capture fail-open: spool full, event dropped", extra=extra)
            recorder = get_current_recorder()
            if recorder is not None:
                recorder.note_drop("spool")
        except Exception:  # noqa: BLE001 — reporting a drop must never raise
            pass

    def emit_event(
        self,
        *,
        event_type: str,
        run_id: str,
        agent_id: str,
        global_run_id: str | None = None,
        parent_run_id: str | None = None,
        cluster_id: str | None = None,
        tenant_id: str | None = None,
        payload: dict[str, Any] | None = None,
        started_at: str | None = None,
    ) -> None:
        """Build a schema-valid EventEnvelope v1 and write it to the spool.

        *started_at* is when a re-emitted call happened; without it the envelope
        is stamped with the time of emission.

        Fail-open: an error never blocks the agent workflow; the dropped event is
        logged as a warning and counted in :attr:`dropped` — review
        capture-runners-16 found a full spool losing events with no trace. An
        event that would take the spool over :attr:`max_bytes` once every
        acknowledged segment is evicted is dropped the same way (reason
        ``spool_full_bytes``).
        """
        try:
            envelope = {
                "envelope_version": _ENVELOPE_VERSION,
                "schema_version": _SCHEMA_VERSION,
                "event_id": new_ulid(),
                "global_run_id": global_run_id or run_id,
                "run_id": run_id,
                "parent_run_id": parent_run_id,
                "event_type": event_type,
                "trace_id": _new_trace_id(),
                "span_id": new_span_id(),
                "agent_id": agent_id,
                "cluster_id": cluster_id,
                "tenant_id": tenant_id,
                "started_at": started_at or _utc_now(),
                "payload": payload,
                "payload_hash": None,
            }
            data = json.dumps(envelope, separators=(",", ":")).encode()
            size = _segment_bytes(data)
            with self._lock:
                if not self._make_room(size):
                    self._note_full_drop()
                    return
                self._spool.write(data)
                self._spool_bytes += size
        except Exception as exc:  # noqa: BLE001 — fail-open: never block the workload
            self.dropped += 1
            note_capture_failure("spool-sink", "spool", exc)

    def close(self) -> None:
        """Release the underlying spool."""
        self._spool.close()


def emit_call_events_from_capsule(
    sink: SpoolSink,
    capsule_dir: Union[str, Path],
    *,
    run_id: str,
    agent_id: str,
    global_run_id: str | None = None,
) -> None:
    """Re-emit each locally-captured model/tool call as a spool event (ADR-0220).

    Reads the already-written ``model-calls.jsonl``/``tool-calls.jsonl`` (OTel
    GenAI semconv records, one line per completed or failed call — there is no
    separate "started" event in the source data, so only the Completed/Failed
    canonical types are emitted, never Started) and re-emits each as a
    ``ModelCallCompleted``/``ModelCallFailed``/``ToolCallCompleted``/
    ``ToolCallFailed`` spool event so ``nova kg ingest --source nats`` has real
    data to build CALLS/USES_TOOL edges from.

    Deliberately excludes request/response message content and tool
    arguments/results from the payload — this re-emission crosses a network
    boundary (NATS), unlike the local capsule file it reads from, so it stays
    to summary fields only (ADR-0021 §4 capture-privacy default). A record
    missing the field the KG pipeline keys edges on (``model_id``/
    ``tool_name``) is skipped, as is a malformed JSON line — both silently,
    matching ``CapsuleEventConsumer``'s own local-dir read tolerance.

    Fail-open throughout: each ``sink.emit_event()`` call already swallows its
    own errors; a missing/unreadable source file is also swallowed rather than
    raised, since this is best-effort re-emission of already-captured evidence.
    """
    capsule_dir = Path(capsule_dir)

    try:
        # ADR-0305: one event per logical call -- a retried wire attempt under
        # an SDK call is not a ModelCallFailed.
        for record in read_logical_model_calls(capsule_dir / "model-calls.jsonl"):
            model_id = record.get("gen_ai.response.model") or record.get("gen_ai.request.model")
            if not model_id:
                continue
            event_type = (
                "ModelCallCompleted" if record.get("status") == "success" else "ModelCallFailed"
            )
            input_tokens, output_tokens = measured_tokens(record)
            sink.emit_event(
                event_type=event_type,
                run_id=run_id,
                agent_id=agent_id,
                global_run_id=global_run_id,
                started_at=_recorded_time(record.get("started_at")),
                payload={
                    "model_id": model_id,
                    "provider": record.get("gen_ai.system"),
                    "status": record.get("status"),
                    "duration_ms": record.get("duration_ms"),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
            )
    except OSError:
        pass  # fail-open: model-calls.jsonl missing/unreadable is not fatal

    try:
        tool_text = read_capsule_text_or_none(
            capsule_dir, "tool-calls.jsonl", operation="spool re-emission"
        )
        for line in split_lines(tool_text or ""):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):  # valid JSON, but not a record
                continue
            tool_name = record.get("tool_name")
            if not tool_name:
                continue
            event_type = (
                "ToolCallCompleted" if record.get("status") == "success" else "ToolCallFailed"
            )
            sink.emit_event(
                event_type=event_type,
                run_id=run_id,
                agent_id=agent_id,
                global_run_id=global_run_id,
                started_at=_recorded_time(record.get("started_at")),
                payload={
                    "tool_name": tool_name,
                    "status": record.get("status"),
                    "duration_ms": record.get("duration_ms"),
                    "mutates": record.get("mutates"),
                },
            )
    except OSError:
        pass  # fail-open: tool-calls.jsonl missing/unreadable is not fatal
