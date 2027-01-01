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

"""OTLP/HTTP JSON → run-capsule ingest for OTel GenAI spans (NF-034, ADR-0098).

The inbound half of the ADR-0098 canonical vocabulary. :mod:`genai_emitter` maps
a capsule *outward* to OTel GenAI spans; this module maps an OTLP/HTTP **JSON**
``ExportTraceServiceRequest``-shaped payload (``resourceSpans`` → ``scopeSpans``
→ ``spans``) *back* into capsule event dicts (``model-calls.jsonl`` /
``tool-calls.jsonl``) and writes them into a minimal valid run capsule — so
agents instrumented with vanilla OTel GenAI SDKs can land evidence in NovaFabric
without the capture orchestrator.

Honesty rules (ADR-0021 §4, ADR-0009):

- Only spans carrying at least one ``gen_ai.*`` attribute, or one that a translation
  (:mod:`~novafabric.otel.openinference`, :mod:`~novafabric.otel.langfuse_spans`) maps to
  one, become capsule events; every other span is counted as skipped — never guessed at.
- OTLP content defaults (:mod:`novafabric.otel.content_gate`): by default,
  ingest keeps span structure and keyed digests and withholds message content.
  Message/choice content, tool arguments and results, unknown non-numeric
  values and the span status message are described under the event's
  ``otlp.content_withheld`` key (type, counts, roles, sizes and a keyed
  ``digest`` block) and their keys enumerated in ``withheld_keys``.
  ``NOVA_CAPTURE_LEVEL=forensic`` (or ``air_gapped``) stores the values and
  lists their digests under ``otlp.content_digests``. Content is carried over
  only when present in the span; nothing is fabricated.
- A scope block whose ``schemaUrl`` is not :data:`SCHEMA_URL`, or that has none, is
  read with the same names; the capsule's metadata says so.
- A model span's Langfuse prompt name and version (``content_gate.SOURCE_PROMPT_KEYS``)
  are carried under ``otlp.unmapped`` as the sender stated them. Nothing checks them.
- Unknown ``gen_ai.*`` / ``novafabric.*`` attributes that are kept are carried
  under the event's ``otlp.unmapped`` key and enumerated in the result;
  attributes of any other namespace are dropped but their keys are enumerated, and
  so are content keys on a tool or agent span, which no record carries. The capsule
  and the route's response count them and list the keys, redacted and bounded.
- A file or protobuf export over :data:`MAX_OTLP_TRACES_BYTES` is refused before it
  is parsed (:func:`read_otlp_export`). An export of more than :data:`MAX_SPANS`
  spans or :data:`MAX_ELEMENTS` list items is refused too: a protobuf one before it
  is decoded, a JSON one before any of its spans is read.
- A NeMo Guardrails rail span or an OpenInference ``GUARDRAIL`` span that
  blocked, failed, or does not say it passed becomes a ``GuardrailEvaluated``
  record in ``guardrail_events.jsonl`` (names, a rail's type and outcome only),
  and the run is ``partial`` (``guardrail_blocked``,
  ``guardrail_outcome_unknown``). Checks that report a pass, and action spans,
  are only counted.
- A span's ``agenticrun.uid``, ``name``, ``namespace`` and ``phase`` are kept in the
  call's ``extensions["io.novafabric.agentic_run"]``, and every uid in
  ``metadata.otlp.agentic_run_uids``. An ``agenticrun.approval.completed`` span event
  that says ``Approved`` or ``Denied`` becomes a ``human_approvals.jsonl`` record.
  Both are the sender's claim; nothing checks them, and the record says
  ``stated_by: otlp-sender``, so no report counts it as an approval.
- ``success`` is never recorded for a failed or unknown outcome. A call whose span
  failed is ``error``; one whose span has no usable end time or an unrecognised
  status is ``partial`` (model) or ``error`` (tool, whose schema has no
  ``partial``) with ``error.type: OTLPOutcomeUnknown``. The run is ``partial``,
  with fixed codes in ``metadata.otlp.status_reasons``, when any span in the
  export failed, the export shows that something is missing, repeated, mixed or
  unreadable, or nothing in it says who sent a span (see :class:`_TraceCheck`). A span
  the exporter left out without a trace of it cannot be noticed.
- Span events (but for their severity) and span links are not recorded; the capsule
  says how many there were.
- A span delivered again unchanged, by the same sender, in one request is one call, and
  the copies are counted. Spans that share an id and differ are all kept and marked: ingest has
  no ground to choose one (:func:`_drop_repeats`).
- When one capsule holds several traces, ``trace.jsonl`` gets a span per trace and
  each call's ``parent_span_id`` names it, so the runs can be told apart.
- The manifest names the instrumentation scopes that sent the spans and whether
  their versions were tested against this mapping (:func:`_producers`). The label
  never changes the run's status; only a span with no source at all does.
- Span, tool and agent names are kept, cut to ``content_gate.MAX_NAME_CHARS``.
- Every event is stamped with the same ``novafabric.mapping_version`` the
  emitter uses, so consumers can tell which capsule↔OTLP mapping produced it.
- The capsule records ``capture_mode: otel-import`` and
  ``metadata.capture_level: ingested-otlp`` — honestly lower-fidelity than
  native capture, and a permanent label (THREAT_MODEL I-12): sealing proves the
  bytes were not changed after ingest, never that the spans were truthful.
- It finalizes through the path ``nova capture`` uses
  (:func:`novafabric.capture.finalize.finalize_in_process_capsule`): the
  ADR-0009 main scan, manifest redaction, lineage, the residual pass,
  ADR-0251 ``evidence_digests``, the manifest gate and — only when a signing
  profile exists (ADR-0301) — the seal. A finalization failure never drops the
  ingested data: the capsule is left unsealed and
  ``metadata.finalization_error`` says why.

Log levels (ADR-0127): an ``ERROR`` span status records ``log_level: error``
(``span-status``). Since ADR-0127 P4 (inbound half, experimental) the OTel logs
``SeverityNumber`` is consumed too — from the emitter's
``novafabric.severity_number``/``novafabric.severity_text`` span attributes and
from a span event's ``severityNumber``/``severityText`` (log-record shape) or
severity attributes — so a level survives an export→import round trip. The
**most severe** of span status and severity wins; a severity-decided level records
``log_level_source: adapter`` (the ingest adapter derived it). Malformed or
out-of-range severity is ignored (never guessed) and stays under ``otlp.unmapped``.

OTLP/**protobuf** ingest is also supported (ADR-0177) via
:func:`parse_otlp_protobuf` / :func:`ingest_otlp_protobuf`, which decode the
binary ``ExportTraceServiceRequest`` and reuse the JSON path — so both wire
encodings converge on identical events. Protobuf decoding requires the ``otlp``
extra (``pip install 'novafabric[otlp]'``, opentelemetry-proto, Apache-2.0).

One request is one capsule, unless the server sets :data:`ENV_SPLIT_TRACES`
(ADR-0344, experimental): then each trace gets its own
(:func:`ingest_otlp_json_by_trace`).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import chain, repeat
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._lines import MAX_JSONL_LINE_BYTES
from novafabric.capture.hooks._finish_reason import (
    attach_provider_finish_reasons,
    known_finish_reason,
)
from novafabric.capture.log_level import (
    LogLevelSource,
    from_otel_severity,
    from_otel_severity_text,
    most_severe,
    resolve_log_level,
)
from novafabric.capture.record_roles import (
    LOGICAL_CALL_ID_EXT,
    RECORD_ROLE_EXT,
    ROLE_TRANSPORT,
    count_logical_model_calls,
)
from novafabric.otel.content_gate import (
    DIGESTS_RECORD_KEY,
    MAX_NAME_CHARS,
    SOURCE_PROMPT_KEYS,
    STATUS_MESSAGE_FIELD,
    WITHHELD_ERROR_MESSAGE,
    WITHHELD_RECORD_KEY,
    ContentDigester,
    ContentMode,
    NameScan,
    bound_name,
    describe,
    keeps_value,
    resolve_content_mode,
    resolve_digester,
    summarize,
    without_identifiers,
)
from novafabric.otel.genai_emitter import (
    CAPTURE_MODE_ATTR,
    MAPPING_VERSION,
    OUTCOME_ATTR,
    SEVERITY_NUMBER_ATTR,
    SEVERITY_TEXT_ATTR,
)
from novafabric.otel.genai_messages import MessageFields
from novafabric.otel.langfuse_spans import says_it_failed
from novafabric.otel.langfuse_spans import translate_attributes as translate_langfuse
from novafabric.otel.openinference import (
    AGENT_TOOLKIT_KIND_KEY,
    SPAN_KIND_KEY,
    is_workflow_function,
)
from novafabric.otel.openinference import translate_attributes as translate_openinference

if TYPE_CHECKING:
    from novafabric.capture.finalize import FinalizeResult

#: GenAI semantic-convention version whose attribute names a model-call record
#: uses, as for a natively captured one. Not the version the exporter used.
SEMCONV_VERSION = "1.30.0"
#: The OTLP ``schemaUrl`` that states :data:`SEMCONV_VERSION`. A scope block with
#: another one, or none, is imported all the same and named in the capsule.
SCHEMA_URL = f"https://opentelemetry.io/schemas/{SEMCONV_VERSION}"

#: Required tool-record fields a span says nothing about, where the schema has a
#: value for "not known" or "none declared". The other required ones
#: (``transport``, ``mutates``, ``arguments``, ``result``) have no such value, so
#: they stay absent: any value would be a claim about the run.
_TOOL_NOT_REPORTED: dict[str, Any] = {
    "tool_version": "unknown",
    "tool_provider": "unknown",
    "mutation_class": "unknown",
    "agent_call_id": None,
    "arguments_schema_ref": None,
    "result_schema_ref": None,
}

#: capture-level label recorded on every ingested capsule (ADR-0021 §4).
CAPTURE_LEVEL = "ingested-otlp"

#: Largest ``POST /api/otlp/v1/traces`` body accepted (bytes) -- the same bound
#: the logs route applies (``logs_ingest.MAX_REQUEST_BYTES``, ADR-0293). Over it
#: the route answers 413 before buffering the rest of the body. It is also the
#: default bound of the Python import (:func:`read_otlp_export` and the protobuf
#: functions).
MAX_OTLP_TRACES_BYTES = 16 * 1024 * 1024
#: Most spans one export may hold (experimental). An empty span is three bytes on the
#: wire and about a kilobyte once parsed, so the byte bound does not bound ingest.
#: An OTel collector sends 8,192 spans in a batch by default. The server route has
#: this bound and no setting; a Python caller can pass ``max_spans``.
MAX_SPANS = 100_000
#: Most list items one export may hold, spans included (experimental): resource and scope
#: blocks, attributes, events, links and the values of an array. Each can be two bytes on
#: the wire and many times that once parsed. 16 MiB of attributes that carry names and
#: values holds fewer. The server route has this bound and no setting; a Python caller can
#: pass ``max_elements``.
MAX_ELEMENTS = 1_000_000
#: Most objects and arrays one OTLP/JSON body may hold (experimental), counted in the text
#: before it is parsed: ``{}`` is two bytes there and some seventy once parsed, and
#: :data:`MAX_ELEMENTS` is applied to the parsed export. 16 MiB of items with a value
#: holds fewer. The server routes have this bound and no setting.
MAX_JSON_CONTAINERS = 1_250_000
#: A string, or the opening of an object or array. The closing quote is optional, so an
#: unterminated string is read once and not again from every quote inside it.
_STRING_OR_OPENING = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[\[{]', re.DOTALL)
#: Deeper than protobuf decodes: what nests below is not counted before the decoder refuses it.
_MAX_WIRE_DEPTH = 200
_READ_CHUNK = 1024 * 1024

#: Server setting (ADR-0344, experimental): ``1`` writes one capsule per trace of
#: a request instead of one per request. Off by default, and read from the server's
#: environment only: a client cannot change how evidence is grouped.
ENV_SPLIT_TRACES = "NOVA_OTLP_SPLIT_TRACES"

#: Most distinct trace ids a request may hold and still be split (ADR-0344). Each
#: capsule costs one finalization (scan, seal, possibly a timestamp round trip).
MAX_SPLIT_TRACES = 32
_W3C_TRACE_ID = re.compile(r"[0-9a-f]{32}")

#: Deepest attribute value accepted. Semantic conventions nest a few levels; the
#: bound keeps a hostile value from exhausting the interpreter's stack.
MAX_VALUE_DEPTH = 32

#: Instrumentation scopes, as ``name@version``, whose real output is a fixture
#: tested against this mapping (ADR-0344). A new row needs such a fixture. The
#: version is the one the scope reports, so what else was installed is not covered.
TESTED_PRODUCERS = frozenset({
    "@mastra/otel-exporter@1.6.5",
    "langfuse-sdk@5.3.0",
    "nemo-guardrails@0.25.0",
    "nemo_guardrails@0.25.0",
})
#: Scopes whose version is not their producer's: NeMo Agent Toolkit 1.10.0 reports
#: ``nat`` 1.0.0, so the version cannot tell one toolkit release from another.
_SCOPES_WITH_A_FIXED_VERSION = frozenset({"nat"})
#: Name under which the spans of our own emitter are listed. They carry the mapping
#: version as an attribute, whatever scope wraps them.
_OWN_EMITTER = "novafabric-mapping"
#: Most producers named in the manifest; the label covers all of them.
MAX_PRODUCERS = 16
#: Most attribute keys named in one list of the manifest or the response. The count
#: of the left-out ones covers all of them.
MAX_DROPPED_KEYS = 32

#: A trace or span id as OTLP/JSON writes it.
_HEX_ID = re.compile(r"[0-9a-fA-F]+")

#: Attributes that are measurements: recorded as usage only if they are counts.
_USAGE_KEYS = ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens")
#: The names the conventions used before v1.27.0 (their CHANGELOG).
#: OpenLLMetry's OpenAI instrumentation wrote them up to 0.47.5 and the current ones
#: from 0.48.0 (``openai/shared/__init__.py``); the Vercel AI SDK wrote them in 3.3.0
#: and no longer in 3.4.0 (``generate-text.ts``).
_OLD_USAGE_KEYS = {
    "gen_ai.usage.input_tokens": "gen_ai.usage.prompt_tokens",
    "gen_ai.usage.output_tokens": "gen_ai.usage.completion_tokens",
}
#: A total is not in the conventions. OpenLLMetry writes one, under the second name
#: up to at least 0.52.0. It goes to ``nova.usage`` only, as the sender stated it.
_TOTAL_USAGE_KEYS = ("gen_ai.usage.total_tokens", "llm.usage.total_tokens")


def _is_text(value: Any) -> bool:
    return isinstance(value, str)


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_integer(value: Any) -> bool:
    return _is_number(value) and (isinstance(value, int) or value.is_integer())


def _is_text_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


#: Record fields the record schemas type, apart from usage and content. An
#: attribute of another type is not written under the field's name.
_FIELD_TYPES: dict[str, Callable[[Any], bool]] = {
    "gen_ai.system": _is_name,
    "gen_ai.operation.name": _is_name,
    "gen_ai.request.model": _is_name,
    "gen_ai.response.model": _is_text,
    "gen_ai.response.id": _is_text,
    "gen_ai.response.finish_reasons": _is_text_list,
    "gen_ai.request.temperature": _is_number,
    "gen_ai.request.top_p": _is_number,
    "gen_ai.request.top_k": _is_integer,
    "gen_ai.request.max_tokens": _is_integer,
    "gen_ai.request.frequency_penalty": _is_number,
    "gen_ai.request.presence_penalty": _is_number,
    "gen_ai.request.seed": _is_integer,
    "gen_ai.request.stop_sequences": _is_text_list,
    "gen_ai.request.choice.count": _is_integer,
    "gen_ai.tool.name": _is_text,
    "gen_ai.tool.call.id": _is_text,
    "gen_ai.tool.description": _is_text,
    "gen_ai.tool.type": _is_text,
}


class OTLPIngestError(ValueError):
    """Raised when a payload is not a decodable OTLP/HTTP JSON trace export."""


# ── attribute mapping tables (inverse of genai_emitter) ──────────────────────

#: model-call attributes copied through verbatim (Stable client-span subset
#: plus the request parameters the wire hooks record).
_MODEL_KEYS = frozenset({
    "gen_ai.system",
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.response.id",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.response.finish_reasons",
    "gen_ai.request.temperature",
    "gen_ai.request.top_p",
    "gen_ai.request.top_k",
    "gen_ai.request.max_tokens",
    "gen_ai.request.frequency_penalty",
    "gen_ai.request.presence_penalty",
    "gen_ai.request.seed",
    "gen_ai.request.stop_sequences",
    "gen_ai.request.choice.count",
})

#: content attributes — ingested **only when present** (ADR-0021: never fabricate).
_CONTENT_KEYS = frozenset({
    "gen_ai.request.messages",
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.response.choices",
    "gen_ai.system_instructions",
})

#: tool-call attributes copied through verbatim (Development semconv subset).
_TOOL_KEYS = frozenset({
    "gen_ai.tool.name",
    "gen_ai.tool.call.id",
    "gen_ai.tool.description",
    "gen_ai.tool.type",
})

#: agent-span attributes used for manifest metadata.
_AGENT_KEYS = frozenset({
    "gen_ai.agent.id",
    "gen_ai.agent.name",
    "gen_ai.agent.description",
})

#: NovaFabric markers stamped by our own emitter — recognized, not "unknown".
_MARKER_KEYS = frozenset({
    "novafabric.mapping_version",
    "novafabric.semconv_maturity",
    "novafabric.content.truncated",
    CAPTURE_MODE_ATTR,
    OUTCOME_ATTR,
})

#: ``log_level_source`` recorded when an inbound OTel severity decided the level.
#: The capsule record schemas' provenance enum is closed
#: (``framework|span-status|adapter|user``); the OTLP ingest adapter is what
#: derived the level, so ``adapter`` is reused rather than widening the enum.
SEVERITY_LOG_LEVEL_SOURCE: LogLevelSource = "adapter"

#: At most this many span events are inspected for a severity (bounded work).
MAX_SEVERITY_EVENTS = 256

#: OTLP ``SeverityNumber`` enum base values, for the protobuf-JSON enum-name
#: spelling (``SEVERITY_NUMBER_WARN2``) that ``MessageToDict`` produces.
_SEVERITY_ENUM_BASE: dict[str, int] = {
    "TRACE": 1,
    "DEBUG": 5,
    "INFO": 9,
    "WARN": 13,
    "ERROR": 17,
    "FATAL": 21,
}
_SEVERITY_ENUM_PREFIX = "SEVERITY_NUMBER_"

#: The Airflow task identity on a span of Airflow's common.ai provider (1.3.0,
#: ``observability.html``), and the name an Airflow correlation receipt has for it. Only
#: what a receipt also stores in clear text: not the task instance's id.
_AIRFLOW_NAMES = {
    "airflow.dag_id": "dag_id",
    "airflow.dag_run.run_id": "dag_run_id",
    "airflow.task_id": "task_id",
}
#: The numbers of that identity, with the smallest value a receipt accepts.
_AIRFLOW_NUMBERS = {
    "airflow.task_instance.map_index": ("map_index", -1),
    "airflow.task_instance.try_number": ("try_number", 0),
}
#: The width of Airflow's identifier columns, and the bound of a receipt.
_MAX_AIRFLOW_ID_CHARS = 250
#: Where a call record keeps the identity. The sender stated it; nothing checked it.
AIRFLOW_EXTENSION_KEY = "io.novafabric.airflow"

#: What MLflow writes about itself on a span, as JSON text, and the name it is kept under.
#: MLflow 3.19.0 takes both out of an export with GenAI attributes. The experiment is on a
#: root span only, and only if the traced program named one.
_MLFLOW_NAMES = {
    "trace_id": "mlflow.traceRequestId",
    "experiment_id": "mlflow.experimentId",
}
#: The form of each: what an MLflow tracking server gives out, with or without JSON quotes.
_MLFLOW_IDS = {
    "trace_id": re.compile(r'(")?(?P<id>tr-(?!0{32})[0-9a-f]{32})(?(1)")'),
    "experiment_id": re.compile(r'(")?(?P<id>[0-9]{1,32})(?(1)")'),
}
#: The instrumentation scopes of MLflow's own tracer start with this.
_MLFLOW_SCOPE = "mlflow."
#: Where a call record keeps the MLflow trace. The sender stated it; nothing checked it.
MLFLOW_EXTENSION_KEY = "io.novafabric.mlflow"

#: The attributes an agentic run's spans state about the run, and the name each is kept under.
_AGENTIC_RUN_NAMES = {
    "agenticrun.uid": "uid",
    "agenticrun.name": "name",
    "agenticrun.namespace": "namespace",
    "agenticrun.phase": "phase",
}
#: The longest name a Kubernetes object can have.
_MAX_AGENTIC_RUN_CHARS = 253
#: The most run uids the manifest lists.
_MAX_AGENTIC_RUN_UIDS = 32
#: Where a record keeps the run. The sender stated it; nothing checked it.
AGENTIC_RUN_EXTENSION_KEY = "io.novafabric.agentic_run"
_APPROVAL_EVENT = "agenticrun.approval.completed"
_APPROVAL_ACTIONS = {"Approved": "approved", "Denied": "rejected"}
#: The approval event's attributes a record keeps.
_APPROVAL_KEPT = frozenset(
    {
        "approval.decision",
        "approver.username",
        "approver.uid",
        "agenticrun.name",
        "selected_option",
    }
)
#: Written where the approval record requires a name the event does not give.
_NOT_STATED = "not-stated"

_KNOWN_KEYS = _MODEL_KEYS | _CONTENT_KEYS | _TOOL_KEYS | _AGENT_KEYS | _MARKER_KEYS

_MODEL_OPERATIONS = frozenset({"chat", "text_completion", "generate_content", "embeddings"})
_AGENT_OPERATIONS = frozenset({"invoke_agent", "create_agent"})
#: ``invoke_workflow`` and ``invoke_{framework_entrypoint}`` (GenAI conventions, agent
#: spans) wrap calls that have spans of their own. Never a model call, whatever model
#: such a span names: its token counts repeat those of the calls inside it.
_WRAPPER_OPERATION_PREFIX = "invoke_"
#: A guardrail check is not a model call. One that passed is only counted.
GUARDRAIL_OPERATION = "guardrail"

#: NeMo Guardrails 0.25.0 rail span (``nemoguardrails/tracing/constants.py``).
#: ``rail.stop`` is true on a rail that blocked. The IORails engine writes it only
#: then (``guardrails/telemetry.py:mark_rail_stop``); LLMRails writes a boolean on
#: every rail (``tracing/spans.py``). So absent or false means "did not block".
_RAIL_SPAN_NAME = "guardrails.rail"
_RAIL_STOP_KEY = "rail.stop"
_RAIL_NAME_KEY = "rail.name"
_RAIL_TYPE_KEY = "rail.type"

#: Where a producer puts its verdict on an OpenInference ``GUARDRAIL`` span; the
#: conventions name none. NeMo Agent Toolkit 1.10.0 writes ``status`` in the
#: ``nat.metadata`` JSON: ``ok``, ``blocked`` or the class name of what the rail
#: raised (``nat/middleware/telemetry.py:trace_middleware``). NeMo Relay 0.11.3
#: and 1.0.1 write two booleans under each of their ``end`` payloads.
_TOOLKIT_METADATA_KEY = "nat.metadata"
_RELAY_ALLOWED_KEYS = ("nemo_relay.end.output.allowed", "nemo_relay.end.data.allowed")
_RELAY_REJECTED_KEYS = ("nemo_relay.end.output.rejected", "nemo_relay.end.data.rejected")
#: The tool (or model) a Relay guardrail checked. The span is named after the
#: guardrail, and Relay exports no span and no call id for a refused call.
_RELAY_TARGET_KEY = "nemo_relay.start.data.target_name"
#: A tool or model name. A redaction marker, a space or free text does not fit.
_NAME_SHAPE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+-]*")

# ── outcome ──────────────────────────────────────────────────────────────────

#: ``status.code`` values OTLP defines (number or enum name); ``None`` is unset.
_STATUS_CODES: frozenset[Any] = frozenset({
    0, 1, 2, "0", "1", "2",
    "STATUS_CODE_UNSET", "STATUS_CODE_OK", "STATUS_CODE_ERROR",
})
#: ``Span.flags`` bits meaning "the parent's remoteness is known, and it is remote":
#: such a parent belongs to the caller's export, so its absence here is expected.
_REMOTE_PARENT_FLAGS = 0x300
#: ``error.type`` of a record whose span does not say how the operation ended.
OUTCOME_UNKNOWN = "OTLPOutcomeUnknown"
#: Attributes of a model span that can list the tool calls the model requested.
_REQUEST_KEYS = ("gen_ai.output.messages", "gen_ai.response.choices")
#: Vercel AI SDK ``LegacyOpenTelemetry`` keys for a tool call that ran, or that
#: the model asked for. Ingest maps neither, so no record carries the call.
_UNMAPPED_TOOL_CALL_PREFIXES = ("ai.toolCall.", "ai.response.toolCalls")
_FLAT_REQUEST = re.compile(
    r"llm\.output_messages\.(\d+)\.message\.tool_calls\.(\d+)\.tool_call\."
    r"(id|function\.name)"
)


# ── OTLP JSON decoding ────────────────────────────────────────────────────────


def _check_size(size: int, max_bytes: int, source: str) -> None:
    if size > max_bytes:
        raise OTLPIngestError(
            f"{source}: larger than {max_bytes} bytes, the limit of this import; "
            "split the export, or pass max_bytes to raise the limit"
        )


def read_otlp_export(path: Path, *, max_bytes: int = MAX_OTLP_TRACES_BYTES) -> bytes:
    """The bytes of the export file at *path*, read no further than *max_bytes*.

    Use it in place of ``Path.read_bytes`` before :func:`ingest_otlp_json` (after
    ``json.loads``) or :func:`ingest_otlp_protobuf`: a file of any size, or a
    pipe without an end, costs no more memory than the limit before it is
    refused, and nothing is parsed.

    Raises :class:`OTLPIngestError` over the limit and :class:`OSError` when the
    file cannot be read.
    """
    chunks: list[bytes] = []
    size = 0
    with Path(path).open("rb") as handle:
        # One byte past the limit shows that there is more; nothing is read after it.
        while size <= max_bytes and (
            chunk := handle.read(min(_READ_CHUNK, max_bytes + 1 - size))
        ):
            chunks.append(chunk)
            size += len(chunk)
    _check_size(size, max_bytes, Path(path).name)
    return b"".join(chunks)


def load_otlp_json(body: bytes) -> Any:
    """``json.loads`` of an OTLP/JSON request body, bounded in what it can allocate.

    Raises :class:`OTLPIngestError` past :data:`MAX_JSON_CONTAINERS` objects and arrays,
    before anything is parsed, and :class:`ValueError` for a body that is not JSON.
    """
    # Decoded as json.loads decodes: in UTF-16 the bytes of a quote and a backslash do
    # not stand where the characters do.
    text = body.decode(json.detect_encoding(body), "surrogatepass")
    # Brackets inside strings count only here, so most bodies are not scanned.
    if text.count("{") + text.count("[") > MAX_JSON_CONTAINERS:
        found = 0
        for match in _STRING_OR_OPENING.finditer(text):
            if text[match.start()] != '"':
                found += 1
                if found > MAX_JSON_CONTAINERS:
                    raise OTLPIngestError(
                        f"export carries more than {MAX_JSON_CONTAINERS} objects and arrays, "
                        "the limit of one export; send it in smaller batches"
                    )
    return json.loads(text)


def _utf8_text(text: str) -> str:
    """*text* with each unpaired surrogate as U+FFFD, as a UTF-8 encoder writes it.

    A JSON ``\\ud83d`` escape decodes to a string that has no UTF-8 form: it
    failed the response after the capsule was written, so the exporter sent it
    again, and failed whole log batches.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def _span_text(value: Any) -> str:
    """A string field of a span; absent and JSON ``null`` both mean ``""``."""
    return "" if value is None else _utf8_text(str(value))


