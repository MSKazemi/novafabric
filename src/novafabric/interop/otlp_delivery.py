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

"""Opt-in OTLP export with a bounded queue, bounded retry and a receipt (experimental).

It sends what :func:`novafabric.interop.otlp_export.export_capsule` sends, under
the same refusals, and adds:

- :class:`ExportQueue`: a bounded list of capsules waiting to be sent. It lives
  in memory, is sent only when :meth:`ExportQueue.drain` is called, and is lost
  with the process. There is no background thread.
- up to :data:`MAX_ATTEMPTS` sends of the same bytes when the receiver asks for
  one, cannot be reached or does not answer.
- one JSON receipt per delivery in a directory the caller names, never inside a
  capsule. It is written before the first send, so a process that dies mid-send
  leaves ``"outcome": "sending"``: delivery unknown.

A receipt is a local note of what the sender saw. It is not signed, not part of
the evidence and no proof of what the receiver stored. Delivery is not
exactly-once.
"""

from __future__ import annotations

import hashlib
import json
import math
import queue
import time
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from novafabric._capsule_manifest import MANIFEST_NAMES
from novafabric._safe_path import atomic_write_bytes
from novafabric.client._retry import RetryConfig, compute_backoff, parse_retry_after
from novafabric.interop.otlp_export import (
    ExportStatus,
    OtlpEncoding,
    OtlpExportError,
    _check_endpoint,
    _check_headers,
    _encoder,
    _label,
    _post,
    _prepare,
    _Reply,
    _wire_options,
)

#: Most sends of one request.
MAX_ATTEMPTS: Final = 5
#: Most capsules one queue may hold.
MAX_PENDING: Final = 1000
RECEIPT_VERSION: Final = 1
# The longest wait is this cap or a Retry-After, which the parser caps at 30 s.
_BACKOFF: Final = RetryConfig(backoff_base=0.5, backoff_max=8.0)
#: What marks a directory as a capsule, sealed or not.
_CAPSULE_MARKERS: Final = (*MANIFEST_NAMES, ".seal")

DeliveryStatus = ExportStatus | Literal["refused"]


class ExportQueueFullError(OtlpExportError):
    """The queue holds as many capsules as it may; this one was not added."""


class ReceiptWriteError(OtlpExportError):
    """The receipt could not be written. The fields say what had happened by then."""

    def __init__(
        self,
        message: str,
        *,
        status: DeliveryStatus,
        attempts: int,
        possibly_delivered: bool,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.attempts = attempts
        self.possibly_delivered = possibly_delivered


@dataclass(frozen=True)
class DeliveryResult:
    """What happened to one capsule.

    ``status`` is the last attempt's answer, or ``refused`` when the capsule was
    not sent at all. ``possibly_delivered`` is true when the receiver may hold
    the spans after any attempt: a clear refusal does not undo an earlier
    attempt that got no answer. ``skipped_lines`` counts the lines of the capsule's
    record streams that could not be read or are too long, for which no span was sent, and
    ``untimed_spans`` the spans sent without a start or an end time; both are ``None`` when
    ``error`` is set.
    """

    capsule_dir: Path
    status: DeliveryStatus
    attempts: int
    possibly_delivered: bool
    receipt_path: Path | None
    error: str | None = None
    skipped_lines: int | None = None
    untimed_spans: int | None = None


def _sleep(seconds: float) -> None:
    """Indirection point so tests can observe and skip the waits."""
    time.sleep(seconds)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True, repr=False)  # no repr: the headers usually hold a secret
class _Destination:
    endpoint: str
    headers: Mapping[str, str]
    receipt_dir: Path
    max_attempts: int
    timeout_s: float
    encoding: OtlpEncoding


def _destination(
    endpoint: str,
    *,
    allowed_hosts: Collection[str],
    receipt_dir: str | Path,
    headers: Mapping[str, str] | None,
    max_attempts: int,
    timeout_s: float,
    encoding: OtlpEncoding,
) -> _Destination:
    """Refuse anything unsafe or unbounded before a capsule is read."""
    _check_endpoint(endpoint)
    _check_headers(headers or {})
    host = urlsplit(endpoint).hostname
    # A bare string is a collection of characters, not of hosts.
    if isinstance(allowed_hosts, str) or host not in {h.lower() for h in allowed_hosts}:
        raise OtlpExportError(f"the endpoint host {host} is not in allowed_hosts")
    if not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise OtlpExportError(f"max_attempts must be from 1 to {MAX_ATTEMPTS}")
    if not (math.isfinite(timeout_s) and timeout_s > 0):
        raise OtlpExportError("timeout_s must be a positive number of seconds")
    _encoder(encoding)  # refused now, not once for each queued capsule
    return _Destination(
        endpoint, dict(headers or {}), Path(receipt_dir), max_attempts, timeout_s, encoding
    )


