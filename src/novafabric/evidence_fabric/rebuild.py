"""Offset-replay rebuild of the event buffer (gap-002 / SI-1, ADR-0020).

Productizes the SPK-COL-1-proven capability: a downstream store can be fully
rebuilt by replaying the durable NATS JetStream buffer from offset 0, with
per-``run_id`` partition ordering preserved and byte-equal digests.

Two layers:

* :func:`rebuild_from_events` — pure core: routes raw event payloads into
  per-run JSONL files, computes sha256 digests, checks per-run ``seq``
  monotonicity. No NATS dependency; fully unit-testable.
* :class:`OffsetReplayRebuilder` — async wrapper that drains a JetStream
  stream (ephemeral pull consumer, ``DeliverPolicy.ALL``) and feeds the core.
  Uses the same env conventions as
  :class:`~novafabric.evidence_fabric.nats_consumer.NATSJetStreamConsumer`
  (``NOVA_NATS_URL``, ``NOVA_NATS_STREAM``, ``NOVA_NATS_SUBJECT``).

Experimental (v0.51.0). Spike evidence: SPK-COL-1 PASS 3/3 on the lab server 2026-06-12
(byte-equal rebuild, per-run order, RF1 broker-restart no-loss).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import IO

from pydantic import BaseModel, Field

from novafabric._dsn import redact_url_credentials
from novafabric._safe_path import is_safe_path_segment
from novafabric.evidence_fabric._nats_names import (
    DEFAULT_EVIDENCE_STREAM,
    DEFAULT_EVIDENCE_SUBJECT,
    UnusableNatsUrlError,
    connect_for_command,
    stream_not_found_message,
)


class RebuildError(Exception):
    """Raised when the buffer cannot be drained or the target is invalid."""


class RebuildInputError(RebuildError):
    """The stream or subject is not one NATS accepts; the broker was not contacted."""


def _stream_problem(stream: str) -> str | None:
    """Why *stream* cannot name a JetStream stream, or None."""
    if not stream:
        return "is empty"
    if any(char in ".*>/\\" or char.isspace() or not char.isprintable() for char in stream):
        return "holds a space or one of . * > / \\"
    return None


def _subject_problem(subject: str) -> str | None:
    """Why *subject* is not a NATS subject filter, or None."""
    if not subject:
        return "is empty"
    if any(char.isspace() or not char.isprintable() for char in subject):
        return "holds a space or a control character"
    tokens = subject.split(".")
    if "" in tokens:
        return "has an empty part between dots"
    if ">" in tokens[:-1]:
        return "has > before the last part"
    return None


def _setting(
    explicit: str | None,
    option: str,
    variable: str,
    default: str,
    problem_of: Callable[[str], str | None],
) -> str:
    """*explicit*, else *variable*, else *default*, checked with *problem_of*."""
    if explicit is not None:
        value, source = explicit, option
    else:
        value, source = os.environ.get(variable, "").strip() or default, variable
    problem = problem_of(value)
    if problem is not None:
        raise RebuildInputError(f"{source} {value!r} {problem}; nothing was read or written")
    return value


class RunDigest(BaseModel):
    """Per-run rebuild facts."""

    run_id: str
    events: int
    sha256: str
    order_preserved: bool
    #: File under the target directory holding this run's events. Equal to
    #: ``<run_id>.jsonl`` unless the run_id is not a safe file name (see
    #: :func:`partition_file_name`). Optional, so older reports still load.
    partition_file: str | None = None


class RebuildReport(BaseModel):
    """Outcome of one offset-replay rebuild (experimental, ADR-0020)."""

    schema_version: str = "0.1.0"
    stream: str
    subject: str
    events_replayed: int
    runs: list[RunDigest] = Field(default_factory=list)
    order_preserved: bool
    target_dir: str
    #: Event ids that name more than one event: every copy is in the partitions, and the
    #: bytes differ. A redelivered event (the same bytes) is not listed. Optional.
    conflicting_event_ids: list[str] = Field(default_factory=list)

    @property
    def digest_map(self) -> dict[str, str]:
        return {r.run_id: r.sha256 for r in self.runs}


#: Partition for events that are not JSON objects or carry no ``run_id``.
UNATTRIBUTED = "_unattributed"


def partition_file_name(run_id: str) -> str:
    """The file name a run's events are written to, always one safe name in the target.

    ``run_id`` comes from the event, i.e. from whoever published to the broker.
    It is used as ``<run_id>.jsonl`` only when that is one safe path segment
    that does not start with ``.``; otherwise (absolute, ``..``, a separator,
    NUL, ...) the events go to ``_unsafe-<sha256(run_id)[:32]>.jsonl`` and the
    record keeps the original ``run_id`` inside it. An absolute or ``../``
    run_id once appended attacker JSON to any ``*.jsonl`` the user could write,
    such as the audit log (review trust-evidence-07).
    """
    name = f"{run_id}.jsonl"
    if is_safe_path_segment(name) and not name.startswith("."):
        return name
    digest = hashlib.sha256(run_id.encode("utf-8", "surrogateescape")).hexdigest()
    return f"_unsafe-{digest[:32]}.jsonl"


def _open_partition(target_dir: Path, name: str) -> IO[bytes]:
    """Create *name* in *target_dir* exclusively, never following a link."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target_dir / name, flags, 0o644)
    except FileExistsError as exc:
        raise RebuildError(
            f"{target_dir / name} already exists: rebuild into an empty directory, "
            "so each file holds exactly the events its digest describes"
        ) from exc
    return os.fdopen(fd, "wb")


