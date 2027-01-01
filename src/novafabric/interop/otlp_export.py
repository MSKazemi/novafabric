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

"""Opt-in export of one capsule to an OTLP/HTTP traces endpoint (experimental).

:func:`export_capsule` sends one ``ExportTraceServiceRequest`` to the URL the
caller names, with the headers the caller gives. Only
:mod:`novafabric.interop.otlp_delivery` (bounded queue, retry, receipt) builds
on this module. No environment variable turns either on or names a destination.
Langfuse is one such receiver; nothing here is specific to it.

The body is OTLP/HTTP JSON unless the caller asks for ``encoding="protobuf"``, which
needs the optional ``otlp`` extra. Both carry the same request.

Only call metadata is sent, at every capture level: the attributes in
:data:`_STRING_KEYS`, :data:`_COUNT_KEYS` and the finish reasons, plus span
names, ids, times and the recorded outcome word. Message content, tool arguments
and results are never read into the request. The capsule is only read.

The spans are a projection of the capsule, not evidence: the receiver can change
or drop them, and an ``accepted`` result says only that it replied with success.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, NamedTuple
from urllib.parse import urlsplit

import httpx

from novafabric import __version__
from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric.otel.content_bridge import redact_text
from novafabric.otel.content_gate import MAX_LABEL_CHARS, bound_name
from novafabric.otel.genai_emitter import (
    EmitLimitError,
    EmitLimits,
    StreamUnreadableError,
    emit_spans,
)
from novafabric.registry.runs_cache import run_id_of

#: How the request body is written. ``protobuf`` needs the ``otlp`` extra.
OtlpEncoding = Literal["json", "protobuf"]
_PROTOBUF_TYPE: Final = "application/x-protobuf"

#: Most spans one request may hold; there is no batching.
MAX_SPANS = 10_000
#: Longest line of a record stream that is read; a longer one is left out and counted.
MAX_LINE_BYTES = 16 * 1024 * 1024
#: Estimated memory of what is kept from the records: about 290,000 plain trace spans.
MAX_HELD_BYTES = 128 * 1024 * 1024
#: Largest request body sent.
MAX_REQUEST_BYTES = 4 * 1024 * 1024
_MAX_REPLY_BYTES: Final = 64 * 1024
#: Connect, send, wait for the headers, read the body: each may take the timeout once.
_STEPS: Final = 4
_MAX_FINISH_REASONS: Final = 64
#: The record files the spans are built from, besides the manifest.
_RECORD_STREAMS: Final = ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl")

#: Attributes sent when their value is a string.
_STRING_KEYS: Final = (
    "gen_ai.system",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.agent.id",
    "gen_ai.agent.name",
    "gen_ai.tool.name",
    "novafabric.mapping_version",
    "novafabric.semconv_maturity",
    "novafabric.severity_text",
    "novafabric.outcome",
    "novafabric.capture_mode",
)
#: Attributes sent when their value is a non-negative integer.
_COUNT_KEYS: Final = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "novafabric.severity_number",
)
_FINISH_REASONS_KEY: Final = "gen_ai.response.finish_reasons"
#: The attribute that names the thing a span is about, in order of preference.
_SUBJECT_KEYS: Final = ("gen_ai.tool.name", "gen_ai.agent.name", "gen_ai.request.model")

# OTLP/JSON writes enum fields as integers, not as their names.
_SPAN_KINDS: Final = {"SPAN_KIND_INTERNAL": 1, "SPAN_KIND_CLIENT": 3}
_STATUS_ERROR: Final = 2
_TIME_KEYS: Final = ("startTimeUnixNano", "endTimeUnixNano")

_RETRYABLE: Final = frozenset({429, 502, 503, 504})
_HEADER_NAME: Final = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_HEADER_VALUE: Final = re.compile(r"[\t\x20-\x7e]*")
_LOOPBACK: Final = re.compile(r"localhost|::1|127(\.\d{1,3}){3}")

ExportStatus = Literal[
    "accepted", "partial", "rejected", "retryable", "unreachable", "unconfirmed"
]


class OtlpExportError(Exception):
    """The export cannot be attempted: unusable capsule, endpoint, header or size."""


@dataclass(frozen=True)
class OtlpExportResult:
    """What happened to one request. Nothing is retried and nothing is written."""

    status: ExportStatus
    http_status: int | None
    spans_sent: int
    rejected_spans: int
    capsule_run_id: str
    seal_status: Literal["absent", "valid"]
    #: Lines of the capsule's record streams that could not be read, or are longer than
    #: :data:`MAX_LINE_BYTES`: no span was sent for them.
    skipped_lines: int = 0
    #: Spans sent without a start time, an end time or both: the capsule records none, or
    #: one that is not a time OTLP can carry. No time is made up for them.
    untimed_spans: int = 0


def _capsule_identity(capsule_dir: Path) -> tuple[str, Literal["absent", "valid"]]:
    """``(run id, seal status)``; refuses a broken or unreadable capsule."""
    from novafabric.compliance.export._seal_guard import seal_verdict  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import seal_status_of  # noqa: PLC0415

    try:
        # A seal that verifies but does not bind a stream read here would label
        # unsealed bytes "valid".
        present = [
            name
            for name in _RECORD_STREAMS
            if (capsule_dir / name).exists() or (capsule_dir / name).is_symlink()
        ]
        verdict = seal_verdict(capsule_dir, present)
        seal = seal_status_of(verdict)
        if verdict.reason == "seal_config_unusable":
            raise OtlpExportError(
                "the capsule's seal could not be checked, the NovaSeal configuration failed: "
                f"{verdict.detail}; not exporting it"
            )
        # Before the manifest, which a broken seal can make unreadable: this names the cause.
        if seal == "invalid":
            raise OtlpExportError(
                "the capsule seal does not verify or does not cover its records; not exporting it"
            )
        manifest = read_capsule_manifest(capsule_dir, operation="otlp-export")
        if manifest is None:
            raise OtlpExportError(f"{capsule_dir} is not a capsule: no manifest")
    except (OSError, CapsuleEntryError, CapsuleManifestError) as exc:
        raise OtlpExportError(f"cannot read capsule {capsule_dir}: {exc}") from exc
    return run_id_of(manifest.data, capsule_dir.name), seal


def _label(value: str) -> str:
    return bound_name(redact_text(value))


def _metadata(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """The allowlisted attributes whose values have the expected type.

    Capsule records are untrusted, so a map or list where an identifier belongs
    is dropped rather than serialised: it could hold message content.
    """
    kept: dict[str, Any] = {}
    for key in _STRING_KEYS:
        if isinstance(value := attributes.get(key), str):
            kept[key] = _label(value)
    for key in _COUNT_KEYS:
        value = attributes.get(key)
        if type(value) is int and 0 <= value < 2**63:
            kept[key] = value
    reasons = attributes.get(_FINISH_REASONS_KEY)
    if (
        isinstance(reasons, list)
        and len(reasons) <= _MAX_FINISH_REASONS
        and all(isinstance(r, str) and len(r) <= MAX_LABEL_CHARS for r in reasons)
    ):
        kept[_FINISH_REASONS_KEY] = [redact_text(r) for r in reasons]
    return kept


def _any_value(value: str | int | list[str]) -> dict[str, Any]:
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"arrayValue": {"values": [{"stringValue": item} for item in value]}}


def _key_values(attributes: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"key": key, "value": _any_value(value)} for key, value in attributes.items()]


def _wire_span(span: Mapping[str, Any]) -> dict[str, Any]:
    attributes = _metadata(span["attributes"])
    # Rebuilt from the filtered attributes: the emitter's name can embed a raw value.
    name = attributes.get("gen_ai.operation.name", "span")
    subject = next((attributes[k] for k in _SUBJECT_KEYS if k in attributes), None)
    wire: dict[str, Any] = {
        "traceId": span["traceId"],
        "spanId": span["spanId"],
        "name": bound_name(f"{name} {subject}" if subject else name),
        "kind": _SPAN_KINDS[span["kind"]],
        "attributes": _key_values(attributes),
    }
    if "parentSpanId" in span:
        wire["parentSpanId"] = span["parentSpanId"]
    # The emitter uses 0 for a time that was not recorded. OTLP times are unsigned
    # 64-bit, so one before 1970 or after 2554 cannot be sent either.
    for key in _TIME_KEYS:
        if 0 < span[key] < 2**64:
            wire[key] = str(span[key])
    if "status" in span:
        wire["status"] = {"code": _STATUS_ERROR, "message": span["status"]["message"]}
    return wire


def _request_for(capsule_dir: Path, skipped: dict[str, int] | None = None) -> dict[str, Any]:
    limits = EmitLimits(MAX_SPANS, line_bytes=MAX_LINE_BYTES, held_bytes=MAX_HELD_BYTES)
    try:
        spans = emit_spans(capsule_dir, capture_content=False, skipped=skipped, limits=limits)
    except EmitLimitError as exc:
        raise OtlpExportError(f"the capsule is too large: {exc}; nothing was exported") from exc
    except StreamUnreadableError as exc:
        raise OtlpExportError(f"cannot read the capsule: {exc}; nothing was exported") from exc
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": _key_values({"service.name": "novafabric"})},
                "scopeSpans": [
                    {
                        "scope": {"name": "novafabric", "version": __version__},
                        "spans": [_wire_span(span) for span in spans],
                    }
                ],
            }
        ]
    }


def build_trace_request(capsule_dir: str | Path) -> dict[str, Any]:
    """The request :func:`export_capsule` would send, for inspection. No network.

    Raises:
        OtlpExportError: not a capsule, a seal that fails or does not cover the records, a
            record stream that is there but cannot be read, too many spans, or records over
            :data:`MAX_HELD_BYTES`.
    """
    directory = Path(capsule_dir)
    _capsule_identity(directory)
    return _request_for(directory)


def _json_body(request: Mapping[str, Any]) -> bytes:
    return json.dumps(request, separators=(",", ":")).encode("utf-8")


def _protobuf_encoder() -> Callable[[Mapping[str, Any]], bytes]:
    """The binary writer of the same request. Imported here: the extra is optional."""
    try:
        from google.protobuf import json_format
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
    except ImportError as exc:
        raise OtlpExportError(
            "the protobuf encoding needs the otlp extra: pip install 'novafabric[otlp]'; "
            "nothing was sent"
        ) from exc

    def encode(request: Mapping[str, Any]) -> bytes:
        # OTLP/JSON writes ids as hex; protobuf's JSON mapping reads bytes as base64.
        for span in request["resourceSpans"][0]["scopeSpans"][0]["spans"]:
            for key in ("traceId", "spanId", "parentSpanId"):
                if key in span:
                    span[key] = base64.b64encode(bytes.fromhex(span[key])).decode("ascii")
        try:
            message = json_format.ParseDict(request, ExportTraceServiceRequest())
        except json_format.ParseError:
            raise ValueError("not an OTLP request") from None
        return bytes(message.SerializeToString())

    return encode


def _encoder(encoding: str) -> Callable[[Mapping[str, Any]], bytes]:
    """The writer for *encoding*, or a refusal before any capsule is read."""
    if encoding == "json":
        return _json_body
    if encoding == "protobuf":
        return _protobuf_encoder()
    raise OtlpExportError('the encoding must be "json" or "protobuf"')


def _check_endpoint(endpoint: str) -> None:
    """Refuse a URL that would send in clear off this machine or carry a secret."""
    try:
        parts = urlsplit(endpoint)
        host = parts.hostname
        _ = parts.port  # raises ValueError for a port that is not a number
    except ValueError as exc:
        raise OtlpExportError("the endpoint is not a valid URL") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise OtlpExportError("the endpoint must be an http or https URL with a host")
    if "@" in parts.netloc or parts.query or parts.fragment:
        raise OtlpExportError(
            "the endpoint must not hold credentials, a query or a fragment; pass headers"
        )
    if parts.scheme == "http" and not _LOOPBACK.fullmatch(host):
        raise OtlpExportError("the endpoint must use https unless it is on this machine")


def _check_headers(headers: Mapping[str, str]) -> None:
    for name, value in headers.items():
        if not _HEADER_NAME.fullmatch(name):
            raise OtlpExportError("a header name is not valid")
        # The value is often a secret, so it is never part of the message.
        # The HTTP library rejects outer whitespace only while sending, which would
        # read as "unconfirmed", that is, as possibly delivered.
        if not _HEADER_VALUE.fullmatch(value) or value != value.strip(" \t"):
            raise OtlpExportError(f"the value of header {name} cannot be sent")


def _read_reply(reply: bytes) -> tuple[ExportStatus, int]:
    """Status and rejected-span count for the body of a 200 reply."""
    try:
        body = json.loads(reply)
        partial = body.get("partialSuccess") or {}
        rejected = int(partial.get("rejectedSpans", 0))
    except (ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
        return "unconfirmed", 0
    return ("partial" if rejected > 0 else "accepted"), rejected


def _read_protobuf_reply(reply: bytes, content_type: str) -> tuple[ExportStatus, int]:
    """:func:`_read_reply` for a protobuf request.

    An accepted reply can be empty, so only the content type tells it from any other
    empty success.
    """
    if content_type.partition(";")[0].strip().lower() != _PROTOBUF_TYPE:
        return "unconfirmed", 0
    from google.protobuf.message import DecodeError
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceResponse,
    )

    try:
        body = ExportTraceServiceResponse.FromString(reply)
    except DecodeError:
        return "unconfirmed", 0
    rejected = int(body.partial_success.rejected_spans)
    return ("partial" if rejected > 0 else "accepted"), rejected


class _Reply(NamedTuple):
    status: ExportStatus
    http_status: int | None
    rejected_spans: int = 0
    retry_after: str | None = None


class _NoTimeLimit(Exception):
    """The computer has no thread or file handle left for a :class:`_TimeLimit`."""


class _TimeLimit:
    """Cuts one request's connection after *seconds*, whatever it is doing.

    The HTTP library's timeout is per read, so a reply sent a byte at a time would
    never end. The library names each new connection to its documented ``trace``
    extension.

    Raises:
        _NoTimeLimit: it cannot be set up. The request has not been sent, and is not
            sent without a limit.
    """

    def __init__(self, seconds: float) -> None:
        self._timer = threading.Timer(min(seconds, threading.TIMEOUT_MAX), self._cut)
        self._timer.daemon = True
        self._lock = threading.Lock()
        self._over = False
        self._connection: socket.socket | None = None

    def __enter__(self) -> _TimeLimit:
        try:
            self._timer.start()
        except RuntimeError as exc:  # no thread left
            raise _NoTimeLimit from exc
        return self

    def __exit__(self, *_: object) -> None:
        self._timer.cancel()
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def trace(self, event: str, info: Mapping[str, Any]) -> None:
        if event != "connection.connect_tcp.complete":
            return
        connected = info["return_value"]
        with self._lock:
            try:
                # A duplicate: starting TLS takes the library's socket object apart.
                self._connection = connected.get_extra_info("socket").dup()
            except OSError as exc:  # no file handle left
                connected.close()  # the library does not own it yet
                raise _NoTimeLimit from exc
        if self._over:
            self._cut()

    def _cut(self) -> None:
        with self._lock:
            self._over = True
            if self._connection is not None:
                with contextlib.suppress(OSError):  # the other side closed it already
                    self._connection.shutdown(socket.SHUT_RDWR)


def _post(
    endpoint: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout_s: float,
    *,
    protobuf: bool = False,
) -> _Reply:
    """Send once. No redirects, proxies or netrc: the caller's host is the only one.

    Once connected, it ends at most :data:`_STEPS` times *timeout_s* after it began.
    """
    merged = httpx.Headers(dict(headers))
    merged["content-type"] = _PROTOBUF_TYPE if protobuf else "application/json"
    merged["accept-encoding"] = "identity"
    status: int | None = None
    try:
        client = httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout_s)
    except OSError:  # it reads its CA file here: no file handle left, say
        return _Reply("unreachable", None)
    try:
        with (
            client,
            _TimeLimit(_STEPS * timeout_s) as limit,
            client.stream(
                "POST",
                endpoint,
                content=body,
                headers=merged,
                extensions={"trace": limit.trace},
            ) as response,
        ):
            status = response.status_code
            content_type = response.headers.get("content-type", "")
            if status in _RETRYABLE:
                return _Reply("retryable", status, retry_after=response.headers.get("retry-after"))
            if status != 200:
                return _Reply("rejected", status)
            reply = b""
            # The client's timeout is per read, so a slow drip would never end.
            deadline = time.monotonic() + timeout_s
            for chunk in response.iter_raw():
                reply += chunk
                if len(reply) > _MAX_REPLY_BYTES or time.monotonic() > deadline:
                    return _Reply("unconfirmed", status)
    except (httpx.ConnectError, httpx.ConnectTimeout, _NoTimeLimit):
        return _Reply("unreachable", None)
    except (httpx.HTTPError, httpx.InvalidURL):
        # Sent or partly sent, with no usable answer: delivery is unknown.
        return _Reply("unconfirmed", status)
    if protobuf:
        outcome, rejected = _read_protobuf_reply(reply, content_type)
    else:
        outcome, rejected = _read_reply(reply)
    return _Reply(outcome, status, rejected)


class _Prepared(NamedTuple):
    run_id: str
    seal_status: Literal["absent", "valid"]
    body: bytes
    spans: int
    skipped_lines: int
    untimed_spans: int


def _prepare(
    capsule_dir: Path, encode: Callable[[Mapping[str, Any]], bytes] = _json_body
) -> _Prepared:
    """The checked, size-bounded request for one capsule. Reads only; sends nothing."""
    skipped: dict[str, int] = {}
    try:
        run_id, seal = _capsule_identity(capsule_dir)
        request = _request_for(capsule_dir, skipped)
        body = encode(request)
    except (ValueError, OverflowError, RecursionError) as exc:
        # The type only, and not as the cause: the message can quote a record.
        raise OtlpExportError(
            f"a record of the capsule cannot be encoded ({type(exc).__name__})"
        ) from None
    if len(body) > MAX_REQUEST_BYTES:
        raise OtlpExportError(
            f"the request is {len(body)} bytes, over the limit of {MAX_REQUEST_BYTES}"
        )
    spans = request["resourceSpans"][0]["scopeSpans"][0]["spans"]
    untimed = sum(any(key not in span for key in _TIME_KEYS) for span in spans)
    return _Prepared(run_id, seal, body, len(spans), sum(skipped.values()), untimed)


def _wire_options(encoding: str) -> dict[str, bool]:
    """What :func:`_post` needs beyond a JSON request."""
    return {"protobuf": True} if encoding == "protobuf" else {}


def export_capsule(
    capsule_dir: str | Path,
    endpoint: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout_s: float = 10.0,
    encoding: OtlpEncoding = "json",
) -> OtlpExportResult:
    """Send the capsule's call metadata to *endpoint*, once.

    *endpoint* is the full traces URL; no path is appended. A delivery failure is
    reported in ``status``, not raised. *encoding* ``"protobuf"`` sends the same request
    as binary OTLP, for a receiver that takes no JSON.

    Raises:
        OtlpExportError: not a capsule, a seal that fails, does not cover the records
            or could not be checked (NovaSeal configuration), a record stream that is
            there but cannot be read, unsafe endpoint or header, or a request over
            :data:`MAX_SPANS`, :data:`MAX_HELD_BYTES` or :data:`MAX_REQUEST_BYTES`,
            an unknown encoding, or ``protobuf`` without the ``otlp`` extra.
            Nothing has been sent.
    """
    _check_endpoint(endpoint)
    _check_headers(headers or {})
    prepared = _prepare(Path(capsule_dir), _encoder(encoding))
    reply = _post(
        endpoint, headers or {}, prepared.body, timeout_s, **_wire_options(encoding)
    )
    return OtlpExportResult(
        status=reply.status,
        http_status=reply.http_status,
        spans_sent=prepared.spans,
        rejected_spans=reply.rejected_spans,
        capsule_run_id=_label(prepared.run_id),
        seal_status=prepared.seal_status,
        skipped_lines=prepared.skipped_lines,
        untimed_spans=prepared.untimed_spans,
    )
