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

"""OTel GenAI canonical-span emitter (NF-032, ADR-0098).

Maps an **already-captured** capsule outward to OTel GenAI ``gen_ai.*`` spans — the
portable form of a run. The capsule's ``model-calls.jsonl`` already stores the OTel
GenAI semconv attributes (``gen_ai.request.model`` etc.), so this emitter wraps each
record in an OTLP-shaped span envelope and adds the two NovaFabric markers every span
carries:

- ``novafabric.mapping_version`` — the mapping-table version, so a consumer can tell
  which capsule↔OTLP mapping produced the span (R3);
- ``novafabric.semconv_maturity`` — ``development`` on agent/framework/tool spans (the
  OTel GenAI agent spans are Development-status in early 2026), ``stable`` on LLM client
  spans (R4). Honest labeling — no claim that agent spans are Stable.

Message/choice **content** is omitted by default; only when ``capture_content=True`` is
it routed through the ADR-0009 redaction gate by :mod:`novafabric.otel.content_bridge`.
Nothing is invented: a span exists only for the run, a recorded model/tool call, or a
``trace.jsonl`` span that one of those calls names as an ancestor (``parent_span_id``).

**Severity projection (ADR-0127 P4, experimental).** When a recorded model/tool call
carries a canonical ``log_level``, its span gains the OTel logs ``SeverityNumber``
projection as two additive attributes — :data:`SEVERITY_NUMBER_ATTR` and
:data:`SEVERITY_TEXT_ATTR` (``debug``→5/``DEBUG``, ``info``→9/``INFO``,
``warn``→13/``WARN``, ``error``→17/``ERROR``). OTel semantic conventions define no
span-level severity attribute (``SeverityNumber``/``SeverityText`` are log-record
fields), so per the OTel attribute-naming rules the pair is namespaced under the
``novafabric.`` prefix and mirrors the OTLP log field names. A record without a level —
or with an out-of-domain value — gets neither attribute: absence is never projected
as ``INFO`` (no fabricated severity).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_file,
    open_capsule_member_or_none,
    read_capsule_member_or_none,
)
from novafabric.capture.log_level import InvalidLogLevelError, to_otel_severity
from novafabric.capture.record_roles import classify_model_calls, role_projection
from novafabric.cost.pricing_catalog import measured_tokens
from novafabric.otel.content_bridge import bridge_messages

#: version of the capsule ↔ OTel GenAI mapping table (R3).
MAPPING_VERSION = "1.0.0"

#: Span attribute carrying the OTel ``SeverityNumber`` projection of ``log_level``.
SEVERITY_NUMBER_ATTR = "novafabric.severity_number"
#: Span attribute carrying the OTel ``SeverityText`` projection of ``log_level``.
SEVERITY_TEXT_ATTR = "novafabric.severity_text"

_MATURITY_STABLE = "stable"
_MATURITY_DEV = "development"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_READ_BYTES = 64 * 1024

_Kept = TypeVar("_Kept")


def _hex(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:n]


def run_span_ids(run_id: str) -> tuple[str, str]:
    """``(trace_id, span_id)`` of the ``invoke_agent`` span emitted for *run_id*."""
    return _hex(run_id, 32), _hex(f"{run_id}:agent", 16)


def _unix_nano(ts: Any) -> int:
    """ISO-8601 timestamp → Unix nanoseconds; 0 when absent/unparseable."""
    if not ts or not isinstance(ts, str):
        return 0
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()  # a naive time is local, as timestamp() reads it
    except (ValueError, OverflowError):
        return 0
    # Integer arithmetic: seconds since 1970 as a float, times 1e9, landed just
    # under half of all microsecond times, so a re-import truncated them by 1 us.
    since = dt - _EPOCH
    return (since.days * 86_400 + since.seconds) * 1_000_000_000 + since.microseconds * 1000


class StreamUnreadableError(Exception):
    """A record stream is there, but it cannot be opened or read to its end."""


class EmitLimitError(Exception):
    """The spans of a capsule need more than the caller's :class:`EmitLimits`."""


