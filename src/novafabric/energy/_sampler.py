"""Bounded RAPL sampling daemon (ADR-0093 §A1).

A single background :class:`threading.Thread` snapshots cumulative energy
counters from an *injected* :class:`~novafabric.energy._readers.EnergyReader`
every ``interval_ms`` and appends compact raw lines to ``energy-samples.jsonl``
in the capsule directory. The attribution cold path (``attest_capsule``)
integrates those raw counters over the run window and apportions to actions.

Honoring ADR-0020/0021 (capture never blocks the workload, no heavy crypto/IO
on the hot path): the sampler does only a counter read + an in-memory append,
flushing a bounded buffer to disk on a threshold or on stop. It is **fail-open**
— a reader that raises (a counter that vanished mid-run, a permissions change)
logs a structured warning, records a *gap marker* sample, and never propagates
the exception into the workload.

The reader is injected at construction so tests drive the sampler with a
scripted fake reader: ``sample_once()`` is directly callable, so correctness
tests never depend on wall-clock timing.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from pathlib import Path

from novafabric._capsule_fs import CapsuleEntryError, open_capsule_member_for_write
from novafabric.capture._line_append import append_line
from novafabric.energy._readers import EnergyReader

logger = logging.getLogger(__name__)

SAMPLES_FILE = "energy-samples.jsonl"

#: default in-memory buffer size before a flush to disk
_DEFAULT_BUFFER_MAX = 64

#: Samples kept while flushes fail, as a multiple of ``buffer_max`` (the default
#: ``max_pending``). Beyond it the oldest samples are dropped and counted.
_PENDING_FACTOR = 16


class EnergySampler:
    """Background sampler appending raw counter snapshots to the capsule.

    Parameters
    ----------
    capsule_dir:
        Directory the ``energy-samples.jsonl`` stream is written into.
    reader:
        An :class:`EnergyReader` (injected — pass a fake in tests). Its
        ``read_domains_uj`` returns cumulative microjoules per domain.
    interval_ms:
        Sampling period for the background loop, in milliseconds.
    buffer_max:
        Number of in-memory samples buffered before a flush to disk.
    max_pending:
        Most samples kept in memory while flushes fail (the disk is full, say);
        default ``16 * buffer_max``. Past it the oldest sample is dropped and
        counted, and the next flush that succeeds writes one gap marker first
        (``gap: true``, ``domains_uj: {}``, ``dropped_samples: <n>``, at the
        timestamp of the last dropped sample), so memory and the cost of each
        retry stay bounded.
    """

    def __init__(
        self,
        capsule_dir: Path,
        reader: EnergyReader,
        *,
        interval_ms: int = 1000,
        buffer_max: int = _DEFAULT_BUFFER_MAX,
        max_pending: int | None = None,
    ) -> None:
        self.capsule_dir = Path(capsule_dir)
        self.reader = reader
        self.interval_ms = max(0, int(interval_ms))
        self.buffer_max = max(1, int(buffer_max))
        self._path = self.capsule_dir / SAMPLES_FILE
        self.max_pending = max(
            self.buffer_max,
            int(max_pending) if max_pending is not None else self.buffer_max * _PENDING_FACTOR,
        )
        self._buffer: deque[dict[str, object]] = deque()
        #: Samples dropped while flushes failed, and the last one's timestamp.
        self._dropped = 0
        self._dropped_ts: object = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- single sample (directly testable, no sleeping) --------------------

    def sample_once(self) -> None:
        """Take one counter snapshot and buffer it. Fail-open, never raises.

        A reader exception or an unavailable reader records a *gap marker*
        (``gap: true``, ``domains_uj: {}``) so the cold-path integrator can see
        the discontinuity rather than silently interpolating across it.
        """
        gap = False
        domains: dict[str, int] = {}
        ranges: dict[str, int] = {}
        try:
            if self.reader.available():
                domains = dict(self.reader.read_domains_uj())
                # Each domain's wrap point (RAPL: max_energy_range_uj, ~65-262 kJ):
                # the integrator needs it to add a wrap back exactly (misc-3-01).
                max_range = getattr(self.reader, "max_range_uj", None)
                if callable(max_range):
                    ranges = {k: v for k, v in dict(max_range()).items() if k in domains}
            else:
                gap = True
        except Exception:  # noqa: BLE001 — fail-open: a reader must never block
            logger.warning(
                "energy sampler reader %r raised; recording gap marker",
                getattr(self.reader, "name", self.reader),
                exc_info=True,
            )
            gap = True
            domains = {}
            ranges = {}

        record: dict[str, object] = {
            "ts": time.time(),
            "domains_uj": domains,
            "gap": gap,
        }
        if ranges:
            record["max_range_uj"] = ranges
        with self._lock:
            if len(self._buffer) >= self.max_pending:
                dropped = self._buffer.popleft()  # flushes keep failing: bound memory
                self._dropped += 1
                self._dropped_ts = dropped.get("ts")
            self._buffer.append(record)
            if len(self._buffer) >= self.buffer_max:
                self._flush_locked()

    # --- flush -------------------------------------------------------------

    def flush(self) -> None:
        """Flush the in-memory buffer to ``energy-samples.jsonl`` (append)."""
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        if not self._buffer:
            return
        # The whole buffer is one locked append: when a write fails part way
        # (disk full) none of it stays in the stream, and the buffer is kept, so
        # the next flush neither glues onto a partial line nor writes a sample twice.
        records: list[dict[str, object]] = list(self._buffer)
        if self._dropped:
            records.insert(0, {
                "ts": self._dropped_ts, "domains_uj": {}, "gap": True,
                "dropped_samples": self._dropped,
            })
        body = "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records)
        try:
            self.capsule_dir.mkdir(parents=True, exist_ok=True)
            with open_capsule_member_for_write(
                self._path, mode="a", operation="the energy sampler"
            ) as fh:
                append_line(fh, body.encode("utf-8"))
        except (OSError, CapsuleEntryError):
            logger.warning(
                "energy sampler could not flush %d samples to %s",
                len(self._buffer),
                self._path,
                exc_info=True,
            )
            return
        self._buffer.clear()
        self._dropped = 0
        self._dropped_ts = None

    # --- background thread -------------------------------------------------

    def _loop(self) -> None:
        interval_s = self.interval_ms / 1000.0
        # sample immediately so a fast start/stop still yields >=1 sample
        self.sample_once()
        while not self._stop.wait(interval_s):
            self.sample_once()

    def start(self) -> None:
        """Start the background sampling thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="novafabric-energy-sampler", daemon=True
        )
        self._thread.start()

    def stop(self, *, timeout_s: float = 5.0) -> None:
        """Signal the thread to stop, join it (bounded), and flush (idempotent)."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)
        self._thread = None
        self.flush()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


__all__ = ["SAMPLES_FILE", "EnergySampler"]