def _check_outside_capsules(receipt_dir: Path) -> None:
    """A capsule is never written to, this one or another, directly or by a link."""
    try:
        resolved = receipt_dir.resolve()
        for directory in (resolved, *resolved.parents):
            if any((directory / marker).exists() for marker in _CAPSULE_MARKERS):
                raise OtlpExportError(f"receipt_dir {receipt_dir} is inside a capsule")
    except (OSError, RuntimeError) as exc:  # RuntimeError: a link loop before 3.13
        raise OtlpExportError(f"cannot check receipt_dir {receipt_dir}: {exc}") from exc


def _origin(endpoint: str) -> str:
    """Scheme, host and port only: a path can carry a project or a token."""
    parts = urlsplit(endpoint)
    return f"{parts.scheme}://{parts.netloc}"


def _write_receipt(path: Path, receipt: Mapping[str, Any]) -> None:
    try:
        atomic_write_bytes(path, json.dumps(receipt, indent=2).encode("utf-8"), mode=0o600)
    except OSError as exc:
        attempts = receipt["attempts"]
        sent = any(attempt["status"] != "unreachable" for attempt in attempts)
        raise ReceiptWriteError(
            f"cannot write the delivery receipt {path}; "
            f"{'the request was sent' if sent else 'nothing was sent'}: {exc}",
            status=attempts[-1]["status"] if attempts else "refused",
            attempts=len(attempts),
            possibly_delivered=receipt["possibly_delivered"],
        ) from exc


def _may_have_arrived(reply: _Reply) -> bool:
    """Whether the receiver may hold the spans after this answer."""
    if reply.status in ("accepted", "partial", "unconfirmed"):
        return True
    # 429, 503 and a 4xx are refusals. A failing server or a gateway (500, 502,
    # 504) does not say whether the request was taken in first.
    return (
        reply.http_status is not None and reply.http_status >= 500 and reply.http_status != 503
    )


def _worth_resending(reply: _Reply) -> bool:
    # A status-less "unconfirmed" is a dropped or silent connection. A 200 with an
    # unreadable body also is "unconfirmed", but sending that again gains nothing.
    return reply.status in ("retryable", "unreachable") or (
        reply.status == "unconfirmed" and reply.http_status is None
    )


def _deliver(capsule_dir: Path, to: _Destination) -> DeliveryResult:
    prepared = _prepare(capsule_dir, _encoder(to.encoding))
    _check_outside_capsules(to.receipt_dir)
    delivery_id = uuid.uuid4().hex
    path = to.receipt_dir / f"{delivery_id}.json"
    attempts: list[dict[str, Any]] = []
    receipt: dict[str, Any] = {
        "receipt_version": RECEIPT_VERSION,
        "delivery_id": delivery_id,
        "run_id": _label(prepared.run_id),
        "seal_status": prepared.seal_status,
        "destination": _origin(to.endpoint),
        "request_sha256": hashlib.sha256(prepared.body).hexdigest(),
        "spans_sent": prepared.spans,
        "rejected_spans": 0,
        "outcome": "sending",
        "possibly_delivered": False,
        "possibly_duplicated": False,
        "attempts": attempts,
        "started_at": _now(),
        "finished_at": None,
    }
    _write_receipt(path, receipt)
    arrived = False
    while True:
        # The host was allowlisted by name; TLS verification binds the name to the peer.
        reply = _post(
            to.endpoint,
            to.headers,
            prepared.body,
            to.timeout_s,
            **_wire_options(to.encoding),
        )
        # A resend after an attempt that may have arrived can leave two copies.
        receipt["possibly_duplicated"] = receipt["possibly_duplicated"] or (
            arrived and _may_have_arrived(reply)
        )
        arrived = arrived or _may_have_arrived(reply)
        attempts.append({"at": _now(), "status": reply.status, "http_status": reply.http_status})
        receipt["possibly_delivered"] = arrived
        if not _worth_resending(reply) or len(attempts) >= to.max_attempts:
            break
        _write_receipt(path, receipt)
        _sleep(
            max(
                compute_backoff(_BACKOFF, len(attempts) - 1),
                parse_retry_after(reply.retry_after) or 0.0,
            )
        )
    receipt["outcome"] = reply.status
    receipt["rejected_spans"] = reply.rejected_spans
    receipt["finished_at"] = _now()
    _write_receipt(path, receipt)
    return DeliveryResult(
        capsule_dir=capsule_dir,
        status=reply.status,
        attempts=len(attempts),
        possibly_delivered=arrived,
        receipt_path=path,
        skipped_lines=prepared.skipped_lines,
        untimed_spans=prepared.untimed_spans,
    )