@dataclass(frozen=True)
class EmitLimits:
    """What :func:`emit_spans` may hold. The streams can have any size.

    With limits, a stream that is there but cannot be read is an error, not an empty one:
    who gets the spans has no log to see it in.
    """

    #: Spans emitted, the root included.
    spans: int
    #: Longest line parsed. A longer one is left out and counted as skipped.
    line_bytes: int
    #: Estimated memory of what is kept from the records of all streams together.
    held_bytes: int


class _Streams:
    """The record streams of one capsule, read a line at a time within *limits*."""

    def __init__(
        self, capsule_dir: Path, limits: EmitLimits | None, skipped: dict[str, int] | None
    ) -> None:
        self._capsule_dir = capsule_dir
        self._limits = limits
        self._skipped = skipped
        self._held = 0

    def check_spans(self, count: int) -> None:
        if self._limits is not None and count > self._limits.spans:
            raise EmitLimitError(f"it makes more than {self._limits.spans} spans")

    def records(self, name: str, keep: Callable[[dict[str, Any]], _Kept]) -> Iterator[_Kept]:
        """What *keep* takes from each JSON-object record of stream *name*.

        Opened without following a link and refused if it is not a regular file, the same
        as ``capsule.yaml`` and :mod:`novafabric.capture.record_roles`: the emitter
        runs after the post-workload sweep, so a link or FIFO planted at the name by a
        process the workload left running would otherwise be read into the sealed span
        file (or block the capture forever). A refused stream reads as no records and is
        logged by :func:`open_capsule_member_or_none`; with limits it raises
        :class:`StreamUnreadableError`. A line that is not a JSON object
        is skipped like a malformed one: it is not a call record. *skipped* gets the number
        of those lines under the stream's name, when there are any.
        """
        handle = self._open(name)
        if handle is None:
            return
        unread = 0
        with handle:
            for line in self._lines_of(name, handle):
                if line is not None and not line.strip():
                    continue
                try:
                    record = None if line is None else json.loads(line.strip())
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    kept = keep(record)
                    self._hold(name, kept)
                    yield kept
                else:
                    unread += 1
        if unread and self._skipped is not None:
            self._skipped[name] = unread

    def _open(self, name: str) -> BinaryIO | None:
        if self._limits is None:
            return open_capsule_member_or_none(self._capsule_dir / name, operation="GenAI emitter")
        try:
            return open_capsule_file(self._capsule_dir, name, operation="GenAI emitter")
        except FileNotFoundError:
            return None
        except (OSError, CapsuleEntryError) as exc:
            raise StreamUnreadableError(f"{name} cannot be opened: {exc}") from exc

    def _lines_of(self, name: str, handle: BinaryIO) -> Iterator[str | None]:
        if self._limits is None:
            yield from _lines(handle, None)
            return
        try:
            yield from _lines(handle, self._limits.line_bytes)
        except OSError as exc:
            raise StreamUnreadableError(f"{name} cannot be read to its end: {exc}") from exc

    def _hold(self, name: str, kept: object) -> None:
        if self._limits is None:
            return
        text = json.dumps(kept)
        # An empty list or a short string takes about this much more than its JSON text.
        values = text.count(",") + text.count("[") + text.count("{")
        self._held += len(text) + 64 * values
        if self._held > self._limits.held_bytes:
            raise EmitLimitError(
                f"its records, up to those of {name}, need more than "
                f"{self._limits.held_bytes} bytes of memory"
            )


def _lines(handle: BinaryIO, most: int | None) -> Iterator[str | None]:
    """The lines of *handle*, one at a time; ``None`` for one over *most* bytes.

    ``\\n``, ``\\r\\n`` and ``\\r`` end a line, as in :func:`novafabric._lines.split_lines`.
    A ``\\r\\n`` cut by the read size gives an empty line more, which no reader here counts.
    """
    line = bytearray()
    over = False  # the rest of a line over *most* is read past without holding it
    while piece := handle.readline(_READ_BYTES):
        *ended, rest = piece.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        for text in ended:
            line += text
            over = over or (most is not None and len(line) > most)
            yield None if over else line.decode("utf-8", errors="replace")
            line.clear()
            over = False
        line += rest
        if over or (most is not None and len(line) > most):
            over = True
            line.clear()
    if line or over:
        yield None if over else line.decode("utf-8", errors="replace")