def _span_list(block: dict[str, Any], key: str) -> list[Any]:
    """The list at *key*; absent and JSON ``null`` both mean empty."""
    value = block.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise OTLPIngestError(f"'{key}' must be an array")
    return value


def _decode_any_value(value: Any, depth: int = 0) -> Any:
    """Decode one OTLP JSON ``AnyValue``; plain (non-wrapped) values pass through.

    A non-finite number becomes the string protobuf JSON uses for it (``"NaN"``,
    ``"Infinity"``, ``"-Infinity"``): the bare literal is not JSON, and would be
    written into the capsule's ``*.jsonl``. Raises :class:`OTLPIngestError` past
    :data:`MAX_VALUE_DEPTH`.
    """
    if depth > MAX_VALUE_DEPTH:
        raise OTLPIngestError(
            f"attribute value is nested deeper than {MAX_VALUE_DEPTH} levels"
        )
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, str):
        return _utf8_text(value)
    if isinstance(value, list):
        return [_decode_any_value(v, depth + 1) for v in value]
    if not isinstance(value, dict):
        return value
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError, OverflowError):
            return _decode_any_value(value["intValue"], depth + 1)
    for key in ("stringValue", "doubleValue", "boolValue", "bytesValue"):
        if key in value:  # bytesValue is base64 text, passed through undecoded
            return _decode_any_value(value[key], depth + 1)
    for key in ("arrayValue", "kvlistValue"):
        if key not in value:
            continue
        inner = value[key]
        values = inner.get("values") if isinstance(inner, dict) else None
        values = values if isinstance(values, list) else []
        if key == "arrayValue":
            return [_decode_any_value(v, depth + 1) for v in values]
        return {
            _utf8_text(str(kv.get("key", ""))): _decode_any_value(kv.get("value"), depth + 1)
            for kv in values
            if isinstance(kv, dict)
        }
    # a plain dict (e.g. emitted by genai_emitter): keys kept, values still checked
    return {_utf8_text(str(k)): _decode_any_value(v, depth + 1) for k, v in value.items()}


