"""Langfuse SDK observation → OTel GenAI attribute mapping (ADR-0098, experimental).

The Langfuse SDK writes its generations with ``langfuse.*`` attributes only (seen
in the Python SDK 5.3.0, ``langfuse/_client/attributes.py``), so without this they
carry no ``gen_ai.*`` key and ingest skips them, linked prompt included.

Like :mod:`novafabric.otel.openinference` this translates and does not classify:
a ``gen_ai.*`` key is written only for a value the span carries, and the original
keys stay. Input and output map onto content keys, so the content defaults apply.
Not translated: model parameters, because the SDK's OpenAI wrapper fills in
defaults that the caller did not send; cost, which is the sender's estimate.
"""

from __future__ import annotations

import json
from typing import Any, Final

from novafabric.otel.openinference import finite_or_text

#: The level at which an observation says that it failed.
LEVEL_KEY: Final[str] = "langfuse.observation.level"

_TYPE_KEY: Final[str] = "langfuse.observation.type"
_USAGE_KEY: Final[str] = "langfuse.observation.usage_details"

#: Observation types that are a call. The others only group calls, and are skipped.
_TYPE_TO_OPERATION: Final[dict[str, str]] = {
    "generation": "chat",
    "embedding": "embeddings",
    "tool": "execute_tool",
}
_ATTRIBUTE_MAP: Final[dict[str, str]] = {
    "langfuse.observation.model.name": "gen_ai.request.model",
    "langfuse.observation.input": "gen_ai.input.messages",
    "langfuse.observation.output": "gen_ai.output.messages",
}
#: A tool's input and output are its arguments and result, not messages: under the
#: message keys, which no tool record holds, both were lost without a digest.
_TOOL_ATTRIBUTE_MAP: Final[dict[str, str]] = {
    "langfuse.observation.input": "gen_ai.tool.call.arguments",
    "langfuse.observation.output": "gen_ai.tool.call.result",
}
#: Langfuse's own names, then those the OpenAI wrapper copies from the provider.
_USAGE_MAP: Final[dict[str, tuple[str, ...]]] = {
    "gen_ai.usage.input_tokens": ("input", "prompt_tokens", "input_tokens"),
    "gen_ai.usage.output_tokens": ("output", "completion_tokens", "output_tokens"),
}


def says_it_failed(attrs: dict[str, Any]) -> bool:
    """True when a Langfuse observation carries the level ``ERROR``."""
    return attrs.get(LEVEL_KEY) == "ERROR"


def translate_attributes(attrs: dict[str, Any]) -> dict[str, Any]:
    """Return *attrs* with a Langfuse call expressed as ``gen_ai.*``.

    A span that already has a ``gen_ai.*`` attribute is returned as it is.
    """
    kind = attrs.get(_TYPE_KEY)
    operation = _TYPE_TO_OPERATION.get(kind) if isinstance(kind, str) else None
    if operation is None or any(key.startswith("gen_ai.") for key in attrs):
        return attrs
    out = {**attrs, "gen_ai.operation.name": operation}
    names_of = _TOOL_ATTRIBUTE_MAP if kind == "tool" else _ATTRIBUTE_MAP
    for source, target in names_of.items():
        if source in attrs:
            out[target] = attrs[source]
    usage = _usage(attrs.get(_USAGE_KEY))
    for target, names in _USAGE_MAP.items():
        name = next((n for n in names if usage.get(n) is not None), None)
        if name is not None:
            out[target] = usage[name]
    return out


def _usage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str):
        return {}
    try:
        # NaN/Infinity stay text: the bare literals are not JSON in a capsule.
        parsed = json.loads(raw, parse_constant=str, parse_float=finite_or_text)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    # A count only: short text under a usage key is kept as structure, and this is
    # a free-form map in which the sender can put anything.
    return {name: value for name, value in parsed.items() if _is_count(value)}


def _is_count(value: Any) -> bool:
    """A number, or text that reads as one ("12", "NaN", "1e400")."""
    if not isinstance(value, str):
        return isinstance(value, (int, float))
    try:
        float(value)
    except ValueError:
        return False
    return True