def _pick(record: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: record[key] for key in keys if key in record}


#: Read from every call record. What a stream holds besides, such as the prompts and the
#: results, is dropped line by line.
_CALL_KEYS = ("parent_span_id", "started_at", "finished_at", "status", "log_level")
_MODEL_ATTRIBUTES = (
    "gen_ai.system",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.response.finish_reasons",
)


def _trace_fields(record: dict[str, Any]) -> dict[str, Any]:
    return _pick(record, ("span_id", "name", *_CALL_KEYS))


def _tool_fields(record: dict[str, Any]) -> dict[str, Any]:
    return _pick(record, ("tool_name", *_CALL_KEYS))


def _model_fields(record: dict[str, Any]) -> dict[str, Any]:
    return _pick(record, (*_MODEL_ATTRIBUTES, *_CALL_KEYS)) | {"tokens": measured_tokens(record)}


def _severity_attributes(record: dict[str, Any]) -> dict[str, Any]:
    """OTel ``SeverityNumber``/``SeverityText`` span attributes for *record*.

    Empty when the record carries no ``log_level`` or an out-of-domain one —
    the emitter is fail-open and never fabricates a severity (ADR-0127 P4).
    """
    level = record.get("log_level")
    if level is None:
        return {}
    try:
        severity = to_otel_severity(level)
    except InvalidLogLevelError:
        return {}
    return {SEVERITY_NUMBER_ATTR: severity.number, SEVERITY_TEXT_ATTR: severity.text}


#: Span attribute with the ``capture_mode`` of a capsule that NovaFabric did not capture
#: itself, such as ``otel-import``. Without it the claims of another tool, sent on, would
#: read as something NovaFabric saw. It is on every span: a receiver can show one alone.
CAPTURE_MODE_ATTR = "novafabric.capture_mode"
#: The modes NovaFabric records while the program runs.
_OWN_CAPTURE_MODES = ("cli-wrapper", "sdk-decorator")


#: Span attribute saying that the outcome recorded for a run or call was
#: ``partial``. OTel has no such span status, so without it an importer reads the
#: unset status as success.
OUTCOME_ATTR = "novafabric.outcome"


def _outcome_attributes(value: Any) -> dict[str, Any]:
    """:data:`OUTCOME_ATTR` for a ``partial`` outcome; empty otherwise."""
    return {OUTCOME_ATTR: value} if value == "partial" else {}


def _status_fields(value: Any, failures: tuple[str, ...]) -> dict[str, Any]:
    """The span ``status`` for a recorded outcome; empty (OTel *unset*) otherwise.

    Without it a failed or denied call reads as successful downstream. The message is
    the schema's outcome word, never the recorded error text.
    """
    if value not in failures:
        return {}
    return {"status": {"code": "STATUS_CODE_ERROR", "message": value}}


#: Call outcomes in the tool-call and model-call schemas that mean it did not succeed.
_CALL_FAILURES = ("error", "timeout", "denied")
#: The same for the run outcome in the capsule manifest.
_RUN_FAILURES = ("failure", "aborted")


def _span(
    *,
    name: str,
    kind: str,
    trace_id: str,
    span_id: str,
    parent_span_id: str | None,
    start: Any,
    end: Any,
    attributes: dict[str, Any],
) -> dict[str, Any]:
    span: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "traceId": trace_id,
        "spanId": span_id,
        "startTimeUnixNano": _unix_nano(start),
        "endTimeUnixNano": _unix_nano(end),
        "attributes": {
            **attributes,
            "novafabric.mapping_version": MAPPING_VERSION,
        },
    }
    if parent_span_id:
        span["parentSpanId"] = parent_span_id
    return span


