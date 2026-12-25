"""OpenInference → OTel GenAI attribute mapping (ADR-0098, experimental).

Why this exists
---------------
``genai_ingest`` classifies spans purely on ``gen_ai.*`` attributes, so traces
emitted by the OpenInference-instrumented ecosystem — LangChain, LlamaIndex,
CrewAI, DSPy, and Arize Phoenix — arrived as ``unclassified`` and were
dropped. Those libraries carry the same facts under a different vocabulary
(``llm.model_name`` rather than ``gen_ai.request.model``, and so on).

Design
------
This module **translates, it does not classify**. It rewrites a span's
attribute dict into the ``gen_ai.*`` vocabulary and hands it back; every
downstream step in ``genai_ingest`` — classification, passthrough
allow-lists, event construction, unmapped-key accounting — then works
unchanged. One vocabulary, one code path, so the two ingest routes cannot
drift in how they classify or what they preserve.

Honesty rules (ADR-0098, ADR-0021 §4)
-------------------------------------
- **Nothing is fabricated.** A ``gen_ai.*`` key is written only when the
  corresponding OpenInference attribute is actually present.
- **Existing ``gen_ai.*`` wins.** A span carrying both vocabularies (some
  instrumentations dual-emit) keeps its native values; the translation never
  overwrites them.
- **Content stays content.** ``input.value``/``output.value`` and the
  ``llm.*_messages`` families map onto the ``gen_ai`` *content* keys, so they
  follow the same ADR-0021 policy path as natively-emitted content rather
  than sneaking in through a second, unpoliced route.
- **Nothing is silently discarded.** Untranslated ``openinference.*``/``llm.*``
  keys keep their original names and are reported by the existing
  unmapped/dropped-key accounting. Their *values* are not stored in the capsule:
  that includes the flattened ``llm.input_messages.<i>.message.*`` family, which
  is not mapped (only the exact keys in :data:`CONTENT_MAP` are).

OpenInference is an Apache-2.0 specification (Tier A per ADR-0024); this is a
hand-written mapping table, so no dependency is added.
"""

from __future__ import annotations

import json
import math
from typing import Any, Final

#: Marker attribute every OpenInference instrumentation sets. Its presence is
#: what tells us a span speaks this vocabulary at all.
SPAN_KIND_KEY: Final[str] = "openinference.span.kind"

#: OpenInference span kinds → the ``gen_ai.operation.name`` that
#: ``genai_ingest._classify`` already understands.
#:
#: RETRIEVER/EMBEDDING/RERANKER deliberately map to ``chat``-adjacent model
#: operations rather than being invented as new event kinds: the capsule
#: schema has no retrieval primitive today, and inventing one here would put
#: a schema decision in a translation table. They surface as model calls; the
#: mapped attributes are kept and the others are listed as dropped (lossy).
SPAN_KIND_TO_OPERATION: Final[dict[str, str]] = {
    "LLM": "chat",
    "CHAIN": "invoke_agent",
    "AGENT": "invoke_agent",
    "TOOL": "execute_tool",
    "RETRIEVER": "embeddings",
    "EMBEDDING": "embeddings",
    "RERANKER": "embeddings",
    # Not a model call: the ingest records it only when it does not show a pass.
    "GUARDRAIL": "guardrail",
    "EVALUATOR": "chat",
}

#: Direct 1:1 attribute renames. Structural and metric facts only — content
#: is handled separately below so it stays on the ADR-0021 path.
ATTRIBUTE_MAP: Final[dict[str, str]] = {
    "llm.model_name": "gen_ai.request.model",
    "llm.provider": "gen_ai.system",
    "llm.system": "gen_ai.system",
    "llm.token_count.prompt": "gen_ai.usage.input_tokens",
    "llm.token_count.completion": "gen_ai.usage.output_tokens",
    "tool.name": "gen_ai.tool.name",
    "tool.description": "gen_ai.tool.description",
    "tool_call.id": "gen_ai.tool.call.id",
    "graph.node.id": "gen_ai.agent.id",
    "graph.node.name": "gen_ai.agent.name",
}

#: Content attributes → ``gen_ai`` content keys (``_CONTENT_KEYS`` in
#: ``genai_ingest``). Kept separate from :data:`ATTRIBUTE_MAP` so it is
#: obvious at a glance which half of this table carries model text.
CONTENT_MAP: Final[dict[str, str]] = {
    "input.value": "gen_ai.input.messages",
    "output.value": "gen_ai.output.messages",
    "llm.input_messages": "gen_ai.input.messages",
    "llm.output_messages": "gen_ai.output.messages",
    "llm.prompts": "gen_ai.request.messages",
}

#: ``llm.invocation_parameters`` is a JSON *string* holding the sampling
#: parameters that GenAI models as first-class attributes. Only these keys are
#: lifted out; anything else in the blob stays untouched in the original
#: attribute so nothing is lost.
_INVOCATION_PARAM_MAP: Final[dict[str, str]] = {
    "temperature": "gen_ai.request.temperature",
    "top_p": "gen_ai.request.top_p",
    "top_k": "gen_ai.request.top_k",
    "max_tokens": "gen_ai.request.max_tokens",
    "frequency_penalty": "gen_ai.request.frequency_penalty",
    "presence_penalty": "gen_ai.request.presence_penalty",
    "seed": "gen_ai.request.seed",
    "stop": "gen_ai.request.stop_sequences",
}

_INVOCATION_PARAMS_KEY: Final[str] = "llm.invocation_parameters"