def _attributes_invalid(raw: Any) -> bool:
    """True when something in a span's ``attributes`` cannot be read as an attribute.

    :func:`_decode_attributes` leaves it out. Absent and JSON ``null`` mean empty.
    """
    if raw is None or isinstance(raw, dict):
        return False
    return not isinstance(raw, list) or not all(
        isinstance(kv, dict) and "key" in kv for kv in raw
    )


def _decode_attributes(raw: Any) -> dict[str, Any]:
    """Decode OTLP JSON attribute lists; accept plain dicts too (round-trip)."""
    if isinstance(raw, dict):
        return {_utf8_text(str(k)): _decode_any_value(v) for k, v in raw.items()}
    out: dict[str, Any] = {}
    if isinstance(raw, list):
        for kv in raw:
            if isinstance(kv, dict) and "key" in kv:
                out[_utf8_text(str(kv["key"]))] = _decode_any_value(kv.get("value"))
    return out


def _to_nanos(value: Any) -> int:
    """OTLP JSON encodes int64 nanos as strings; accept int or str, 0 on absence."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def utc_from_nanos(nanos: int) -> datetime | None:
    """Unix nanoseconds → aware UTC datetime, or ``None`` when absent or unrepresentable.

    ``_to_nanos`` accepts any integer, so ``"9" * 25`` reached
    ``datetime.fromtimestamp`` and raised ``ValueError`` (year out of range) out of
    the whole export: HTTP 500 for one bad span or log record (review misc-3-08).
    A value no datetime can hold is an absent timestamp, not a failed batch.
    """
    if nanos <= 0:
        return None
    secs, rem = divmod(nanos, 1_000_000_000)
    try:
        return datetime.fromtimestamp(secs, tz=timezone.utc).replace(microsecond=rem // 1000)
    except (ValueError, OverflowError, OSError):
        return None


def _iso(nanos: int) -> str | None:
    """Unix nanoseconds → ISO-8601 UTC (inverse of the emitter's ``_unix_nano``)."""
    dt = utc_from_nanos(nanos)
    return None if dt is None else dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _span_time(value: Any) -> tuple[int, bool]:
    """A span's ``*TimeUnixNano`` as ``(nanos, malformed)``.

    Absent, ``null`` and 0 (the protobuf default) are unset. Anything else that is
    not a time a date can hold is malformed: it gives no time, and is reported.
    """
    if value is None:
        return 0, False
    # type(), not isinstance: True would read as one nanosecond after 1970.
    if type(value) is str and len(value) <= 20 and value.isascii() and value.isdigit():
        nanos = int(value)
    elif type(value) is int or (type(value) is float and value.is_integer()):
        nanos = int(value)
    else:
        return 0, True
    if nanos == 0:
        return 0, False
    return (0, True) if utc_from_nanos(nanos) is None else (nanos, False)


def _status_recognised(status: Any) -> bool:
    """True when *status* is absent, unset or carries a code OTLP defines."""
    if status is None:
        return True
    if not isinstance(status, dict):
        return False
    if "code" not in status:
        return True
    code = status["code"]
    # type(), not isinstance: True == 1 and 2.0 == 2 would read as defined codes.
    return type(code) in (int, str) and code in _STATUS_CODES


def _is_error(status: Any) -> bool:
    if not isinstance(status, dict) or not _status_recognised(status):
        return False
    return status.get("code") in (2, "2", "STATUS_CODE_ERROR")


def _unknown_outcome(
    status: Any, start: int, end: int, declared: Any, *, end_malformed: bool
) -> list[str]:
    """Reason codes for why a span does not say how its operation ended.

    *declared* is the span's :data:`OUTCOME_ATTR` value, if any. It can only
    keep a span from ``success``, never make one successful.
    """
    reasons: list[str] = []
    if declared == "partial":
        reasons.append("span_partial")
    if not _status_recognised(status) or declared not in (None, "partial", "success"):
        reasons.append("span_status_unrecognised")
    if end_malformed:
        reasons.append("span_end_invalid")
    elif utc_from_nanos(end) is None:
        reasons.append("span_end_missing")
    elif end < start:
        reasons.append("span_end_before_start")
    return reasons


def _parse_events(raw: Any) -> list[dict[str, Any]]:
    """Normalize a span's ``events`` for severity lookup (first :data:`MAX_SEVERITY_EVENTS`).

    Keeps only what ADR-0127 P4 consumes: the log-record-shaped
    ``severityNumber``/``severityText`` fields (when present) and the decoded
    attributes. Non-object entries are skipped.
    """
    if not isinstance(raw, list):
        return []
    events: list[dict[str, Any]] = []
    for entry in raw[:MAX_SEVERITY_EVENTS]:
        if not isinstance(entry, dict):
            continue
        event: dict[str, Any] = {"attributes": _decode_attributes(entry.get("attributes"))}
        for key in ("severityNumber", "severityText"):
            if key in entry:
                event[key] = entry[key]
        events.append(event)
    return events


def _severity_number(value: Any) -> Any:
    """Decode an OTLP ``SeverityNumber`` wire value for :func:`from_otel_severity`.

    Ints pass through; the protobuf-JSON enum name (``SEVERITY_NUMBER_WARN2``)
    maps to its number. Anything else is returned unchanged, so the strict
    mapper rejects it — a numeric *string* is not an ``AnyValue`` int and is
    never coerced.
    """
    if isinstance(value, str) and value.startswith(_SEVERITY_ENUM_PREFIX):
        name = value[len(_SEVERITY_ENUM_PREFIX) :]
        offset = 0
        if name[-1:] in ("2", "3", "4"):
            name, offset = name[:-1], int(name[-1]) - 1
        base = _SEVERITY_ENUM_BASE.get(name)
        if base is not None:
            return base + offset
    return value


def _level_from_pair(fields: dict[str, Any], number_key: str, text_key: str) -> str | None:
    """Canonical level from a ``SeverityNumber``/``SeverityText`` pair, or ``None``.

    The number is authoritative: when present it alone decides (a malformed
    number yields ``None`` — the text is not used to rescue a contradictory
    pair). The text is consulted only when no number is present at all.
    """
    if number_key in fields:
        return from_otel_severity(_severity_number(fields[number_key]))
    if text_key in fields:
        return from_otel_severity_text(fields[text_key])
    return None


def _span_attr_severity(attrs: dict[str, Any]) -> str | None:
    """Level carried by the emitter's ``novafabric.severity_*`` span attributes."""
    return _level_from_pair(attrs, SEVERITY_NUMBER_ATTR, SEVERITY_TEXT_ATTR)


def _event_severity(events: list[dict[str, Any]]) -> str | None:
    """Most severe level carried by any span event (log-record fields or attributes)."""
    levels: list[str | None] = []
    for event in events:
        levels.append(_level_from_pair(event, "severityNumber", "severityText"))
        levels.append(_span_attr_severity(event["attributes"]))
    return most_severe(*levels)


def parse_otlp_json(payload: Any) -> list[dict[str, Any]]:
    """Flatten an OTLP/HTTP JSON trace export into normalized span dicts.

    Pure function. Each returned dict has ``name``, ``trace_id``, ``span_id``,
    ``parent_span_id``, ``start_unix_nano``, ``end_unix_nano``, ``flags``,
    ``error`` (status ``ERROR`` or an ``error.type`` attribute), ``status_error``,
    ``start_malformed`` (see :func:`_span_time`), ``attributes_invalid``
    (see :func:`_attributes_invalid`),
    ``unknown`` (reason codes, see :func:`_unknown_outcome`), ``status_message``,
    a decoded ``attributes`` mapping and ``events`` (the
    severity-bearing view of the span's events, see :func:`_parse_events`).

    Raises :class:`OTLPIngestError` when the payload is not
    ``ExportTraceServiceRequest``-shaped (``resourceSpans`` → ``scopeSpans`` →
    ``spans``).
    """
    sender = ("raw", "scope", "sourced", "schema_url", "sent_by")
    return [
        {key: value for key, value in span.items() if key not in sender}
        for span in _parse_export(payload)
    ]


def _scope_of(scope_block: dict[str, Any]) -> tuple[str, str]:
    """``(name, version)`` of a block's instrumentation scope; ``""`` when not sent."""
    scope = scope_block.get("scope")
    if not isinstance(scope, dict):
        return "", ""
    name, version = scope.get("name"), scope.get("version")
    return (
        _utf8_text(name) if isinstance(name, str) else "",
        _utf8_text(version) if isinstance(version, str) else "",
    )


def _names_a_service(resource: Any) -> bool:
    """Whether an OTLP ``resource`` carries a ``service.name`` with text in it."""
    attributes = resource.get("attributes") if isinstance(resource, dict) else None
    name = _decode_attributes(attributes).get("service.name")
    return isinstance(name, str) and bool(name.strip())


def _too_many_spans(max_spans: int) -> OTLPIngestError:
    return OTLPIngestError(
        f"export carries more than {max_spans} spans, the limit of one export; "
        "send it in smaller batches"
    )


def _too_many_elements(max_elements: int) -> OTLPIngestError:
    return OTLPIngestError(
        f"export carries more than {max_elements} elements (resource and scope blocks, spans "
        "or log records, attributes, events, links and array values), the limit of one export; "
        "send it in smaller batches"
    )


def _check_element_count(resource_spans: list[Any], max_elements: int) -> None:
    """Refuse a parsed export whose lists hold more than *max_elements* items in all."""
    count = 0
    # One iterator a level: a list of the items would cost as much as what is refused.
    open_containers: list[Iterator[Any]] = [iter((resource_spans,))]
    while open_containers:
        for node in open_containers[-1]:
            if isinstance(node, list):
                count += len(node)
                if count > max_elements:
                    raise _too_many_elements(max_elements)
                open_containers.append(iter(node))
                break
            if isinstance(node, dict):
                open_containers.append(iter(node.values()))
                break
        else:
            open_containers.pop()


def _parse_export(
    payload: Any, max_spans: int = MAX_SPANS, max_elements: int = MAX_ELEMENTS
) -> list[dict[str, Any]]:
    """:func:`parse_otlp_json`, with what says who sent each span, and the span as sent.

    ``scope`` is the instrumentation scope, ``sourced`` whether the resource names a
    service or the scope has a name, ``schema_url`` what the scope block states as its
    ``schemaUrl`` (``""`` without one; the resource's covers the resource only), ``raw``
    the span as sent and ``sent_by`` the resource and the scope it was sent under, as sent.
    """
    if not isinstance(payload, dict):
        raise OTLPIngestError("OTLP payload must be a JSON object")
    resource_spans = payload.get("resourceSpans")
    if not isinstance(resource_spans, list):
        raise OTLPIngestError("OTLP payload must carry a 'resourceSpans' array")
    _check_element_count(resource_spans, max_elements)

    spans: list[dict[str, Any]] = []
    # Equal scope text of two blocks is kept as one string: later sets of
    # (scope, schema URL) then match it by identity, not by reading it per span.
    shared: dict[str, str] = {}
    for block in resource_spans:
        if not isinstance(block, dict):
            raise OTLPIngestError("each resourceSpans entry must be an object")
        service = _names_a_service(block.get("resource"))
        for scope_block in _span_list(block, "scopeSpans"):
            if not isinstance(scope_block, dict):
                raise OTLPIngestError("each scopeSpans entry must be an object")
            name, version = _scope_of(scope_block)
            scope = shared.setdefault(name, name), shared.setdefault(version, version)
            url = scope_block.get("schemaUrl")
            schema_url = _utf8_text(url) if isinstance(url, str) else ""
            schema_url = shared.setdefault(schema_url, schema_url)
            # Once per block: stripping it for every span read it for every span.
            sourced = service or bool(scope[0].strip())
            block_spans = _span_list(scope_block, "spans")
            # Before the first of them is read.
            if len(spans) + len(block_spans) > max_spans:
                raise _too_many_spans(max_spans)
            for raw in block_spans:
                if not isinstance(raw, dict):
                    raise OTLPIngestError("each span must be an object")
                status = raw.get("status")
                attributes = _decode_attributes(raw.get("attributes"))
                start, start_malformed = _span_time(raw.get("startTimeUnixNano"))
                end, end_malformed = _span_time(raw.get("endTimeUnixNano"))
                status_error = _is_error(status)
                spans.append({
                    "name": _span_text(raw.get("name")),
                    "trace_id": _span_text(raw.get("traceId")),
                    "span_id": _span_text(raw.get("spanId")),
                    "parent_span_id": _span_text(raw.get("parentSpanId")) or None,
                    "start_unix_nano": start,
                    "end_unix_nano": end,
                    # Says nothing about the outcome, so not part of ``unknown``.
                    "start_malformed": start_malformed,
                    "attributes_invalid": _attributes_invalid(raw.get("attributes")),
                    "flags": _to_nanos(raw.get("flags")),
                    # OTel sets error.type on an operation that ended in an error.
                    # Langfuse says so with a level, which its SDK repeats as the status.
                    "error": status_error
                    or bool(attributes.get("error.type"))
                    or says_it_failed(attributes),
                    "status_error": status_error,
                    "unknown": _unknown_outcome(
                        status, start, end, attributes.get(OUTCOME_ATTR),
                        end_malformed=end_malformed,
                    ),
                    "status_message": (
                        _span_text(status.get("message")) if isinstance(status, dict) else ""
                    ),
                    "attributes": attributes,
                    "events": _parse_events(raw.get("events")),
                    "scope": scope,
                    "sourced": sourced,
                    "schema_url": schema_url,
                    "raw": raw,
                    "sent_by": (block.get("resource"), scope_block.get("scope")),
                })
    return spans


# ── span → capsule-event mapping ─────────────────────────────────────────────


class CallOrigin(NamedTuple):
    """Which spans of the export a call record came from; 0 means nothing to tell.

    Numbers, not ids: of the exporter's ids a capsule holds only an MLflow trace's
    (:data:`MLFLOW_EXTENSION_KEY`).
    """

    #: 1-based number of the call's trace, when the capsule holds several.
    trace: int = 0
    #: 1-based number of the span id this call shares with another, different span.
    shared_id: int = 0


@dataclass
class GenAIIngestResult:
    """Outcome of mapping an OTLP payload to capsule events (pure data)."""

    model_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    #: rails that blocked or whose verdict is unknown (name, type, outcome, time).
    guardrail_events: list[dict[str, Any]] = field(default_factory=list)
    #: ``human_approvals.jsonl`` records made from approval span events, without the
    #: ids the writer adds.
    approval_events: list[dict[str, Any]] = field(default_factory=list)
    #: every ``agenticrun.uid`` a span stated.
    agentic_run_uids: set[str] = field(default_factory=set)
    #: manifest metadata from the first ``invoke_agent``/``create_agent`` span.
    agent: dict[str, Any] | None = None
    #: total spans in the payload, GenAI or not.
    spans_seen: int = 0
    #: agent-operation spans (consumed as manifest metadata, not events).
    agent_span_count: int = 0
    #: spans with a guardrail record that are also a call or agent span.
    guardrail_call_spans: int = 0
    #: spans with no ``gen_ai.*`` attribute at all — never guessed at.
    skipped_spans: int = 0
    #: GenAI spans that fit no known operation shape, workflow spans among them —
    #: skipped honestly.
    unclassified_spans: int = 0
    #: unknown ``gen_ai.*``/``novafabric.*`` keys carried under ``otlp.unmapped``.
    unmapped_keys: list[str] = field(default_factory=list)
    #: other-namespace span-attribute keys not ingested (enumerated, not silent).
    dropped_keys: list[str] = field(default_factory=list)
    #: attributes left out under ``dropped_keys``, once for each span that had one.
    dropped_attributes: int = 0
    #: ``dropped_keys`` as a capsule or a response lists them: redacted and cut
    #: like names, at most :data:`MAX_DROPPED_KEYS`.
    dropped_keys_safe: list[str] = field(default_factory=list)
    #: further keys, not in ``dropped_keys_safe``.
    dropped_keys_unlisted: int = 0
    #: what was kept of message content (``ContentMode`` value); ``None`` when the
    #: result was not built by :func:`ingest_otlp_json`.
    content_mode: str | None = None
    #: fields whose values were withheld and described under ``otlp.content_withheld``.
    withheld_keys: list[str] = field(default_factory=list)
    #: id of the content-digest key the digests were computed under; ``None``
    #: when no key could be used (see ``content_digest_unavailable``).
    content_key_id: str | None = None
    #: fixed reason why no digest could be computed; ``None`` when digests were.
    content_digest_unavailable: str | None = None
    #: fixed codes for why the run cannot be called successful; empty when it can.
    status_reasons: list[str] = field(default_factory=list)
    #: spans that repeated another one unchanged and were not counted again.
    spans_repeated: int = 0
    #: span events and span links of the spans: no record holds them.
    span_events_not_kept: int = 0
    span_links_not_kept: int = 0
    #: schema URLs of scope blocks other than :data:`SCHEMA_URL`, redacted and cut
    #: like names: the sender's text. At most :data:`MAX_PRODUCERS`.
    schema_urls_unknown: list[str] = field(default_factory=list)
    #: further such URLs, not in ``schema_urls_unknown``.
    schema_urls_unlisted: int = 0
    #: spans whose scope block states no schema URL.
    schema_url_missing_spans: int = 0
    #: names stored as their length only, because they were not searched for secrets
    #: (:class:`~novafabric.otel.content_gate.NameScan`).
    names_withheld: int = 0
    #: distinct trace ids among the spans.
    trace_count: int = 0
    #: those ids, when every one is a W3C trace id and there are at most
    #: :data:`MAX_SPLIT_TRACES`; else empty.
    trace_ids: list[str] = field(default_factory=list)
    #: one entry per record of ``model_calls``; empty on a result built by hand.
    model_call_origins: list[CallOrigin] = field(default_factory=list)
    #: one entry per record of ``tool_calls``; empty on a result built by hand.
    tool_call_origins: list[CallOrigin] = field(default_factory=list)
    #: instrumentation scopes that sent the spans, ``name@version`` where known.
    producers: list[str] = field(default_factory=list)
    #: ``tested``, ``untested`` or ``unidentified``, see :func:`_producers`.
    producer_support: str | None = None
    #: keyed digest of the request the spans came in, set by the server that received
    #: it (:func:`novafabric.serve.otlp_resend.request_digest`).
    request_digest: str | None = None
    #: record fields that hold a value NovaFabric wrote and the span did not state,
    #: as ``<record>.<field>``; the writer adds its manifest fields.
    filled_fields: set[str] = field(default_factory=set)

    @property
    def model_call_count(self) -> int:
        """Model calls made; one that two nested spans report counts once."""
        return count_logical_model_calls(self.model_calls)

    @property
    def genai_spans(self) -> int:
        """Spans that were actually consumed (call and guardrail records + agent metadata).

        A request a rail blocked without any model call is still evidence, so its
        guardrail record makes the export worth a capsule.
        """
        return (
            len(self.model_calls)
            + len(self.tool_calls)
            + self.agent_span_count
            + len(self.guardrail_events)
            - self.guardrail_call_spans
            + len(self.approval_events)
        )


def _toolkit_status(attrs: dict[str, Any]) -> Any:
    """The toolkit's ``status`` of a guardrail step, ``None`` when unreadable."""
    raw = attrs.get(_TOOLKIT_METADATA_KEY)
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)["status"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def _openinference_guardrail_outcome(
    span: dict[str, Any], attrs: dict[str, Any]
) -> str | None:
    """``blocked`` or ``error`` for a ``GUARDRAIL`` span that does not show a pass.

    A span status of OK is not a verdict: the toolkit leaves it OK on a step that
    blocked or raised. So only a pass that a known producer reports is a pass.
    """
    kind = attrs.get(SPAN_KIND_KEY)
    if not isinstance(kind, str) or kind.strip().upper() != "GUARDRAIL":
        return None
    if attrs.get(AGENT_TOOLKIT_KIND_KEY) == "GUARDRAIL":
        status = _toolkit_status(attrs)
        blocked, passed = status == "blocked", status == "ok"
    else:
        blocked = any(attrs.get(k) is True for k in _RELAY_REJECTED_KEYS) or any(
            attrs.get(k) is False for k in _RELAY_ALLOWED_KEYS
        )
        passed = (
            attrs.get(_RELAY_ALLOWED_KEYS[0]) is True
            and attrs.get(_RELAY_REJECTED_KEYS[0]) is False
        )
    if blocked:
        return "blocked"
    return None if passed and not span["error"] and not span["unknown"] else "error"


def _guardrail_outcome(span: dict[str, Any], attrs: dict[str, Any]) -> str | None:
    """``blocked`` or ``error`` for a check that did not show the request passed.

    ``None`` for one that passed and for a span that is no check. For a
    Guardrails rail, a ``rail.stop`` that is not a boolean, or a span that failed
    or does not say how it ended, is ``error``.
    """
    if span["name"] != _RAIL_SPAN_NAME and _RAIL_STOP_KEY not in attrs:
        return _openinference_guardrail_outcome(span, attrs)
    stop = attrs.get(_RAIL_STOP_KEY, False)
    if stop is True:
        return "blocked"
    if stop is not False or span["error"] or span["unknown"]:
        return "error"
    return None


def _guardrail_record(
    span: dict[str, Any], attrs: dict[str, Any], outcome: str, names: NameScan
) -> dict[str, Any]:
    """The guardrail record of a check's span, without the capsule's own ids.

    Only names and a rail's type are copied (the check's, and the name of what a
    Relay guardrail checked): decisions, reason and input can hold request text.
    The schema has no "unknown" outcome, so ``error`` also stands for a check
    nobody reported on. Such a record says so in ``details``, so that it does not
    read as a check that failed: the check may have passed.
    """
    name = attrs.get(_RAIL_NAME_KEY)
    category = attrs.get(_RAIL_TYPE_KEY)
    status = None
    if attrs.get(AGENT_TOOLKIT_KIND_KEY) == "GUARDRAIL":
        status = _toolkit_status(attrs)
    # The toolkit writes the class name of what a rail raised as its status.
    raised = isinstance(status, str) and status not in ("", "ok", "blocked")
    unreported = outcome == "error" and not span["error"] and not raised
    details: dict[str, Any] = {"reason": "no_verdict_reported"} if unreported else {}
    target = attrs.get(_RELAY_TARGET_KEY)
    if isinstance(target, str) and target:
        # Never cut before redacting: part of a secret matches no rule.
        safe = names.redact(target) or ""
        if len(safe) <= MAX_NAME_CHARS and _NAME_SHAPE.fullmatch(safe):
            details["target_name"] = safe
        else:
            details["target_name_withheld"] = True
    return {
        "timestamp_utc": _iso(span["start_unix_nano"]),
        "guardrail_name": names.bound(name if isinstance(name, str) and name else span["name"]),
        "category": names.bound(category) if isinstance(category, str) else None,
        "outcome": outcome,
        "details": details or None,
    }


def _requested_tool_calls(
    attrs: dict[str, Any],
) -> tuple[list[tuple[str | None, str | None]], bool]:
    """``(id, name)`` of each tool call a model span requested, and whether more were cut."""
    calls: list[tuple[str | None, str | None]] = []
    truncated = False
    for key in _REQUEST_KEYS:
        if key not in attrs:
            continue
        shape = summarize(attrs[key])
        truncated = truncated or bool(shape.get("items_truncated"))
        for item in shape.get("items", [shape]):
            calls += [(c.get("id"), c.get("name")) for c in item.get("tool_calls", [])]
    flat: dict[tuple[str, str], dict[str, str]] = {}
    for key, value in attrs.items():
        match = _FLAT_REQUEST.fullmatch(key)
        if match and isinstance(value, str):
            flat.setdefault((match[1], match[2]), {})[match[3]] = value
    calls += [(c.get("id"), c.get("function.name")) for c in flat.values()]
    return calls, truncated


@dataclass
class _TraceCheck:
    """What the export as a whole says about whether the run's outcome is known.

    Every span counts, recorded or not. The reason codes: a span failed or has an
    unknown outcome; a span's attributes cannot all be read; a span names a parent the
    export does not hold; different spans share a span id (an exact repeat was dropped
    before); the export mixes traces or sessions; a model requested a tool call that no
    tool span reports; a span reports a tool call in attributes ingest does not map; or
    nothing says who sent a span, neither a service, nor an instrumentation scope, nor
    our own emitter's mark.
    """

    reasons: set[str] = field(default_factory=set)
    span_ids: set[tuple[str, str]] = field(default_factory=set)
    parents: list[tuple[str, str]] = field(default_factory=list)
    traces: set[str] = field(default_factory=set)
    sessions: dict[str, set[str]] = field(default_factory=dict)
    #: ``(id, name, start of the requesting span in nanoseconds, 0 if unknown)``
    requested: list[tuple[str | None, str | None, int]] = field(default_factory=list)
    executed: list[tuple[str | None, str]] = field(default_factory=list)
    #: by call id and the tool name its spans state (``None`` for a span that states
    #: none), the latest end of those spans; infinity when one has no end.
    answered: dict[str, dict[str | None, float]] = field(default_factory=dict)

    def span(self, span: dict[str, Any], attrs: dict[str, Any]) -> None:
        if span["error"]:
            self.reasons.add("span_error")
        self.reasons.update(span["unknown"])
        if span["start_malformed"]:
            self.reasons.add("span_start_invalid")
        if span["attributes_invalid"]:
            self.reasons.add("span_attributes_invalid")
        if not (span["sourced"] or attrs.get("novafabric.mapping_version")):
            self.reasons.add("source_missing")
        if _classify(attrs) != "tool" and any(
            key.startswith(_UNMAPPED_TOOL_CALL_PREFIXES) for key in attrs
        ):
            self.reasons.add("tool_call_not_recorded")
        outcome = _guardrail_outcome(span, attrs)
        if outcome == "blocked":
            self.reasons.add("guardrail_blocked")
        elif outcome == "error":
            self.reasons.add("guardrail_outcome_unknown")
        trace_id, span_id = span["trace_id"], span["span_id"]
        if trace_id:
            self.traces.add(trace_id)
        if span_id:
            if (trace_id, span_id) in self.span_ids:
                self.reasons.add("duplicate_span_id")
            self.span_ids.add((trace_id, span_id))
        parent = span["parent_span_id"]
        remote = span["flags"] & _REMOTE_PARENT_FLAGS == _REMOTE_PARENT_FLAGS
        if parent and parent.strip("0") and not remote:
            self.parents.append((trace_id, parent))
        for key in ("gen_ai.conversation.id", "session.id"):
            value = attrs.get(key)
            if isinstance(value, str) and value:
                self.sessions.setdefault(key, set()).add(value)

    def call(
        self, span: dict[str, Any], kind: str, attrs: dict[str, Any], tool_name: str
    ) -> None:
        if kind == "tool":
            call_id = attrs.get("gen_ai.tool.call.id")
            call_id = call_id if isinstance(call_id, str) else None
            self.executed.append((call_id, tool_name))
            if call_id:
                name = attrs.get("gen_ai.tool.name")
                stated = name if isinstance(name, str) and name else None
                end = span["end_unix_nano"] or math.inf
                ends = self.answered.setdefault(call_id, {})
                ends[stated] = max(end, ends.get(stated, end))
            return
        calls, truncated = _requested_tool_calls(attrs)
        start = span["start_unix_nano"]
        self.requested += [(call_id, name, start) for call_id, name in calls]
        if truncated:
            self.reasons.add("tool_requests_truncated")

    def _tool_outcome_missing(self) -> bool:
        """A request is matched by call id, or without one by tool name.

        A call id on a span that states another tool's name answers nothing, and
        neither does a span that ended before the requesting span began: a later
        turn may reuse an id.
        """
        ids = set()
        for call_id, name, asked_at in self.requested:
            if not call_id:
                continue
            found = self.answered.get(call_id, {})
            ends = [end for stated, end in found.items() if not name or stated in (name, None)]
            if not ends or max(ends) < asked_at:
                return True
            ids.add(call_id)
        by_name = Counter(name for call_id, name in self.executed if call_id not in ids)
        wanted = Counter(name for call_id, name, _ in self.requested if not call_id)
        return any(name is None or count > by_name[name] for name, count in wanted.items())

    def finish(self) -> list[str]:
        reasons = set(self.reasons)
        if any(parent not in self.span_ids for parent in self.parents):
            reasons.add("parent_span_missing")
        if len(self.traces) > 1:
            reasons.add("multiple_traces")
        if any(len(values) > 1 for values in self.sessions.values()):
            reasons.add("multiple_sessions")
        if self._tool_outcome_missing():
            reasons.add("tool_outcome_missing")
        return sorted(reasons)


def _base_event(
    span: dict[str, Any], severity: str | None = None, *, incomplete: str = "partial"
) -> dict[str, Any]:
    """Common capsule-event fields for *span*.

    *severity* is the canonical level decoded from inbound OTel severity
    (ADR-0127 P4), if any. It competes with the span-status mapping: the most
    severe wins, span status keeps a tie (spec §Provenance priority).

    *incomplete* is the status for a span that does not say how it ended: the
    model-call schema has ``partial``, the tool-call schema only ``error``.
    """
    event: dict[str, Any] = {}
    started = _iso(span["start_unix_nano"])
    finished = _iso(span["end_unix_nano"])
    if started:
        event["started_at"] = started
    if finished:
        event["finished_at"] = finished
    if started and finished and span["end_unix_nano"] >= span["start_unix_nano"]:
        event["duration_ms"] = (span["end_unix_nano"] - span["start_unix_nano"]) // 1_000_000
    event["status"] = "success"
    if span["status_error"]:
        event["status"] = "error"
        event["error"] = {
            "type": "OTLPStatusError",
            "message": span["status_message"] or "span reported STATUS_CODE_ERROR",
            "traceback_ref": None,
        }
        if span["status_message"]:
            event["status_message"] = span["status_message"]
    elif span["error"]:
        event["status"] = "error"
        event["error"] = {
            "type": "OTLPErrorType",
            "message": (
                "span carries error.type"
                if span["attributes"].get("error.type")
                else "span carries the Langfuse level ERROR"
            ),
            "traceback_ref": None,
        }
    elif span["unknown"]:
        event["status"] = incomplete
        event["error"] = {
            "type": OUTCOME_UNKNOWN,
            "message": "outcome unknown: " + ", ".join(span["unknown"]),
            "traceback_ref": None,
        }
    # ADR-0127 inbound mapping: an ERROR span maps to error (OK/UNSET set
    # nothing from the span alone); an inbound OTel severity competes as the
    # adapter source, most severe wins.
    resolved = resolve_log_level(
        span_status="ERROR" if span["status_error"] else None, adapter=severity
    )
    if resolved is not None:
        event["log_level"] = resolved.value
        # "adapter" here is SEVERITY_LOG_LEVEL_SOURCE (the severity decided it).
        event["log_level_source"] = resolved.source
    event["novafabric.mapping_version"] = MAPPING_VERSION
    return event


@dataclass
class _EventContent:
    """What one record keeps of its content values.

    With *withhold* (the default content mode) each content value is replaced
    by its shape and digest block under ``otlp.content_withheld``; otherwise
    (``ContentMode.FULL``) the value is stored and its digest block is listed
    under ``otlp.content_digests``.
    """

    digester: ContentDigester
    withhold: bool
    withheld: dict[str, Any] = field(default_factory=dict)
    digests: dict[str, Any] = field(default_factory=dict)
    #: Attribute names as sent, each with the name it is recorded under.
    names: dict[str, str] = field(default_factory=dict)
    taken: set[str] = field(default_factory=set)
    #: Per name, the last number given to it. Every number below it is taken, so a sender
    #: that takes many numbered names cannot make each later key try them all again.
    last_number: dict[str, int] = field(default_factory=dict)
    #: The request's search for secrets, which a name with an identifier goes through.
    scan: NameScan = field(default_factory=NameScan)

    def name_of(self, key: str) -> str:
        """The name *key* is recorded under; two sent names never share one."""
        if key not in self.names:
            name = free = without_identifiers(key, self.scan)
            if free in self.taken:
                number = max(len(self.taken), self.last_number.get(name, 0))
                while free in self.taken:
                    number += 1
                    free = f"{name}#{number}"
                self.last_number[name] = number
            self.names[key] = free
            self.taken.add(free)
        return self.names[key]

    def gate(self, key: str, value: Any, result: GenAIIngestResult) -> bool:
        """Record content *value* of field *key*; True when it is withheld (not stored)."""
        name = self.name_of(key)
        if self.withhold:
            self.withheld[name] = describe(name, value, self.digester)
            result.withheld_keys.append(name)
            return True
        self.digests[name] = self.digester.block(name, value)
        return False

    def attach(self, event: dict[str, Any]) -> None:
        if self.withheld:
            event[WITHHELD_RECORD_KEY] = self.withheld
        if self.digests:
            event[DIGESTS_RECORD_KEY] = self.digests


def _carry(
    key: str,
    value: Any,
    unmapped: dict[str, Any],
    content: _EventContent,
    result: GenAIIngestResult,
) -> None:
    """Carry one unknown value under ``otlp.unmapped``, unless *content* withholds it.

    A value :func:`content_gate.keeps_value` does not keep is content: withheld
    in the default mode, stored with a digest in ``ContentMode.FULL``.
    """
    if not keeps_value(key, value) and content.gate(key, value, result):
        return
    name = content.name_of(key)
    unmapped[name] = value
    result.unmapped_keys.append(name)


def _airflow_identity(attrs: dict[str, Any], names: NameScan) -> dict[str, str | int]:
    """The Airflow task identity *attrs* states, by attribute key.

    A run id is free text of whoever triggered the run, so each name is searched for
    secrets first. A value a receipt would refuse is left out, never cut: part of an
    identifier could match another one.
    """
    found: dict[str, str | int] = {}
    for key in _AIRFLOW_NAMES.keys() & attrs.keys():
        value = attrs[key]
        if isinstance(value, str) and 0 < len(value) <= _MAX_AIRFLOW_ID_CHARS:
            safe = names.redact(value)
            if safe and len(safe) <= _MAX_AIRFLOW_ID_CHARS:
                found[key] = safe
    for key in _AIRFLOW_NUMBERS.keys() & attrs.keys():
        value = attrs[key]
        if type(value) is int and value >= _AIRFLOW_NUMBERS[key][1]:
            found[key] = value
    return found


def _stated_name(value: Any, names: NameScan) -> str | None:
    """*value* as a name to keep in clear: searched for secrets, dropped when too long."""
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_AGENTIC_RUN_CHARS:
        return None
    safe = names.redact(value)
    return safe if safe and len(safe) <= _MAX_AGENTIC_RUN_CHARS else None


def _agentic_run(attrs: dict[str, Any], names: NameScan) -> dict[str, str]:
    """The agentic run *attrs* state, by attribute key."""
    found: dict[str, str] = {}
    for key in _AGENTIC_RUN_NAMES:
        if (value := _stated_name(attrs.get(key), names)) is not None:
            found[key] = value
    return found


def _approval_record(
    span: dict[str, Any], run: dict[str, str], names: NameScan
) -> tuple[dict[str, Any], list[str]] | None:
    """The approval *span* reports, and the event's attribute keys that are not kept.

    ``None`` without an approval event that says ``Approved`` or ``Denied``. The
    option's title and the serialised approval object are free text and not kept.
    """
    raw_events = span["raw"].get("events")
    for raw in raw_events[:MAX_SEVERITY_EVENTS] if isinstance(raw_events, list) else []:
        if not isinstance(raw, dict) or raw.get("name") != _APPROVAL_EVENT:
            continue
        attrs = _decode_attributes(raw.get("attributes"))
        decision = attrs.get("approval.decision")
        action = _APPROVAL_ACTIONS.get(decision) if isinstance(decision, str) else None
        if action is None:
            continue
        approver_uid = _stated_name(attrs.get("approver.uid"), names)
        approver = _stated_name(attrs.get("approver.username"), names) or approver_uid
        name = run.get("agenticrun.name") or _stated_name(attrs.get("agenticrun.name"), names)
        extension: dict[str, Any] = {_AGENTIC_RUN_NAMES[key]: run[key] for key in sorted(run)}
        if name is not None:
            extension["name"] = name
        if approver_uid is not None:
            extension["approver_uid"] = approver_uid
        option = attrs.get("selected_option")
        if type(option) is int and option >= 0:
            extension["selected_option"] = option
        nanos = _span_time(raw.get("timeUnixNano"))[0]
        nanos = nanos or _span_time(span["raw"].get("startTimeUnixNano"))[0]
        record = {
            "timestamp_utc": (_iso(nanos) if nanos else None) or "",
            "approver_id": approver or _NOT_STATED,
            "action": action,
            "target_run_id": run.get("agenticrun.uid") or name or _NOT_STATED,
            "extensions": {AGENTIC_RUN_EXTENSION_KEY: extension},
        }
        return record, sorted(attrs.keys() - _APPROVAL_KEPT)
    return None


def _is_mlflow_span(span: dict[str, Any]) -> bool:
    return (
        span["scope"][0].startswith(_MLFLOW_SCOPE)
        or _MLFLOW_NAMES["trace_id"] in span["attributes"]
    )


def _mlflow_traces(spans: list[dict[str, Any]], names: NameScan) -> dict[str, dict[str, str]]:
    """The MLflow trace and experiment of each trace id of *spans* that MLflow sent.

    MLflow makes its trace id from the OTLP one, so that is used where a span does not
    state it. An id of another form, one that the search for secrets changes, and two
    different ids for one trace are left out, never cut. Without a trace id there is
    nothing to look up, so the experiment is left out too.
    """
    said: dict[str, dict[str, set[str | None]]] = {}
    for span in filter(_is_mlflow_span, spans):
        attrs = {_MLFLOW_NAMES["trace_id"]: f"tr-{span['trace_id']}", **span["attributes"]}
        ids = said.setdefault(span["trace_id"], {name: set() for name in _MLFLOW_NAMES})
        for name, key in _MLFLOW_NAMES.items():
            if key in attrs:
                value = attrs[key]
                match = _MLFLOW_IDS[name].fullmatch(value) if isinstance(value, str) else None
                found = match["id"] if match else None
                ids[name].add(found if found and names.redact(found) == found else None)
    traces: dict[str, dict[str, str]] = {}
    for trace, ids in said.items():
        # One id, and the same on every span that states it.
        single = {name: next(iter(found)) for name, found in ids.items() if len(found) == 1}
        kept = {name: value for name, value in single.items() if value is not None}
        if "trace_id" in kept:
            traces[trace] = kept
    return traces


def _split_unknown(
    attrs: dict[str, Any],
    result: GenAIIngestResult,
    *,
    also: frozenset[str] = frozenset(),
    content: _EventContent | None = None,
) -> dict[str, Any]:
    """Partition unknown attributes: gen_ai./novafabric. and *also* carried, rest enumerated.

    ``preserved=False`` is for a span kind whose attributes are not written anywhere
    (an agent span contributes only its name and provider): its unknown keys are
    listed as dropped, because "unmapped" promises the value survives under
    ``otlp.unmapped`` (review misc-3-13). With *content* given, a value
    :func:`content_gate.keeps_value` does not keep goes through it (see
    :func:`_carry`).
    """
    unmapped: dict[str, Any] = {}
    for key, value in attrs.items():
        if key in _KNOWN_KEYS:
            continue
        if content is not None and (key in also or key.startswith(("gen_ai.", "novafabric."))):
            _carry(key, value, unmapped, content, result)
        else:
            result.dropped_keys.append(key)
    return unmapped


def _gate_content(
    span: dict[str, Any],
    attrs: dict[str, Any],
    event: dict[str, Any],
    content: _EventContent,
    result: GenAIIngestResult,
) -> None:
    """Pass the content attributes *attrs* and the status message through *content*."""
    for key in sorted(attrs):
        content.gate(key, attrs[key], result)
    # _base_event stores a status message only for an ERROR status.
    if (
        span["status_error"]
        and span["status_message"]
        and content.gate(STATUS_MESSAGE_FIELD, span["status_message"], result)
    ):
        event.pop("status_message", None)
        if isinstance(event.get("error"), dict):
            event["error"]["message"] = WITHHELD_ERROR_MESSAGE


def _classify(attrs: dict[str, Any]) -> str:
    op = attrs.get("gen_ai.operation.name")
    if not isinstance(op, str):
        op = None  # a list or map is not an operation, and is not hashable
    if op == GUARDRAIL_OPERATION:
        return "unclassified"
    if op == "execute_tool" or "gen_ai.tool.name" in attrs:
        return "tool"
    # The operation decides before the gen_ai.agent.* keys do: an emitter may
    # name the calling agent on every model-call span (Mastra does).
    if op in _MODEL_OPERATIONS:
        return "model"
    if op in _AGENT_OPERATIONS or attrs.keys() & _AGENT_KEYS:
        return "agent"
    if op is not None and op.startswith(_WRAPPER_OPERATION_PREFIX):
        return "unclassified"
    if "gen_ai.request.model" in attrs or "gen_ai.response.model" in attrs:
        return "model"
    return "unclassified"


def _framework_tool_spans(spans: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """NeMo Agent Toolkit ``TOOL`` spans by ``(trace_id, span_id)``."""
    return {
        (s["trace_id"], s["span_id"]): s
        for s in spans
        if s["span_id"] and s["attributes"].get(AGENT_TOOLKIT_KIND_KEY) == "TOOL"
    }


def _repeats_framework_tool_call(
    span: dict[str, Any], tools: dict[tuple[str, str], dict[str, Any]]
) -> bool:
    """True when *span* is the function a framework's tool span already reports.

    A framework plugin opens a ``TOOL`` span around the toolkit function it
    calls, and the function's own span nests under it: one call, two spans. A
    function span that failed or has an unknown outcome while the tool span
    reads as a success is kept, so the failure stays on a record.
    """
    attrs = span["attributes"]
    if attrs.get(AGENT_TOOLKIT_KIND_KEY) != "FUNCTION":
        return False
    parent = tools.get((span["trace_id"], span["parent_span_id"] or ""))
    if parent is None:
        return False
    name = attrs.get("nat.function.name")
    if not name or name != parent["attributes"].get("nat.subspan.name"):
        return False
    failed = bool(span["error"] or span["unknown"])
    return not failed or bool(parent["error"] or parent["unknown"])


#: Most ancestors searched for a span that reports the same model call.
_MAX_ANCESTORS = 32


def _usage_covers(record: dict[str, Any], other: dict[str, Any]) -> bool:
    """True when *record* states every token count *other* states, with its value."""
    return all(record.get(key) == other[key] for key in _USAGE_KEYS if key in other)


def _link_repeated_calls(
    records: list[dict[str, Any]], keys: list[tuple[str, str]], spans: list[dict[str, Any]],
) -> None:
    """Mark a model call that nested spans report twice, as a framework's
    instrumentation and the SDK's under it do, so that it counts once.

    Nested means one span is an ancestor of the other, and the same call means the
    same ``gen_ai.response.id``, the same outcome and token counts that do not
    disagree. Both records are kept: one is marked a transport record of the other
    (ADR-0305), the inner one counting unless it states fewer token counts.
    """
    parents = {_span_key(span): span["parent_span_id"] for span in spans}
    index = {key: i for i, key in enumerate(keys) if key[1].strip("0")}
    counted_instead: dict[int, int] = {}
    for i, (trace_id, span_id) in enumerate(keys):
        reply = records[i].get("gen_ai.response.id")
        if not reply:
            continue
        parent = parents.get((trace_id, span_id))
        for _ in range(_MAX_ANCESTORS):
            if not parent:
                break
            j = index.get((trace_id, parent))
            if j is not None and records[j].get("gen_ai.response.id") == reply:
                if records[i]["status"] == records[j]["status"]:
                    if _usage_covers(records[i], records[j]):
                        counted_instead[j] = i
                    elif _usage_covers(records[j], records[i]):
                        counted_instead[i] = j
                break
            parent = parents.get((trace_id, parent))

    from novafabric.capture._ulid import new_ulid  # noqa: PLC0415

    for i in counted_instead:
        kept, seen = i, set()
        while kept in counted_instead and kept not in seen:
            seen.add(kept)
            kept = counted_instead[kept]
        records[i].setdefault("extensions", {}).update({
            RECORD_ROLE_EXT: ROLE_TRANSPORT,
            LOGICAL_CALL_ID_EXT: records[kept].setdefault("model_call_id", new_ulid()),
        })


def _as_count(value: Any) -> int | None:
    """A token count: a non-negative integer of at most 18 digits, or those digits.

    ``None`` otherwise. A larger one does not fit the 64-bit columns that read it.
    """
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10**18:
        return value
    return None


def _fill_provider(attrs: dict[str, Any]) -> dict[str, Any]:
    """Record ``gen_ai.provider.name`` under ``gen_ai.system`` when only the former is sent.

    The OTel GenAI conventions renamed the attribute; capsules, cost estimation
    and the SQL export read ``gen_ai.system``. The original key is left in place,
    so it is still carried under ``otlp.unmapped``; an explicit ``gen_ai.system``
    wins.
    """
    provider = attrs.get("gen_ai.provider.name")
    if "gen_ai.system" in attrs or not isinstance(provider, str) or not provider:
        return attrs
    return {**attrs, "gen_ai.system": provider}


def _fill_usage(attrs: dict[str, Any]) -> dict[str, Any]:
    """Read a token count sent under its old name when the current one is absent.

    As with OpenInference and the provider, the current name wins, also when the two
    differ, and the old key is left in place: ``otlp.unmapped`` shows what it said. An
    old value that is not a count stays there only, under the name it was sent with.
    """
    counts = {
        key: count
        for key, old in _OLD_USAGE_KEYS.items()
        if key not in attrs and (count := _as_count(attrs.get(old))) is not None
    }
    return {**attrs, **counts} if counts else attrs


def ingest_otlp_json(
    payload: Any,
    *,
    content: ContentMode | str | None = None,
    digest_key: bytes | None = None,
    max_spans: int = MAX_SPANS,
    max_elements: int = MAX_ELEMENTS,
) -> GenAIIngestResult:
    """Map an OTLP/HTTP JSON trace export to capsule event dicts.

    Filters spans carrying ``gen_ai.*`` attributes and inverts the
    :mod:`genai_emitter` mapping: ``chat``-family client spans become
    model-call events, ``execute_tool`` spans become tool-call events, and the
    first ``invoke_agent``/``create_agent`` span provides manifest metadata.

    *content* sets what is kept of message content
    (:mod:`novafabric.otel.content_gate`). ``None``, the default, reads
    ``NOVA_CAPTURE_LEVEL`` when called: structure and keyed digests, unless the
    level is ``forensic`` or ``air_gapped``.

    *digest_key* is the 32-byte content-digest key. ``None``, the default, uses
    the installation key at ``$NOVAFABRIC_HOME/content-digest.key``, created on
    first use. When that key cannot be read or created, ingest still succeeds and
    still withholds content; each digest is then ``null`` with a reason. Apart
    from reading the level and the key, a pure function.

    Raises :class:`OTLPIngestError` on a malformed payload or one of more than
    *max_spans* spans or *max_elements* list items, and :class:`ValueError` for a *content*
    value that is not a mode or a *digest_key* that is not 32 bytes.
    """
    mode = resolve_content_mode(content)
    # a malformed payload fails before the key is read
    spans = _fold_ids(_parse_export(payload, max_spans, max_elements))
    return _map_spans(
        spans, mode, resolve_digester(digest_key), NameScan(), MessageFields(max_elements)
    )


def _fold_ids(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*spans* with hex trace and span ids in lower case, for comparing them.

    OTLP/JSON writes an id's bytes as hex, so ``AB`` and ``ab`` are one id.
    Compared as sent, one trace split in two, a parent looked missing and a
    repeated span went unreported. Ingest compares ids and stores only an MLflow trace's, and
    trace ids of the W3C shape when asked to;
    :func:`parse_otlp_json` keeps them as sent for readers that record them.
    """

    def fold(value: str | None) -> str | None:
        return value.lower() if value and _HEX_ID.fullmatch(value) else value

    return [
        {**span, **{key: fold(span[key]) for key in ("trace_id", "span_id", "parent_span_id")}}
        for span in spans
    ]


def _span_key(span: dict[str, Any]) -> tuple[str, str]:
    return span["trace_id"], span["span_id"]


def _drop_repeats(spans: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """*spans* without exact repeats, and how many were left out.

    An exporter or a collector that retries can put one span into a request twice,
    and counted twice its tokens and cost double. Only a span with a trace id and a
    span id, sent again with the same content under the same resource and scope, is a
    repeat: two services that report one id are not one span. The whole span as sent
    is compared, not only what ingest reads, and any difference keeps both.
    """
    delivered = Counter(map(_span_key, spans))
    seen: set[tuple[str, str, bytes]] = set()
    kept = []
    # One hash per resource and scope block, however many spans it holds.
    blocks: dict[int, str] = {}

    def block_hash(part: Any) -> str:
        if id(part) not in blocks:
            text = json.dumps(part, sort_keys=True)
            blocks[id(part)] = hashlib.sha256(text.encode()).hexdigest()
        return blocks[id(part)]

    for span in spans:
        trace_id, span_id = key = _span_key(span)
        if delivered[key] > 1 and trace_id.strip("0") and span_id.strip("0"):
            sent = {
                **span["raw"],
                "traceId": trace_id,
                "spanId": span_id,
                "parentSpanId": span["parent_span_id"],
            }
            # JSON text, not ==: Python takes true, 1 and 1.0 for one value.
            whole = [*map(block_hash, span["sent_by"]), sent]
            content = hashlib.sha256(json.dumps(whole, sort_keys=True).encode()).digest()
            if (*key, content) in seen:
                continue
            seen.add((*key, content))
        kept.append(span)
    return kept, len(spans) - len(kept)


def _w3c_trace_ids(spans: list[dict[str, Any]]) -> list[str]:
    """The trace ids of *spans*, to be kept, or none: all of them or not one.

    Only the W3C shape is kept: any other text in ``traceId`` is the sender's own, and a list
    that left some out would read as the whole list.
    """
    found = sorted({span["trace_id"] for span in spans if span["trace_id"].strip("0")})
    if len(found) > MAX_SPLIT_TRACES or not all(map(_W3C_TRACE_ID.fullmatch, found)):
        return []
    return found


def _origins(spans: list[dict[str, Any]]) -> tuple[list[CallOrigin], int]:
    """The :class:`CallOrigin` of each of *spans*, and the number of trace ids."""
    traces: dict[str, int] = {}
    for span in spans:
        if span["trace_id"]:
            traces.setdefault(span["trace_id"], len(traces) + 1)
    delivered = Counter(map(_span_key, spans))
    shared: dict[tuple[str, str], int] = {}
    for span in spans:
        if span["span_id"] and delivered[_span_key(span)] > 1:
            shared.setdefault(_span_key(span), len(shared) + 1)
    return [
        CallOrigin(
            trace=traces.get(span["trace_id"], 0) if len(traces) > 1 else 0,
            shared_id=shared.get(_span_key(span), 0),
        )
        for span in spans
    ], len(traces)


def _producers(
    spans: list[dict[str, Any]], scan: NameScan
) -> tuple[list[str], str | None]:
    """The scopes that sent *spans*, and whether the mapping was tested with them.

    ``unidentified`` when a span does not say which version of what produced it,
    else ``untested`` when one names a version not in :data:`TESTED_PRODUCERS`,
    else ``tested``. For the first two, how the span's attributes were read is a
    guess: another version may use a name differently. Every span counts, because
    one this mapping does not recognise is skipped. ``None`` without any span.
    """
    names: dict[str, None] = {}
    support = set()
    for scope, own in {
        (span["scope"], own if isinstance(own, str) else "")
        for span in spans
        for own in (span["attributes"].get("novafabric.mapping_version"),)
    }:
        name, version = (_OWN_EMITTER, own) if own else scope
        if name:
            names[f"{name}@{version}" if version else name] = None
        if not name or not version or name in _SCOPES_WITH_A_FIXED_VERSION:
            support.add("unidentified")
        elif f"{name}@{version}" in TESTED_PRODUCERS or own == MAPPING_VERSION:
            support.add("tested")
        else:
            support.add("untested")
    label = next((x for x in ("unidentified", "untested", "tested") if x in support), None)
    kept = sorted(names)
    if len(kept) > MAX_PRODUCERS:
        kept = kept[: MAX_PRODUCERS - 1]
    # Redacted before the cut: part of a secret matches no rule.
    listed = [scan.bound(name, search_short=True) for name in kept]
    if len(names) > len(kept):
        listed.append(f"and {len(names) - len(kept)} more")
    return listed, label


def _cut_list(values: list[str], limit: int, scan: NameScan) -> tuple[list[str], int]:
    """The first of *values*, redacted and cut like names, and how many are not listed.

    With more than *limit*, one place is left for the line that says how many.
    """
    kept = values if len(values) <= limit else values[: limit - 1]
    # Redacted before the cut: part of a secret matches no rule.
    return [scan.bound(value, search_short=True) for value in kept], len(values) - len(kept)


def _merged_list(lists: Sequence[list[str]], unlisted: int, limit: int) -> list[str]:
    """Several :func:`_cut_list` results as one, at most *limit* entries."""
    values = [value for one in lists for value in one]
    if len(lists) > 1:
        values = sorted(set(values))
    if unlisted or len(values) > limit:
        unlisted += max(0, len(values) - (limit - 1))
        values = [*values[: limit - 1], f"and {unlisted} more"]
    return values


def _schema_urls(spans: list[dict[str, Any]], scan: NameScan) -> tuple[list[str], int, int]:
    """The schema URLs of *spans* other than :data:`SCHEMA_URL`.

    Those listed, how many more there are, and the spans with none.
    """
    sent = [span["schema_url"] for span in spans]
    unknown = sorted({url for url in sent if url and url != SCHEMA_URL})
    listed, unlisted = _cut_list(unknown, MAX_PRODUCERS, scan)
    return listed, unlisted, sent.count("")


def schema_urls_listed(results: Sequence[GenAIIngestResult]) -> list[str]:
    """The unknown schema URLs of *results*, as a capsule or a response lists them.

    At most :data:`MAX_PRODUCERS` entries; the last then says how many more. For
    several results a URL they share is named once, and one that a result left
    unlisted is counted once per result that did.
    """
    return _merged_list(
        [result.schema_urls_unknown for result in results],
        sum(result.schema_urls_unlisted for result in results),
        MAX_PRODUCERS,
    )


def dropped_keys_listed(results: Sequence[GenAIIngestResult]) -> list[str]:
    """The left-out attribute keys of *results*, as a capsule or a response lists them.

    At most :data:`MAX_DROPPED_KEYS` entries, with the rules of
    :func:`schema_urls_listed`.
    """
    return _merged_list(
        [result.dropped_keys_safe for result in results],
        sum(result.dropped_keys_unlisted for result in results),
        MAX_DROPPED_KEYS,
    )


def attribute_keys_listed(keys: Iterable[str]) -> list[str]:
    """*keys*, the sender's attribute names, as a response lists them.

    Each once, in order, searched for secrets and cut like names, at most
    :data:`MAX_DROPPED_KEYS` entries, the last of which then says how many more.
    A :class:`GenAIIngestResult` holds keys as sent, but for one with an identifier
    (:func:`~novafabric.otel.content_gate.without_identifiers`): pass
    them through this before they are shown or returned.
    """
    listed, unlisted = _cut_list(sorted(set(keys)), MAX_DROPPED_KEYS, NameScan())
    return _merged_list([listed], unlisted, MAX_DROPPED_KEYS)


def split_traces_enabled() -> bool:
    """True when the server's :data:`ENV_SPLIT_TRACES` is ``1``."""
    return os.environ.get(ENV_SPLIT_TRACES, "").strip() == "1"


def ingest_otlp_json_by_trace(
    payload: Any,
    *,
    content: ContentMode | str | None = None,
    digest_key: bytes | None = None,
    max_spans: int = MAX_SPANS,
    max_elements: int = MAX_ELEMENTS,
) -> list[GenAIIngestResult]:
    """:func:`ingest_otlp_json`, with one result per trace of the export (ADR-0344).

    Spans are grouped by ``traceId``; spans without one (or with the all-zero id,
    which OTel calls invalid) form one group. The results are in the order of each
    group's first span, and each is what :func:`ingest_otlp_json` would return for
    those spans alone, so status reasons are evaluated inside the trace. A result
    whose ``genai_spans`` is 0 is still returned, so its spans can be counted.

    An export with more than :data:`MAX_SPLIT_TRACES` trace ids is not split: the
    single result covers all of it and names ``multiple_traces``.
    """
    mode = resolve_content_mode(content)
    spans = _fold_ids(_parse_export(payload, max_spans, max_elements))
    digester = resolve_digester(digest_key)
    groups: dict[str, list[dict[str, Any]]] = {}
    for span in spans:
        trace_id = span["trace_id"] if span["trace_id"].strip("0") else ""
        groups.setdefault(trace_id, []).append(span)
    names = NameScan()  # one total for the request, however many capsules it makes
    messages = MessageFields(max_elements)  # likewise
    if sum(1 for trace_id in groups if trace_id) > MAX_SPLIT_TRACES:
        return [_map_spans(spans, mode, digester, names, messages)]
    return [_map_spans(group, mode, digester, names, messages) for group in groups.values()]


def _keep_finish_reasons(
    event: dict[str, Any],
    unmapped: dict[str, Any],
    content: _EventContent,
    result: GenAIIngestResult,
) -> None:
    """Store finish reasons in the schema's enum, beside what was sent.

    A list holding a reason with no known enum value is not written as the field:
    it is carried like a mistyped value, so nothing is invented or lost.
    """
    key = "gen_ai.response.finish_reasons"
    if key not in event:
        return
    sent: list[str] = event[key]
    known = [value for value in map(known_finish_reason, sent) if value is not None]
    if len(known) != len(sent):
        _carry(key, event.pop(key), unmapped, content, result)
        return
    event[key] = known
    attach_provider_finish_reasons(event, sent, known)


def _listed(spans: list[dict[str, Any]], key: str) -> int:
    """How many entries the *key* lists of *spans* hold, as sent."""
    return sum(len(value) for s in spans if isinstance(value := s["raw"].get(key), list))



#: Left for what is added to a record after its message fields: digests and extensions.
_LINE_ROOM_BYTES = 1024 * 1024


def _fields_that_fit(
    fields: dict[str, Any], event: dict[str, Any], unmapped: dict[str, Any]
) -> dict[str, Any]:
    """*fields* made for the record, or none when the line would pass what readers take.

    They repeat what the attributes already hold, so a large record is left as sent.
    """
    if not fields:
        return fields
    line = json.dumps({**event, **fields, "otlp.unmapped": unmapped})
    return fields if len(line) <= MAX_JSONL_LINE_BYTES - _LINE_ROOM_BYTES else {}


def _map_spans(
    spans: list[dict[str, Any]],
    mode: ContentMode,
    digester: ContentDigester,
    names: NameScan,
    messages: MessageFields,
) -> GenAIIngestResult:
    """Map parsed *spans*, which become one capsule, to their capsule events."""
    result = GenAIIngestResult(
        content_mode=mode.value,
        content_key_id=digester.key_id,
        content_digest_unavailable=digester.unavailable,
    )
    result.spans_seen = len(spans)
    withheld_before = names.withheld
    result.producers, result.producer_support = _producers(spans, names)
    sent = spans  # repeats included: each is a span of its block
    spans, result.spans_repeated = _drop_repeats(spans)
    result.span_events_not_kept = _listed(spans, "events")
    result.span_links_not_kept = _listed(spans, "links")
    origins, result.trace_count = _origins(spans)
    result.trace_ids = _w3c_trace_ids(spans)
    check = _TraceCheck()
    framework_tools = _framework_tool_spans(spans)
    mlflow_traces = _mlflow_traces(spans, names)
    call_keys: list[tuple[str, str]] = []  # the span of each record of model_calls
    for span, origin in zip(spans, origins, strict=True):
        attrs = span["attributes"]
        # ADR-0098: translate the OpenInference vocabulary (LangChain,
        # LlamaIndex, CrewAI, Phoenix) into gen_ai.* BEFORE the filter below,
        # so those spans take the identical classification and passthrough
        # path as natively-emitted ones. Non-OpenInference spans pass through
        # untouched.
        attrs = translate_openinference(attrs)
        attrs = translate_langfuse(attrs)
        attrs = _fill_usage(_fill_provider(attrs))
        check.span(span, attrs)
        genai = any(k.startswith("gen_ai.") for k in attrs)
        agentic = _agentic_run(attrs, names)
        if "agenticrun.uid" in agentic:
            result.agentic_run_uids.add(agentic["agenticrun.uid"])
        # An approval span makes no call, so it is read only where nothing else is.
        if not genai and (approval := _approval_record(span, agentic, names)) is not None:
            record, unkept = approval
            result.approval_events.append(record)
            result.dropped_keys += sorted(attrs.keys() - agentic.keys()) + unkept
            continue
        outcome = _guardrail_outcome(span, attrs)
        if outcome is not None:
            result.guardrail_events.append(_guardrail_record(span, attrs, outcome, names))
            # Recorded here, unless the span is also a model or tool call.
            if not genai or _classify(attrs) == "unclassified":
                copied = {_RAIL_STOP_KEY, _RAIL_NAME_KEY, _RAIL_TYPE_KEY, _RELAY_TARGET_KEY}
                for key in span["attributes"].keys() - copied:
                    result.dropped_keys.append(key)
                continue
        if not genai or _repeats_framework_tool_call(span, framework_tools):
            result.skipped_spans += 1
            continue

        kind = _classify(attrs)
        if kind == "unclassified":
            result.unclassified_spans += 1
            result.dropped_keys += span["attributes"]  # the capsule has only the count
            continue

        if outcome is not None:
            result.guardrail_call_spans += 1
        if kind != "model":
            # No tool or agent record carries content keys: list them, never silent.
            for key in sorted(_CONTENT_KEYS & attrs.keys()):
                result.dropped_keys.append(key)

        if kind == "agent":
            result.agent_span_count += 1
            if result.agent is None and not is_workflow_function(attrs):
                agent_name = attrs.get("gen_ai.agent.name")
                result.agent = {
                    "agent_name": names.bound(str(agent_name) if agent_name else span["name"]),
                    "provider": attrs.get("gen_ai.system"),
                }
            # The uid is kept in the manifest; the rest of the run is not.
            kept_uid = {"agenticrun.uid"} & agentic.keys()
            _split_unknown({k: v for k, v in attrs.items() if k not in kept_uid}, result)
            continue

        if kind == "model" and result.agent is None and attrs.get("gen_ai.agent.name"):
            result.agent = {
                "agent_name": names.bound(str(attrs["gen_ai.agent.name"])),
                "provider": attrs.get("gen_ai.system"),
            }

        attr_severity = _span_attr_severity(attrs)
        severity = most_severe(attr_severity, _event_severity(span["events"]))
        if attr_severity is not None:
            # Consumed (ADR-0127 P4): no longer "unknown". A malformed pair
            # decides nothing and stays visible under otlp.unmapped.
            attrs = {
                k: v
                for k, v in attrs.items()
                if k not in (SEVERITY_NUMBER_ATTR, SEVERITY_TEXT_ATTR)
            }
        airflow = _airflow_identity(attrs, names)
        mlflow = mlflow_traces.get(span["trace_id"], {}) if _is_mlflow_span(span) else {}
        kept = airflow.keys() | agentic.keys() | {_MLFLOW_NAMES[field] for field in mlflow}
        attrs = {k: v for k, v in attrs.items() if k not in kept}
        tool_name = attrs.get("gen_ai.tool.name")
        tool_name = str(tool_name) if tool_name else span["name"]
        check.call(span, kind, attrs, tool_name)
        event = _base_event(span, severity, incomplete="error" if kind == "tool" else "partial")
        # The default content mode withholds content and keeps its shape and
        # digest; FULL stores it and lists its digests.
        gate = _EventContent(digester, withhold=mode is not ContentMode.FULL, scan=names)
        passthrough = _MODEL_KEYS | _CONTENT_KEYS if kind == "model" else _TOOL_KEYS
        if gate.withhold:
            passthrough = passthrough - _CONTENT_KEYS
        content_attrs = (
            {k: attrs[k] for k in _CONTENT_KEYS & attrs.keys()} if kind == "model" else {}
        )
        _gate_content(span, content_attrs, event, gate, result)
        for key in sorted(passthrough & attrs.keys()):
            # Content keys land here only when the span carried them (ADR-0021).
            event[key] = attrs[key]
        # Langfuse links a prompt to a generation only.
        also = SOURCE_PROMPT_KEYS if kind == "model" else frozenset()
        unmapped = _split_unknown(attrs, result, also=also, content=gate)
        for key in _USAGE_KEYS:
            if key not in event:
                continue
            count = _as_count(event[key])
            if count is not None:
                event[key] = count
                continue
            # kept for the reader, but never presented as measured usage
            _carry(key, event.pop(key), unmapped, gate, result)
        if kind == "model":
            # What the source reported, as every writer states it; a missing count is
            # left out here and above, never filled with a 0.
            event["nova.usage"] = {
                key.removeprefix("gen_ai.usage."): event[key]
                for key in _USAGE_KEYS
                if key in event
            }
            totals = (_as_count(attrs.get(key)) for key in _TOTAL_USAGE_KEYS)
            total = next((count for count in totals if count is not None), None)
            if total is not None:
                event["nova.usage"]["total_tokens"] = total
        for key in sorted(_FIELD_TYPES.keys() & event.keys()):
            if not _FIELD_TYPES[key](event[key]):
                _carry(key, event.pop(key), unmapped, gate, result)
        _keep_finish_reasons(event, unmapped, gate, result)
        if not gate.withhold:
            if kind == "model":
                parsed: dict[str, Any] = {}
                for name in messages.not_fields(event):
                    sent_value = event.pop(name)
                    _carry(name, sent_value, unmapped, gate, result)
                    if (value := messages.from_text(name, sent_value)) is not None:
                        parsed[name] = value
                # What the source sent under the field's own name goes before what is
                # made from the other message attributes.
                made = {**messages.of(event), **parsed}
            else:
                made = messages.of_tool(unmapped)
            event.update(_fields_that_fit(made, event, unmapped))
        if airflow:
            fields = _AIRFLOW_NAMES | {k: name for k, (name, _) in _AIRFLOW_NUMBERS.items()}
            event.setdefault("extensions", {})[AIRFLOW_EXTENSION_KEY] = {
                fields[key]: airflow[key] for key in sorted(airflow)
            }
        if mlflow:
            event.setdefault("extensions", {})[MLFLOW_EXTENSION_KEY] = dict(mlflow)
        if agentic:
            event.setdefault("extensions", {})[AGENTIC_RUN_EXTENSION_KEY] = {
                _AGENTIC_RUN_NAMES[key]: agentic[key] for key in sorted(agentic)
            }
        if unmapped:
            event["otlp.unmapped"] = unmapped
        gate.attach(event)
        event["schema_version"] = CAPSULE_SCHEMA_VERSION

        if kind == "tool":
            event.update(_TOOL_NOT_REPORTED)
            # A span need not have a name; the schema's tool_name may not be empty.
            event["tool_name"] = names.bound(tool_name) or "unknown"
            result.filled_fields.update(
                f"tool_call.{key}" for key, value in _TOOL_NOT_REPORTED.items() if value
            )
            if not attrs.get("gen_ai.tool.name"):
                result.filled_fields.add("tool_call.tool_name")
            result.tool_calls.append(event)
            result.tool_call_origins.append(origin)
        else:
            if "gen_ai.operation.name" not in event:
                event["gen_ai.operation.name"] = "chat"
                result.filled_fields.add("model_call.gen_ai.operation.name")
            event["semconv_version"] = SEMCONV_VERSION
            result.filled_fields.add("model_call.semconv_version")
            result.model_calls.append(event)
            result.model_call_origins.append(origin)
            call_keys.append(_span_key(span))

    _link_repeated_calls(result.model_calls, call_keys, spans)
    result.span_events_not_kept -= len(result.approval_events)  # those are records now
    # Appended per span and made unique once: a search per key was quadratic.
    result.unmapped_keys = sorted(set(result.unmapped_keys))
    result.dropped_attributes = len(result.dropped_keys)
    # In order, so that which names the search budget leaves out does not change by run.
    result.dropped_keys = sorted(
        {without_identifiers(key, names) for key in sorted(set(result.dropped_keys))}
    )
    result.withheld_keys = sorted(set(result.withheld_keys))
    result.status_reasons = check.finish()
    # After the records, whose names get the request's search budget first.
    (
        result.schema_urls_unknown,
        result.schema_urls_unlisted,
        result.schema_url_missing_spans,
    ) = _schema_urls(sent, names)
    result.dropped_keys_safe, result.dropped_keys_unlisted = _cut_list(
        result.dropped_keys, MAX_DROPPED_KEYS, names
    )
    result.names_withheld = names.withheld - withheld_before
    return result


# ── OTLP/protobuf decoding (ADR-0177) ────────────────────────────────────────


def _b64_to_hex(value: Any) -> Any:
    """Convert a base64 string to lowercase hex; pass non-base64 through unchanged."""
    if not isinstance(value, str) or not value:
        return value
    import base64
    import binascii

    try:
        return base64.b64decode(value, validate=True).hex()
    except (binascii.Error, ValueError):
        return value  # already hex or malformed — leave as-is for parse_otlp_json


def _normalize_protobuf_ids(payload: dict[str, Any]) -> None:
    """Convert trace/span IDs from base64 (MessageToDict) to hex (OTLP/JSON), in place.

    ``google.protobuf.json_format.MessageToDict`` encodes proto ``bytes`` fields as
    base64, but the OTLP/JSON convention — which :func:`parse_otlp_json` follows —
    uses lowercase hex for ``traceId``/``spanId``/``parentSpanId``. Normalizing here
    lets both wire encodings produce identical normalized spans.
    """
    for rs in payload.get("resourceSpans", []) or []:
        for ss in rs.get("scopeSpans", []) or []:
            for sp in ss.get("spans", []) or []:
                for key in ("traceId", "spanId", "parentSpanId"):
                    if key in sp:
                        sp[key] = _b64_to_hex(sp[key])


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    """The protobuf varint at *pos* and the position after it; ``(0, end)`` when cut off."""
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            break
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
    return 0, len(data)


#: ``field number -> (repeated, table of the message or None, whether it is a span)``.
_WireTable = dict[int, tuple[bool, "_WireTable | None", bool]]


def _wire_table(message: Any, built: dict[str, _WireTable]) -> _WireTable:
    """What :func:`_check_wire_counts` needs to know of *message* and those inside it."""
    table = built.get(message.full_name)
    if table is not None:
        return table
    table = built[message.full_name] = {}  # before its fields: an AnyValue holds itself
    for spec in message.fields:
        repeated = getattr(spec, "is_repeated", None)
        if repeated is None:  # an older protobuf
            repeated = spec.label == spec.LABEL_REPEATED
        inner = spec.message_type
        if repeated or inner is not None:
            table[spec.number] = (
                bool(repeated),
                None if inner is None else _wire_table(inner, built),
                inner is not None and inner.name == "Span",
            )
    return table


def _check_wire_counts(data: bytes, request: Any, max_spans: int, max_elements: int) -> None:
    """Refuse an ``ExportTraceServiceRequest`` of too many spans or elements, not decoded.

    Decoded, each empty item already costs far more than its two bytes. *request* is the
    message's descriptor, so every repeated field of the schema is counted. It stops
    reading at bytes that are not protobuf: the decoder refuses those.
    """
    spans = elements = 0
    table = _wire_table(request, {})
    pos, end = 0, len(data)
    outer: list[tuple[_WireTable, int, int]] = []
    while True:
        if pos >= end:
            if not outer:
                return
            table, pos, end = outer.pop()
            continue
        tag = data[pos]
        if tag < 0x80:
            pos += 1
        else:
            tag, pos = _varint(data, pos)
        wire = tag & 7
        if wire == 2:
            if pos < end and data[pos] < 0x80:
                size, pos = data[pos], pos + 1
            else:
                size, pos = _varint(data, pos)
            after = pos + size
            found = table.get(tag >> 3)
            if found is None:  # a scalar, or unknown to the schema: never objects
                pos = after
                continue
            repeated, inner, is_span = found
            if repeated:
                elements += 1
                if elements > max_elements:
                    raise _too_many_elements(max_elements)
            if is_span:
                spans += 1
                if spans > max_spans:
                    raise _too_many_spans(max_spans)
            if inner is None or len(outer) >= _MAX_WIRE_DEPTH:
                pos = after
                continue
            outer.append((table, after, end))
            table, end = inner, min(after, end)
        elif wire == 0:
            _, pos = _varint(data, pos)
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        elif wire not in (3, 4):  # a group mark has no bytes of its own
            pos = end = len(data)
            outer.clear()


def _protobuf_to_payload(
    data: bytes, max_spans: int = MAX_SPANS, max_elements: int = MAX_ELEMENTS
) -> dict[str, Any]:
    """Decode a binary OTLP ``ExportTraceServiceRequest`` into the OTLP/JSON dict shape."""
    try:
        from google.protobuf.json_format import MessageToDict
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
    except ImportError as exc:  # pragma: no cover - import guard
        raise OTLPIngestError(
            "OTLP/protobuf ingest requires the 'otlp' extra: "
            "pip install 'novafabric[otlp]' (adds opentelemetry-proto, Apache-2.0)."
        ) from exc

    _check_wire_counts(data, ExportTraceServiceRequest.DESCRIPTOR, max_spans, max_elements)
    req = ExportTraceServiceRequest()
    try:
        req.ParseFromString(data)
    except Exception as exc:  # protobuf DecodeError and friends
        raise OTLPIngestError("not a decodable OTLP/protobuf trace export") from exc

    payload: dict[str, Any] = MessageToDict(req)
    # MessageToDict omits empty repeated fields, so a zero-span export yields {}.
    # An empty OTLP request is valid and means "no spans" — normalize it so the
    # JSON parser sees an (empty) resourceSpans array instead of raising.
    payload.setdefault("resourceSpans", [])
    _normalize_protobuf_ids(payload)
    return payload


def parse_otlp_protobuf(data: bytes) -> list[dict[str, Any]]:
    """Flatten an OTLP/**protobuf** trace export into normalized span dicts (ADR-0177).

    Decodes the binary ``ExportTraceServiceRequest`` and reuses
    :func:`parse_otlp_json`, so the two wire encodings converge on identical
    normalized spans. Requires the ``otlp`` extra (opentelemetry-proto).
    """
    return parse_otlp_json(_protobuf_to_payload(data))


def ingest_otlp_protobuf(
    data: bytes,
    *,
    content: ContentMode | str | None = None,
    digest_key: bytes | None = None,
    max_bytes: int = MAX_OTLP_TRACES_BYTES,
    max_spans: int = MAX_SPANS,
    max_elements: int = MAX_ELEMENTS,
) -> GenAIIngestResult:
    """Map an OTLP/**protobuf** trace export to capsule events (ADR-0177).

    Binary sibling of :func:`ingest_otlp_json`; both converge on identical events
    for the same spans, and *content* and *digest_key* mean the same. *data* over
    *max_bytes*, or of more than *max_spans* spans or *max_elements* list items, is refused
    before it is decoded.
    Requires the ``otlp`` extra (opentelemetry-proto).
    """
    _check_size(len(data), max_bytes, "OTLP export")
    return ingest_otlp_json(
        _protobuf_to_payload(data, max_spans, max_elements),
        content=content,
        digest_key=digest_key,
        max_spans=max_spans,
        max_elements=max_elements,
    )


def ingest_otlp_protobuf_by_trace(
    data: bytes,
    *,
    content: ContentMode | str | None = None,
    digest_key: bytes | None = None,
    max_bytes: int = MAX_OTLP_TRACES_BYTES,
    max_spans: int = MAX_SPANS,
    max_elements: int = MAX_ELEMENTS,
) -> list[GenAIIngestResult]:
    """Binary sibling of :func:`ingest_otlp_json_by_trace` (needs the ``otlp`` extra).

    *max_bytes*, *max_spans* and *max_elements* mean what they do for :func:`ingest_otlp_protobuf`.
    """
    _check_size(len(data), max_bytes, "OTLP export")
    return ingest_otlp_json_by_trace(
        _protobuf_to_payload(data, max_spans, max_elements),
        content=content,
        digest_key=digest_key,
        max_spans=max_spans,
        max_elements=max_elements,
    )


# ── capsule writing ──────────────────────────────────────────────────────────


def _parse_iso(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _origin_spans(
    result: GenAIIngestResult, root_span_id: str, new_span_id: Callable[[], str]
) -> tuple[list[dict[str, Any]], dict[CallOrigin, str]]:
    """The ``trace.jsonl`` spans that keep mixed calls apart, and the one per origin.

    Without them, the calls of two traces in one capsule read as one run, and two
    calls that contradict each other as two ordinary calls. The spans are
    NovaFabric's own, like the ingest span they hang from: they group records, and
    their times and status come from those records. A trace's span comes first, and
    under it one for each span id that its calls share.
    """
    members: dict[CallOrigin, list[dict[str, Any]]] = {}
    for records, origins in (
        (result.model_calls, result.model_call_origins),
        (result.tool_calls, result.tool_call_origins),
    ):
        for record, origin in zip(records, origins, strict=False):
            for group in {CallOrigin(origin.trace), origin} - {CallOrigin()}:
                members.setdefault(group, []).append(record)
    ids = {CallOrigin(): root_span_id}
    spans = []
    for group in sorted(members):
        records = members[group]
        started = min((r["started_at"] for r in records if "started_at" in r), default=None)
        finished = max((r["finished_at"] for r in records if "finished_at" in r), default=None)
        start, end = _parse_iso(started or ""), _parse_iso(finished or "")
        duration = int((end - start).total_seconds() * 1000) if start and end else None
        attributes: dict[str, Any] = {"calls": len(records)}
        if group.trace:
            attributes["trace_number"] = group.trace
        failed = any(r.get("status") != "success" for r in records)
        ids[group] = new_span_id()
        spans.append({
            "span_id": ids[group],
            "parent_span_id": ids[CallOrigin(group.trace if group.shared_id else 0)],
            "name": (
                "novafabric.otlp_ingest.shared_span_id"
                if group.shared_id
                else "novafabric.otlp_ingest.trace"
            ),
            "started_at": started,
            "finished_at": finished,
            "duration_ms": duration if duration is None or duration >= 0 else None,
            "status": "error" if failed or group.shared_id else "ok",
            "attributes": attributes,
        })
    return spans, ids


def write_ingest_capsule_finalized(
    result: GenAIIngestResult,
    base_dir: Path,
    *,
    run_id: str | None = None,
    keep_trace_ids: bool = False,
) -> tuple[Path, FinalizeResult]:
    """Write a :class:`GenAIIngestResult` as a run capsule and finalize it.

    Reuses the native capture utilities (``CapsuleWriter``, environment lock,
    replay policy) so the capsule passes ``nova validate``, then finalizes it
    through :func:`~novafabric.capture.finalize.finalize_in_process_capsule` —
    the ADR-0009 main scan, manifest redaction, lineage, residual pass,
    ADR-0251 ``evidence_digests``, manifest gate and opt-in seal that
    ``nova capture`` runs. The manifest records ``capture_mode: otel-import``
    and ``metadata.capture_level: ingested-otlp`` (honestly lower-fidelity than
    native capture, ADR-0021 §4; unchanged by sealing, THREAT_MODEL I-12).

    The source's trace and span ids are not kept. With *keep_trace_ids* the trace ids, when
    every one has the W3C shape, are kept in ``metadata.otlp.trace_ids`` so that a later
    reading of the source can be matched (:mod:`novafabric.interop.langfuse_correlate`).

    Never raises from finalization: a failure leaves the capsule — with every
    ingested record — unsealed, and ``metadata.finalization_error`` says why.
    Returns the capsule directory and what finalization did.
    """
    from novafabric import __version__, _fast_yaml
    from novafabric.capture._ulid import new_span_id, new_ulid
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.env import capture_environment, dump_env_lock, host_info
    from novafabric.capture.events import STATED_BY_KEY, GuardrailEvent, HumanApprovalEvent
    from novafabric.capture.finalize import finalize_in_process_capsule
    from novafabric.capture.orchestrator import _now
    from novafabric.capture.replay import minimal_replay_policy

    run_id = run_id or new_ulid()
    events = result.model_calls + result.tool_calls
    starts = sorted(e["started_at"] for e in events if "started_at" in e)
    ends = sorted(e["finished_at"] for e in events if "finished_at" in e)
    now = _now()
    # With no start, the earliest end: the ingest time would follow the finish.
    created_at = starts[0] if starts else ends[0] if ends else now
    finished_at = ends[-1] if ends else created_at
    duration_ms = 0
    start_dt, end_dt = _parse_iso(created_at), _parse_iso(finished_at)
    if start_dt and end_dt and end_dt >= start_dt:
        duration_ms = int((end_dt - start_dt).total_seconds() * 1000)
    # Always written by NovaFabric; the rest only when the export did not give it.
    filled = result.filled_fields | {
        "manifest.mutating_tool_count",
        "manifest.working_directory",
    }
    if not starts:
        filled.add("manifest.created_at")
    if not ends:
        filled.add("manifest.finished_at")
    if not (starts and ends and start_dt and end_dt and end_dt >= start_dt):
        filled.add("manifest.duration_ms")
    if any(not record["timestamp_utc"] for record in result.guardrail_events):
        filled.add("guardrail_event.timestamp_utc")
    for approved in result.approval_events:
        if not approved["timestamp_utc"]:
            filled.add("human_approval.timestamp_utc")
        for key in ("approver_id", "target_run_id"):
            if approved[key] == _NOT_STATED:
                filled.add(f"human_approval.{key}")

    writer = CapsuleWriter(run_id, base_dir)
    writer.open()
    # The root of this capsule's trace, and every record's parent unless the export
    # was mixed. The exporter's own span ids and parent links are not kept.
    root_span_id = new_span_id()
    origin_spans, parents = _origin_spans(result, root_span_id, new_span_id)
    # A result built by hand has no origins: its calls hang from the root.
    unknown = repeat(CallOrigin())
    for record, origin in zip(result.model_calls, chain(result.model_call_origins, unknown)):
        parent = parents[origin]
        writer.append_model_call(
            {"model_call_id": new_ulid(), "parent_span_id": parent, **record}
        )
    for record, origin in zip(result.tool_calls, chain(result.tool_call_origins, unknown)):
        parent = parents[origin]
        writer.append_tool_call(
            {"tool_call_id": new_ulid(), "parent_span_id": parent, **record}
        )
    for record in result.guardrail_events:
        rail = GuardrailEvent(
            run_id=run_id,
            capsule_id=run_id,
            # Like created_at: the ingest time when the span carries none.
            **{**record, "timestamp_utc": record["timestamp_utc"] or now},
        )
        writer.append_jsonl(
            "guardrail_events.jsonl",
            {
                "event_type": "GuardrailEvaluated",
                **rail.model_dump(),
                "novafabric.mapping_version": MAPPING_VERSION,
            },
        )
    for approved in result.approval_events:
        approval = HumanApprovalEvent(
            run_id=run_id,
            capsule_id=run_id,
            timestamp_utc=approved["timestamp_utc"] or now,
            approver_id=approved["approver_id"],
            action=approved["action"],
            target_run_id=approved["target_run_id"],
        )
        writer.append_jsonl(
            "human_approvals.jsonl",
            {
                **approval.model_dump(),
                STATED_BY_KEY: "otlp-sender",
                "extensions": approved["extensions"],
                "novafabric.mapping_version": MAPPING_VERSION,
            },
        )

    reasons = list(result.status_reasons)
    if not reasons and any(e.get("status", "success") != "success" for e in events):
        reasons = ["call_not_successful"]  # a result built by hand, not by ingest

    writer.append_trace_span({
        "span_id": root_span_id,
        "parent_span_id": None,
        "name": "novafabric.otlp_ingest",
        "started_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": "error" if reasons else "ok",
        "attributes": {
            "capture_level": CAPTURE_LEVEL,
            "spans_seen": result.spans_seen,
            "spans_ingested": result.genai_spans,
            "spans_skipped": result.skipped_spans + result.unclassified_spans,
        },
    })
    for origin_span in origin_spans:
        writer.append_trace_span(origin_span)

    # Every file is written before finalization, which scans them all (ADR-0009).
    # env.lock describes the importing machine as it is now, so it is stamped with
    # the ingest time, not with a time copied from the export.
    env_lock = capture_environment(now, run_id)
    # The schema defines this one as the run's start, equal to the capsule's created_at.
    env_lock["runtime"]["wallclock_at_start"] = created_at
    writer.write_text("env.lock", dump_env_lock(env_lock))
    writer.write_text("replay.yaml", _fast_yaml.dump(minimal_replay_policy()))

    metadata = {
        "capture_level": CAPTURE_LEVEL,
        # This machine's clock. created_at/finished_at come from the spans.
        "otlp.ingested_at": now,
        "otlp.mapping_version": MAPPING_VERSION,
        "otlp.spans_seen": str(result.spans_seen),
        "otlp.spans_ingested": str(result.genai_spans),
        "otlp.spans_skipped": str(result.skipped_spans + result.unclassified_spans),
        "otlp.spans_repeated": str(result.spans_repeated),
        # env.lock and host describe the machine that imported, not the traced run.
        "otlp.environment_scope": "importer",
        "otlp.filled_fields": json.dumps(sorted(filled)),
    }
    if result.request_digest is not None:
        metadata["otlp.request_digest"] = result.request_digest
    if result.span_events_not_kept:
        metadata["otlp.span_events_not_kept"] = str(result.span_events_not_kept)
    if result.span_links_not_kept:
        metadata["otlp.span_links_not_kept"] = str(result.span_links_not_kept)
    if result.schema_url_missing_spans:
        metadata["otlp.schema_url_missing_spans"] = str(result.schema_url_missing_spans)
    if urls := schema_urls_listed([result]):
        # The sender's text, as ASCII JSON: no control or bidi character is printed.
        metadata["otlp.schema_urls_unknown"] = json.dumps(urls)
    if result.names_withheld:
        metadata["otlp.names_withheld"] = str(result.names_withheld)
    if result.dropped_attributes:
        metadata["otlp.attributes_dropped"] = str(result.dropped_attributes)
        # The sender's text, as ASCII JSON, like the schema URLs above.
        metadata["otlp.dropped_attribute_keys"] = json.dumps(dropped_keys_listed([result]))
    if result.trace_count > 1:
        metadata["otlp.trace_count"] = str(result.trace_count)
    if keep_trace_ids and result.trace_ids:
        metadata["otlp.trace_ids"] = ",".join(result.trace_ids)
    if result.producer_support is not None:
        # The names are the sender's text: JSON, so that no name can pass for two.
        metadata["otlp.producers"] = json.dumps(result.producers, ensure_ascii=False)
        metadata["otlp.producer_support"] = result.producer_support
    if reasons:
        metadata["otlp.status_reasons"] = ",".join(reasons)
    if result.agentic_run_uids:
        uids = sorted(result.agentic_run_uids)[:_MAX_AGENTIC_RUN_UIDS]
        metadata["otlp.agentic_run_uids"] = json.dumps(uids)
    if result.agent and result.agent.get("agent_name"):
        metadata["otlp.agent_name"] = bound_name(str(result.agent["agent_name"]))
    if result.content_mode is not None:
        # What was kept of message content: "digest" (the default) or "full".
        metadata["otlp.content"] = str(result.content_mode)
        # Digests compare only under the same key: record which key, or why none.
        if result.content_key_id is not None:
            metadata["otlp.content_key_id"] = str(result.content_key_id)
        if result.content_digest_unavailable is not None:
            metadata["otlp.content_digest_unavailable"] = str(result.content_digest_unavailable)

    # The spans ran elsewhere: the importing server's cwd is not where the run
    # happened, and recording it was false provenance that also leaked the server's
    # path (review misc-3-13; ADR-0307 treats `host` the same way).
    working_dir = "(otlp-import)"
    manifest: dict[str, Any] = {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": "partial" if reasons else "success",
        "command": [],  # SDK/ingest-driven run — no argv (schema-sanctioned).
        "capture_mode": "otel-import",
        "novafabric_version": __version__,
        "working_directory": working_dir,
        # ADR-0307: the spans ran elsewhere, so the importer's own Slurm job
        # (if any) is not this run's job.
        "host": host_info(scheduler_context=False),
        "environment_ref": "env.lock",
        "replay_policy_ref": "replay.yaml",
        "redaction_proof_ref": "redaction-proof.json",
        "trace_ref": "trace.jsonl",
        "trace_root_span_id": root_span_id,
        "model_calls_ref": "model-calls.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "assets_ref": "assets.jsonl",
        "inputs": [],
        "outputs": [],
        "model_call_count": result.model_call_count,
        "tool_call_count": len(result.tool_calls),
        "mutating_tool_count": 0,
        "metadata": metadata,
    }
    if result.approval_events:
        manifest["human_approvals_ref"] = "human_approvals.jsonl"
    # Main scan, manifest redaction, lineage, residual pass, evidence_digests,
    # gate and opt-in seal: the path `nova capture` uses. Never raises.
    finalized = finalize_in_process_capsule(
        writer.capsule_dir, manifest, run_id=run_id, writer=writer
    )
    return base_dir / run_id, finalized


def write_ingest_capsule(
    result: GenAIIngestResult, base_dir: Path, *, run_id: str | None = None
) -> Path:
    """Write and finalize a run capsule; return its directory.

    See :func:`write_ingest_capsule_finalized`, which also returns whether the
    capsule was sealed and, if finalization failed, why.
    """
    capsule_dir, _ = write_ingest_capsule_finalized(result, base_dir, run_id=run_id)
    return capsule_dir