class _ParentSpans:
    """The recorded ``trace.jsonl`` spans between the run and its calls.

    A span is emitted only when a call descends from it. The ``invoke_agent`` span
    stands for the run's own parentless span, and takes the place of a parent that
    is not recorded or that closes a cycle (``trace.jsonl`` is untrusted).
    """

    def __init__(
        self, records: Iterable[dict[str, Any]], *, run_id: str, root: Any,
        trace_id: str, agent_span_id: str, check_spans: Callable[[int], None],
    ) -> None:
        self._recorded: dict[str, dict[str, Any]] = {
            rec["span_id"]: rec
            for rec in records
            if isinstance(rec.get("span_id"), str)
            and isinstance(rec.get("parent_span_id"), str)
            and rec["span_id"] != root
        }
        self._run_id = run_id
        self._trace_id = trace_id
        self._agent_span_id = agent_span_id
        self._check_spans = check_spans
        self._ids: dict[str, str] = {}
        self.spans: list[dict[str, Any]] = []

    def span_id_for(self, parent: Any) -> str:
        """The emitted id a call recorded under *parent* hangs from."""
        chain: dict[str, None] = {}  # insertion-ordered, and a set for cycles
        while (
            isinstance(parent, str)
            and parent in self._recorded
            and parent not in self._ids
            and parent not in chain
        ):
            chain[parent] = None
            parent = self._recorded[parent]["parent_span_id"]
        above = self._ids.get(parent) if isinstance(parent, str) else None
        above = above or self._agent_span_id
        for recorded_id in reversed(chain):
            rec = self._recorded[recorded_id]
            span = _span(
                name=str(rec.get("name") or "span"),
                kind="SPAN_KIND_INTERNAL",
                trace_id=self._trace_id,
                span_id=_hex(f"{self._run_id}:span:{recorded_id}", 16),
                parent_span_id=above,
                start=rec.get("started_at"),
                end=rec.get("finished_at"),
                attributes={"novafabric.semconv_maturity": _MATURITY_DEV},
            )
            span.update(_status_fields(rec.get("status"), ("error",)))
            self.spans.append(span)
            self._check_spans(len(self.spans))
            above = self._ids[recorded_id] = span["spanId"]
        return above