#: NeMo Agent Toolkit's own span kind (``nvidia-nat-core`` 1.10.0,
#: ``nat/observability/exporter/span_exporter.py``). It exports functions,
#: workflows and tasks all as OpenInference ``CHAIN``
#: (``nat/plugins/opentelemetry/span_converter.py``), so only this tells them
#: apart. A deployment that renames the ``nat.`` prefix (``NAT_SPAN_PREFIX``) is
#: not recognised and keeps the plain ``CHAIN`` mapping.
AGENT_TOOLKIT_KIND_KEY: Final[str] = "nat.span.kind"

#: The function name the toolkit gives the workflow's entry function
#: (``nat/builder/component_utils.py:WORKFLOW_COMPONENT_NAME``).
_WORKFLOW_FUNCTION: Final[str] = "<workflow>"


def is_openinference_span(attrs: dict[str, Any]) -> bool:
    """True if *attrs* looks like an OpenInference span.

    Requires the explicit span-kind marker, or an ``llm.``/``tool.`` attribute
    we know how to translate. Deliberately strict: a span carrying some
    unrelated ``llm.``-prefixed vendor attribute should not be dragged through
    a translation that would not produce anything meaningful.
    """
    if SPAN_KIND_KEY in attrs:
        return True
    return any(key in attrs for key in ATTRIBUTE_MAP) or any(
        key in attrs for key in CONTENT_MAP
    )


def finite_or_text(literal: str) -> float | str:
    """``json`` ``parse_float``: the literal itself when it is too large for a float."""
    number = float(literal)  # "1e400" parses to infinity
    return number if math.isfinite(number) else literal


def _lift_invocation_parameters(
    attrs: dict[str, Any], out: dict[str, Any]
) -> None:
    """Lift sampling parameters out of the JSON-string blob, if parseable."""
    raw = attrs.get(_INVOCATION_PARAMS_KEY)
    if not isinstance(raw, str) or not raw.strip():
        return
    try:
        # NaN/Infinity stay text: the bare literals are not JSON in a capsule.
        params = json.loads(raw, parse_constant=str, parse_float=finite_or_text)
    except (ValueError, TypeError, RecursionError):
        return  # malformed → leave the original attribute alone, lose nothing
    if not isinstance(params, dict):
        return
    for source, target in _INVOCATION_PARAM_MAP.items():
        if source in params and target not in out:
            out[target] = _encodable(params[source])


def _encodable(value: Any) -> Any:
    """*value*, parsed from JSON text, with each unpaired surrogate as U+FFFD."""
    text = json.dumps(value, ensure_ascii=False)
    return json.loads(text.encode("utf-16", "surrogatepass").decode("utf-16", "replace"))


def is_workflow_function(attrs: dict[str, Any]) -> bool:
    """True for the toolkit's span of the workflow entry function.

    It is the workflow itself, not a tool, and its name is a placeholder, so it
    does not name the agent.
    """
    return (
        attrs.get(AGENT_TOOLKIT_KIND_KEY) == "FUNCTION"
        and attrs.get("nat.function.name") == _WORKFLOW_FUNCTION
    )


def _translate_agent_toolkit(attrs: dict[str, Any], out: dict[str, Any]) -> None:
    """Express the toolkit's function and workflow ``CHAIN`` spans.

    A function is what a toolkit agent calls as a tool, and the toolkit's own
    trajectory export records each one, the workflow function aside, as a tool
    call (``nat/utils/atif_converter.py:_record_observed_invocation``). Task and
    custom spans keep the ``CHAIN`` mapping.
    """
    kind = attrs.get(AGENT_TOOLKIT_KIND_KEY)
    if kind == "FUNCTION" and not is_workflow_function(attrs):
        out["gen_ai.operation.name"] = "execute_tool"
        name = attrs.get("nat.function.name")
        # "unknown" is what the toolkit writes when it has no function: the
        # span name then names the call.
        if isinstance(name, str) and name and name != "unknown":
            out.setdefault("gen_ai.tool.name", name)
    elif kind == "WORKFLOW":
        name = attrs.get("nat.subspan.name")
        if isinstance(name, str) and name:
            out.setdefault("gen_ai.agent.name", name)


def translate_attributes(attrs: dict[str, Any]) -> dict[str, Any]:
    """Return *attrs* with OpenInference keys expressed as ``gen_ai.*``.

    The original keys are **kept**, so nothing is lost and the existing
    unmapped/dropped accounting in ``genai_ingest`` still sees them. A
    ``gen_ai.*`` key already present on the span is never overwritten — a
    dual-emitting instrumentation's native value is authoritative.
    """
    if not is_openinference_span(attrs):
        return attrs

    out = dict(attrs)

    kind = attrs.get(SPAN_KIND_KEY)
    if isinstance(kind, str):
        kind = kind.strip().upper()
        if kind == "CHAIN" and "gen_ai.operation.name" not in attrs:
            _translate_agent_toolkit(attrs, out)
        operation = SPAN_KIND_TO_OPERATION.get(kind)
        if operation and "gen_ai.operation.name" not in out:
            out["gen_ai.operation.name"] = operation

    for source, target in ATTRIBUTE_MAP.items():
        if source in attrs and target not in out:
            out[target] = attrs[source]

    for source, target in CONTENT_MAP.items():
        if source in attrs and target not in out:
            out[target] = attrs[source]

    _lift_invocation_parameters(attrs, out)

    # A TOOL span whose name only lives in the span name still needs a
    # gen_ai.tool.name for _classify to route it — but we do not invent one
    # here; genai_ingest already falls back to the span name for that.
    return out
