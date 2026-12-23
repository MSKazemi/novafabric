"""Normalise recorded OTLP/protobuf exports so that a second run writes the same bytes.

Used by the NVIDIA fixture generators only; no test imports it. Ids and times
are run-specific, so they are replaced by their order of first appearance and
their rank. Attributes are sorted by key. Everything else is what the producer
serialised.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_HEX32 = re.compile(r"\b[0-9a-f]{32}\b")
_BASE_NANOS = 1_767_225_600 * 1_000_000_000  # 2026-01-01T00:00:00Z


class _Ids:
    def __init__(self) -> None:
        self.seen: dict[Any, int] = {}

    def number(self, value: Any) -> int:
        return self.seen.setdefault(value, len(self.seen) + 1)


def normalise(bodies: Iterable[bytes]) -> bytes:
    """Merge the request *bodies* of one run into one normalised request."""
    request = ExportTraceServiceRequest()
    for body in bodies:
        part = ExportTraceServiceRequest()
        part.ParseFromString(body)
        request.resource_spans.extend(part.resource_spans)

    scopes = [sc for r in request.resource_spans for sc in r.scope_spans]
    spans = [s for sc in scopes for s in sc.spans]
    times = sorted(
        {t for s in spans for t in (s.start_time_unix_nano, s.end_time_unix_nano)}
        | {e.time_unix_nano for s in spans for e in s.events}
    )
    rank = {t: _BASE_NANOS + i * 1_000_000 for i, t in enumerate(times)}
    traces, span_ids, uuids, hexes = _Ids(), _Ids(), _Ids(), _Ids()

    def text(value: str) -> str:
        value = _UUID.sub(lambda m: f"00000000-0000-4000-8000-{uuids.number(m[0]):012d}", value)
        return _HEX32.sub(lambda m: f"{hexes.number(m[0]):032x}", value)

    def attributes(items: Any, started: int) -> None:
        ordered = sorted(items, key=lambda a: a.key)
        for item in ordered:
            if item.value.HasField("string_value"):
                if item.key == "request.id":
                    item.value.string_value = f"{1:016x}"
                else:
                    item.value.string_value = text(item.value.string_value)
            elif item.key == "nat.event_timestamp":
                item.value.double_value = started / 1e9
        copies = [type(a)() for a in ordered]
        for copy, item in zip(copies, ordered, strict=True):
            copy.CopyFrom(item)
        del items[:]
        items.extend(copies)

    for resource in request.resource_spans:
        attributes(resource.resource.attributes, _BASE_NANOS)
    for span in spans:
        span.trace_id = traces.number(span.trace_id).to_bytes(16, "big")
        span.span_id = span_ids.number(span.span_id).to_bytes(8, "big")
        span.start_time_unix_nano = rank[span.start_time_unix_nano]
        span.end_time_unix_nano = rank[span.end_time_unix_nano]
    for span in spans:  # parents after every span has its number
        if span.parent_span_id:
            span.parent_span_id = span_ids.number(span.parent_span_id).to_bytes(8, "big")
        attributes(span.attributes, span.start_time_unix_nano)
        for event in span.events:
            event.time_unix_nano = rank[event.time_unix_nano]
            attributes(event.attributes, event.time_unix_nano)
    return request.SerializeToString(deterministic=True)


def write_manifest(dest: Path, producer: dict[str, Any], files: dict[str, bytes]) -> None:
    for name, data in files.items():
        (dest / name).write_bytes(data)
    manifest = {
        "producer": producer,
        "sha256": {n: "sha256:" + hashlib.sha256(d).hexdigest() for n, d in files.items()},
    }
    (dest / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