def deliver_capsule(
    capsule_dir: str | Path,
    endpoint: str,
    *,
    allowed_hosts: Collection[str],
    receipt_dir: str | Path,
    headers: Mapping[str, str] | None = None,
    max_attempts: int = 3,
    timeout_s: float = 10.0,
    encoding: OtlpEncoding = "json",
) -> DeliveryResult:
    """Send one capsule's call metadata, retrying, and keep a receipt.

    The host of *endpoint* must be one of *allowed_hosts*, and *receipt_dir* must
    not be inside a capsule. A delivery failure is reported in the result, not
    raised. *timeout_s* bounds each network step of each attempt.

    Raises:
        OtlpExportError: anything :func:`~novafabric.interop.otlp_export.export_capsule`
            refuses, a host that is not allowed, a limit out of range, or a
            receipt that cannot be written. The message of a receipt error says
            whether the request had left.
    """
    to = _destination(
        endpoint,
        allowed_hosts=allowed_hosts,
        receipt_dir=receipt_dir,
        headers=headers,
        max_attempts=max_attempts,
        timeout_s=timeout_s,
        encoding=encoding,
    )
    return _deliver(Path(capsule_dir), to)


class ExportQueue:
    """Capsules waiting to be sent to one destination. In memory, bounded, explicit.

    :meth:`submit` never blocks and never sends. :meth:`drain` sends in the
    caller's thread.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        allowed_hosts: Collection[str],
        receipt_dir: str | Path,
        headers: Mapping[str, str] | None = None,
        max_pending: int = 100,
        max_attempts: int = 3,
        timeout_s: float = 10.0,
        encoding: OtlpEncoding = "json",
    ) -> None:
        self._to = _destination(
            endpoint,
            allowed_hosts=allowed_hosts,
            receipt_dir=receipt_dir,
            headers=headers,
            max_attempts=max_attempts,
            timeout_s=timeout_s,
            encoding=encoding,
        )
        if not 1 <= max_pending <= MAX_PENDING:
            raise OtlpExportError(f"max_pending must be from 1 to {MAX_PENDING}")
        self._pending: queue.Queue[Path] = queue.Queue(maxsize=max_pending)

    def __len__(self) -> int:
        return self._pending.qsize()

    def submit(self, capsule_dir: str | Path) -> None:
        """Add a capsule.

        Raises:
            ExportQueueFullError: the queue is full. Nothing was added or dropped.
        """
        try:
            self._pending.put_nowait(Path(capsule_dir))
        except queue.Full:
            raise ExportQueueFullError(
                f"the export queue already holds {self._pending.maxsize} capsules"
            ) from None

    def drain(self) -> list[DeliveryResult]:
        """Send the capsules that were waiting when called, in order.

        A capsule that cannot be sent, or whose receipt cannot be written, is
        reported with its ``error`` and does not stop the others. Capsules
        submitted during the call wait for the next one.
        """
        results: list[DeliveryResult] = []
        for _ in range(self._pending.qsize()):
            try:
                capsule_dir = self._pending.get_nowait()
            except queue.Empty:
                break
            try:
                results.append(_deliver(capsule_dir, self._to))
            except ReceiptWriteError as exc:
                results.append(
                    DeliveryResult(
                        capsule_dir,
                        exc.status,
                        exc.attempts,
                        exc.possibly_delivered,
                        None,
                        error=str(exc),
                    )
                )
            except OtlpExportError as exc:
                results.append(
                    DeliveryResult(capsule_dir, "refused", 0, False, None, error=str(exc))
                )
        return results