def _existing_partitions(target_dir: Path) -> list[str]:
    if not target_dir.is_dir():
        return []
    return sorted(p.name for p in target_dir.iterdir() if p.name.endswith(".jsonl"))


def rebuild_from_events(
    events: Iterable[bytes],
    target_dir: Path,
    *,
    stream: str = DEFAULT_EVIDENCE_STREAM,
    subject: str = DEFAULT_EVIDENCE_SUBJECT,
) -> RebuildReport:
    """Route raw event payloads into per-run JSONL files under *target_dir*.

    Pure core of the rebuild: deterministic, no broker access. Events that
    are not JSON objects or carry no ``run_id`` are routed to the
    ``_unattributed`` partition rather than dropped (an auditor must see
    them); so are payloads that cannot be decoded (bad encoding, nesting too
    deep) and a ``run_id`` that is not valid Unicode text. ``seq`` fields, when
    present, must be strictly increasing per run. An ``event_id`` that two different
    events carry is reported in ``conflicting_event_ids``; both events are kept.

    Each run's file name comes from :func:`partition_file_name`, and every file
    is created exclusively: a target that already holds one raises
    :class:`RebuildError` rather than appending a second pass to it.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    hashers: dict[str, hashlib._Hash] = {}  # noqa: SLF001 - stdlib type alias
    ordered: dict[str, bool] = {}
    last_seq: dict[str, int] = {}
    handles: dict[str, IO[bytes]] = {}
    files: dict[str, str] = {}
    first_digest: dict[str, bytes] = {}
    conflicting: set[str] = set()

    try:
        for payload in events:
            run_id = UNATTRIBUTED
            seq: int | None = None
            try:
                record = json.loads(payload)
                if isinstance(record, dict):
                    run_id = str(record.get("run_id") or UNATTRIBUTED)
                    # A lone surrogate (a JSON escape such as \\ud800) names no file
                    # and cannot be written into the report.
                    run_id.encode("utf-8")
                    raw_seq = record.get("seq")
                    seq = int(raw_seq) if isinstance(raw_seq, int) else None
                    event_id = record.get("event_id")
                    if isinstance(event_id, str):
                        digest = hashlib.sha256(payload.rstrip(b"\n")).digest()
                        if first_digest.setdefault(event_id, digest) != digest:
                            # ascii(): a lone surrogate cannot be written into the report.
                            conflicting.add(
                                event_id if event_id.isascii() else ascii(event_id)
                            )
            except UnicodeEncodeError:
                run_id = UNATTRIBUTED
            except (ValueError, RecursionError):
                # One publisher's bad payload must not abort everyone's rebuild.
                pass
            fh = handles.get(run_id)
            if fh is None:
                name = partition_file_name(run_id)
                if name in files.values():  # pragma: no cover - a sha256 prefix collision
                    raise RebuildError(f"two run_ids map to partition {name}")
                fh = _open_partition(target_dir, name)
                handles[run_id] = fh
                files[run_id] = name
                counts[run_id] = 0
                hashers[run_id] = hashlib.sha256()
                ordered[run_id] = True
            line = payload if payload.endswith(b"\n") else payload + b"\n"
            fh.write(line)
            hashers[run_id].update(line)
            counts[run_id] += 1
            if seq is not None:
                if run_id in last_seq and seq <= last_seq[run_id]:
                    ordered[run_id] = False
                last_seq[run_id] = seq
    finally:
        for fh in handles.values():
            fh.close()

    runs = [
        RunDigest(
            run_id=run_id,
            events=counts[run_id],
            sha256=hashers[run_id].hexdigest(),
            order_preserved=ordered[run_id],
            partition_file=files[run_id],
        )
        for run_id in sorted(counts)
    ]
    return RebuildReport(
        stream=stream,
        subject=subject,
        events_replayed=sum(counts.values()),
        runs=runs,
        order_preserved=all(ordered.values()) if ordered else True,
        target_dir=str(target_dir),
        conflicting_event_ids=sorted(conflicting),
    )


class OffsetReplayRebuilder:
    """Drain a JetStream stream from offset 0 into per-run JSONL files."""

    def __init__(
        self,
        nats_url: str | None = None,
        stream: str | None = None,
        subject: str | None = None,
        batch_size: int = 500,
        idle_timeout_s: float = 5.0,
    ) -> None:
        self._nats_url = nats_url or os.environ.get(
            "NOVA_NATS_URL", "nats://localhost:4222"
        )
        self._stream = _setting(
            stream, "stream", "NOVA_NATS_STREAM", DEFAULT_EVIDENCE_STREAM, _stream_problem
        )
        self._subject = _setting(
            subject, "subject", "NOVA_NATS_SUBJECT", DEFAULT_EVIDENCE_SUBJECT, _subject_problem
        )
        self._batch_size = batch_size
        self._idle_timeout_s = idle_timeout_s

    async def drain(self) -> list[bytes]:
        """Replay every message in the stream from offset 0 (ephemeral pull).

        Only a fetch timeout ends the replay. Any other fetch error raises
        :class:`RebuildError`, so an interrupted replay never passes for a
        complete one.
        """
        try:
            import nats  # noqa: F401 — whether nats-py is installed
            from nats.errors import Error as NatsError
            from nats.js.api import ConsumerConfig, DeliverPolicy
            from nats.js.errors import NotFoundError
        except ImportError as exc:  # pragma: no cover - import guard
            raise RebuildError(
                "nats-py is required: pip install 'novafabric[scale]'"
            ) from exc

        payloads: list[bytes] = []
        try:
            nc = await connect_for_command(
                self._nats_url,
                connect_timeout=3,
                allow_reconnect=False,
                max_reconnect_attempts=1,
            )
        except UnusableNatsUrlError as exc:
            raise RebuildError(str(exc)) from exc
        except (NatsError, OSError, ValueError) as exc:
            raise RebuildError(
                f"broker unreachable at {redact_url_credentials(self._nats_url)}: "
                f"{type(exc).__name__}"
            ) from exc
        try:
            js = nc.jetstream()
            try:
                sub = await js.pull_subscribe(
                    self._subject,
                    stream=self._stream,
                    config=ConsumerConfig(deliver_policy=DeliverPolicy.ALL),
                )
            except NotFoundError as exc:
                # The ephemeral consumer is always created, so a 404 is the
                # stream: name it, never fall back to another stream.
                raise RebuildError(
                    stream_not_found_message(
                        self._stream, getattr(exc, "description", None)
                    )
                ) from exc
            except (NatsError, ValueError) as exc:
                raise RebuildError(
                    f"the replay of subject {self._subject!r} on stream "
                    f"{self._stream!r} could not start: {type(exc).__name__}: {exc}; "
                    "nothing was written"
                ) from exc
            try:
                while True:
                    try:
                        batch = await sub.fetch(
                            self._batch_size, timeout=self._idle_timeout_s
                        )
                    except (TimeoutError, asyncio.TimeoutError):
                        # nats-py's fetch timeouts (nats.errors.TimeoutError,
                        # FetchTimeoutError) subclass asyncio.TimeoutError: idle,
                        # so the stream is drained.
                        break
                    except Exception as exc:
                        # Any other failure (connection closed, API error) is a
                        # truncated replay. Reading it as "drained" reported a
                        # partial rebuild as a complete one, with clean digests.
                        raise RebuildError(
                            f"replay of stream {self._stream!r} failed after "
                            f"{len(payloads)} event(s): {type(exc).__name__}: {exc}; "
                            "nothing was written"
                        ) from exc
                    if not batch:
                        break
                    for msg in batch:
                        payloads.append(bytes(msg.data))
                        await msg.ack()
            finally:
                await sub.unsubscribe()
        finally:
            await nc.close()
        return payloads

    async def rebuild(self, target_dir: Path) -> RebuildReport:
        """Drain the buffer and materialize it under *target_dir*.

        Refuses (:class:`RebuildError`) a target that already holds ``*.jsonl``
        files before touching the broker.
        """
        existing = _existing_partitions(target_dir)
        if existing:
            raise RebuildError(
                f"{target_dir} already holds {len(existing)} partition file(s) "
                f"({existing[0]}, ...): rebuild into an empty directory"
            )
        events = await self.drain()
        return rebuild_from_events(
            events, target_dir, stream=self._stream, subject=self._subject
        )