def emit_spans(
    capsule_dir: str | Path,
    *,
    capture_content: bool = False,
    skipped: dict[str, int] | None = None,
    limits: EmitLimits | None = None,
) -> list[dict[str, Any]]:
    """Emit OTLP-shaped OTel GenAI spans for a stored capsule (NF-032).

    Returns a root ``invoke_agent`` span followed by one ``chat`` client span per
    recorded model call and one ``execute_tool`` span per recorded tool call, then the
    ``trace.jsonl`` spans those calls descend from, so the recorded parent links
    survive (a parent that is not a recorded span falls back to the root). With
    ``capture_content`` false (default) no message/choice content is attached (R7 of the
    content-opt-in gate); when true, content is redacted+bounded via the content bridge.
    Model/tool spans whose record carries a ``log_level`` also get the OTel severity
    projection (:data:`SEVERITY_NUMBER_ATTR`, :data:`SEVERITY_TEXT_ATTR`); absent level →
    neither attribute. Every span of a capsule that NovaFabric did not capture itself
    carries :data:`CAPTURE_MODE_ATTR`.

    *skipped*, when given, gets per record stream the number of lines that are not a JSON
    object and so have no span (a stream read completely is not listed).

    The streams are read a line at a time and only what a span needs is kept. *limits*
    also bounds that, for a caller that sends the spans on: a line over its limit is
    left out and counted in *skipped*.

    Raises:
        EmitLimitError: the spans, or what is kept for them, are over *limits*.
        StreamUnreadableError: *limits* is given, and a stream that is there cannot be opened
            or read to its end.
    """
    capsule_dir = Path(capsule_dir)
    streams = _Streams(capsule_dir, limits, skipped)
    manifest: dict[str, Any] = {}
    manifest_path = capsule_dir / "capsule.yaml"
    if manifest_path.exists():
        try:
            capsule_text = (
                read_capsule_member_or_none(manifest_path, operation="GenAI emitter") or ""
            )
            loaded = _bounded_yaml.safe_load(capsule_text) or {}
            # A manifest that is not a mapping carries no run fields; reading one
            # as a dict would raise below and lose every span, not just the root's.
            manifest = loaded if isinstance(loaded, dict) else {}
        except Exception:  # noqa: BLE001 - fail-open
            manifest = {}

    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    run_id = run_id_of(manifest, capsule_dir.name)
    trace_id, agent_span_id = run_span_ids(run_id)
    agent_name = str(manifest.get("agent_name") or manifest.get("model") or "agent")

    spans: list[dict[str, Any]] = [
        _span(
            name=f"invoke_agent {agent_name}",
            kind="SPAN_KIND_INTERNAL",
            trace_id=trace_id,
            span_id=agent_span_id,
            parent_span_id=None,
            start=manifest.get("created_at"),
            end=manifest.get("finished_at"),
            attributes={
                "gen_ai.system": str(manifest.get("provider", "novafabric")),
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.id": run_id,
                "gen_ai.agent.name": agent_name,
                "novafabric.semconv_maturity": _MATURITY_DEV,
            },
        )
    ]
    spans[0].update(_status_fields(manifest.get("status"), _RUN_FAILURES))
    spans[0]["attributes"].update(_outcome_attributes(manifest.get("status")))

    parents = _ParentSpans(
        streams.records("trace.jsonl", _trace_fields),
        run_id=run_id,
        root=manifest.get("trace_root_span_id"),
        trace_id=trace_id,
        agent_span_id=agent_span_id,
        check_spans=streams.check_spans,
    )

    # LLM client spans (Stable semconv) from model-calls.jsonl -- one span per
    # logical call (ADR-0305: transport records are wire attempts, not calls).
    content = ("gen_ai.request.messages",) if capture_content else ()
    read = list(
        streams.records(
            "model-calls.jsonl",
            lambda rec: (role_projection(rec), _model_fields(rec) | _pick(rec, content)),
        )
    )
    roles = classify_model_calls([projection for projection, _ in read])
    model_calls = [rec for (_, rec), role in zip(read, roles) if role.counts]
    streams.check_spans(len(spans) + len(model_calls))
    for i, rec in enumerate(model_calls):
        attrs = _pick(rec, _MODEL_ATTRIBUTES)
        # Omitted when unreported: a receiver would read 0 as a measurement.
        for name, count in zip(("input_tokens", "output_tokens"), rec["tokens"]):
            if count is not None:
                attrs[f"gen_ai.usage.{name}"] = count
        attrs.setdefault("gen_ai.operation.name", "chat")
        attrs["novafabric.semconv_maturity"] = _MATURITY_STABLE
        attrs.update(_severity_attributes(rec))
        attrs.update(_outcome_attributes(rec.get("status")))
        messages = bridge_messages(rec.get("gen_ai.request.messages"), enabled=capture_content)
        if messages is not None:
            attrs["gen_ai.request.messages"] = messages
        spans.append(
            _span(
                name=f"chat {attrs.get('gen_ai.request.model', 'model')}",
                kind="SPAN_KIND_CLIENT",
                trace_id=trace_id,
                span_id=_hex(f"{run_id}:model:{i}", 16),
                parent_span_id=parents.span_id_for(rec.get("parent_span_id")),
                start=rec.get("started_at"),
                end=rec.get("finished_at"),
                attributes=attrs,
            )
        )
        spans[-1].update(_status_fields(rec.get("status"), _CALL_FAILURES))

    # Tool/framework spans (Development semconv) from tool-calls.jsonl.
    for i, rec in enumerate(streams.records("tool-calls.jsonl", _tool_fields)):
        streams.check_spans(len(spans) + 1)
        tool_name = str(rec.get("tool_name", "tool"))
        spans.append(
            _span(
                name=f"execute_tool {tool_name}",
                kind="SPAN_KIND_INTERNAL",
                trace_id=trace_id,
                span_id=_hex(f"{run_id}:tool:{i}", 16),
                parent_span_id=parents.span_id_for(rec.get("parent_span_id")),
                start=rec.get("started_at"),
                end=rec.get("finished_at"),
                attributes={
                    "gen_ai.system": str(manifest.get("provider", "novafabric")),
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": tool_name,
                    "novafabric.semconv_maturity": _MATURITY_DEV,
                    **_severity_attributes(rec),
                },
            )
        )
        spans[-1].update(_status_fields(rec.get("status"), _CALL_FAILURES))

    spans.extend(parents.spans)
    streams.check_spans(len(spans))
    capture_mode = manifest.get("capture_mode")
    if capture_mode is not None and capture_mode not in _OWN_CAPTURE_MODES:
        for span in spans:
            span["attributes"][CAPTURE_MODE_ATTR] = str(capture_mode)
    return spans
