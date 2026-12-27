"""Provider finish/stop reasons mapped onto the model-call schema enum.

``Choice.finish_reason`` and ``gen_ai.response.finish_reasons`` in
model-call.schema.json accept only ``stop | length | content_filter | tool_calls |
error``. Anthropic reports its own ``stop_reason`` vocabulary (``end_turn``,
``tool_use``, ...), which the Anthropic hook and the API proxy used to store
verbatim -- outside the enum. Capture now stores the canonical value and keeps
the provider's own value, additively, under
``extensions["io.novafabric.provider_finish_reasons"]`` so mocked replay can
serve back exactly what the provider said.
"""

from __future__ import annotations

from typing import Any

#: Reverse-DNS extension key carrying the provider's raw finish reasons, one per
#: choice, when they differ from the canonical enum values.
PROVIDER_FINISH_REASONS_EXT = "io.novafabric.provider_finish_reasons"

#: Anthropic ``stop_reason`` -> schema enum. ``pause_turn`` and ``stop_sequence``
#: are normal ends of a turn, so they map to ``stop``; the raw value survives in
#: the extension. An unrecognised value also maps to ``stop`` (never dropped:
#: the raw value is kept beside it).
_ANTHROPIC_TO_CANONICAL = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}

#: Cohere v2 chat ``finish_reason`` -> schema enum.
_COHERE_TO_CANONICAL = {
    "COMPLETE": "stop",
    "STOP_SEQUENCE": "stop",
    "MAX_TOKENS": "length",
    "TOOL_CALL": "tool_calls",
    "ERROR": "error",
    "TIMEOUT": "error",
}

#: Values OpenAI-compatible providers send that the enum does not list: Mistral
#: (``model_length``), Together (``eos``) and DeepSeek (the other two).
OPENAI_COMPATIBLE_FINISH_REASONS = {
    "model_length": "length",
    "eos": "stop",
    "insufficient_system_resource": "error",
    "aborted": "error",
}

CANONICAL_FINISH_REASONS = frozenset(
    {"stop", "length", "content_filter", "tool_calls", "error"}
)


def canonical_finish_reason(provider: str, raw: Any) -> str | None:
    """Return the schema-enum finish reason for a provider's raw value.

    ``None`` when the provider delivered none -- a stream abandoned, failed or
    ended before its finish reason. That is recorded as ``finish_reason: null``,
    never as ``"stop"``: a value the provider did not send is not invented.
    """
    if not raw:
        return None
    value = str(raw)
    if provider == "anthropic":
        if value in CANONICAL_FINISH_REASONS:
            return value
        return _ANTHROPIC_TO_CANONICAL.get(value, "stop")
    if provider == "cohere":
        return _COHERE_TO_CANONICAL.get(value)  # unknown: not invented
    # OpenAI's vocabulary is where the enum comes from; the legacy
    # ``function_call`` reason is the pre-tools spelling of ``tool_calls``.
    if value == "function_call":
        return "tool_calls"
    return OPENAI_COMPATIBLE_FINISH_REASONS.get(value, value)


#: Spellings with one meaning in the enum whoever the provider is: the OTel GenAI
#: conventions write ``tool_call``, the Vercel AI SDK ``tool-calls`` and
#: ``content-filter``, OpenAI's pre-tools API ``function_call``.
_SYNONYMS = {
    **_ANTHROPIC_TO_CANONICAL,
    "tool_call": "tool_calls",
    "tool-calls": "tool_calls",
    "function_call": "tool_calls",
    "content-filter": "content_filter",
}


def known_finish_reason(raw: str) -> str | None:
    """The enum value *raw* means, or ``None`` when it is not a known spelling.

    For a reader that cannot tell which provider spoke (OTLP ingest), so unlike
    :func:`canonical_finish_reason` it never falls back to ``stop``.
    """
    return raw if raw in CANONICAL_FINISH_REASONS else _SYNONYMS.get(raw)


def attach_provider_finish_reasons(
    record: dict[str, Any], raw: list[str], canonical: list[str]
) -> None:
    """Keep the provider's own values when they differ from the canonical ones."""
    if raw and raw != canonical:
        record.setdefault("extensions", {})[PROVIDER_FINISH_REASONS_EXT] = list(raw)
