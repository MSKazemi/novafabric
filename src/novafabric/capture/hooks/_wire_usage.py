"""Model, token usage and finish reason of a recorded wire reply (ADR-0324 L3, experimental).

Four response shapes are read, by their own markers and never by host: Anthropic Messages
(``type: "message"`` / ``message_start``), OpenAI Chat Completions
(``object: "chat.completion"`` / ``"chat.completion.chunk"``), Cohere v2 chat (an assistant
``message`` beside ``finish_reason`` and ``usage`` / ``message-end``) and Gemini
``generateContent`` (``modelVersion`` / ``usageMetadata``; finish reasons are not mapped),
each buffered or as SSE; a Gemini stream may also be one JSON array.

Only the text capture already recorded is parsed: no stream is read here, and the
recorded bytes -- what mocked replay serves -- are not touched. Every value is the
provider's own; an unknown shape or a count it did not send leaves the record as it was.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from novafabric._lines import split_lines
from novafabric.capture.hooks._finish_reason import (
    CANONICAL_FINISH_REASONS,
    attach_provider_finish_reasons,
    canonical_finish_reason,
)
from novafabric.capture.hooks._hf_identity import note_reported_model
from novafabric.cost.usage_types import (
    usage_from_anthropic,
    usage_from_cohere,
    usage_from_gemini,
    usage_from_openai,
)

#: ``(provider, model, usage payload, raw finish reasons)``.
_Decoded = tuple[str, Any, dict[str, Any], list[str]]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _all_delivered(reasons: list[Any]) -> list[str]:
    """One finish reason per choice, or none: a partial list would shift choices."""
    out = [r for r in reasons if isinstance(r, str) and r]
    return out if len(out) == len(reasons) else []


def _sse_objects(text: str) -> Iterator[dict[str, Any]]:
    """The JSON objects of the ``data:`` fields of an SSE body, in order. An event that
    is not a JSON object (``[DONE]``, a line cut off by an abandoned read) is skipped."""
    data: list[str] = []
    for line in [*split_lines(text), ""]:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            try:
                event = json.loads("\n".join(data))
            except ValueError:
                event = None
            data = []
            if isinstance(event, dict):
                yield event


def _is_gemini(body: dict[str, Any]) -> bool:
    return "modelVersion" in body or "usageMetadata" in body


def _decode_gemini(replies: list[dict[str, Any]]) -> _Decoded | None:
    """A buffered reply (one object) or a stream's objects, in order."""
    model: Any = None
    usage: dict[str, Any] = {}
    finished: dict[int, bool] = {}  # candidate index -> its finish reason arrived
    for reply in replies:
        model = reply.get("modelVersion") or model
        usage.update(_dict(reply.get("usageMetadata")))  # counts are running totals
        for candidate in reply.get("candidates") or []:
            index = _dict(candidate).get("index", 0)
            finished[index] = finished.get(index, False) or bool(
                _dict(candidate).get("finishReason"))
    if not model and not usage:
        return None
    if not all(finished.values()):  # cut or abandoned: the output was still growing
        for key in ("candidatesTokenCount", "thoughtsTokenCount", "totalTokenCount"):
            usage.pop(key, None)
    return "gemini", model, usage, []


def _decode_message(body: dict[str, Any]) -> _Decoded | None:
    """A buffered reply."""
    if body.get("type") == "message":
        reason = body.get("stop_reason")
        return "anthropic", body.get("model"), _dict(body.get("usage")), [reason] if reason else []
    if body.get("object") == "chat.completion":
        choices = body.get("choices")
        reasons = [_dict(c).get("finish_reason") for c in choices or []]
        return "openai", body.get("model"), _dict(body.get("usage")), _all_delivered(reasons)
    message, reason = body.get("message"), body.get("finish_reason")
    if isinstance(reason, str) and _dict(message).get("role") == "assistant" and "usage" in body:
        return "cohere", None, _dict(body["usage"]), [reason]
    if _is_gemini(body):
        return _decode_gemini([body])
    return None


def _decode_stream(text: str) -> _Decoded | None:
    provider = ""
    model: Any = None
    usage: dict[str, Any] = {}
    stop_reason: str | None = None
    choices: dict[int, str | None] = {}  # OpenAI: choice index -> finish reason
    gemini: list[dict[str, Any]] = []
    for event in _sse_objects(text):
        kind = event.get("type")
        if kind == "message_start":
            provider = "anthropic"
            model = _dict(event.get("message")).get("model")
            usage = dict(_dict(_dict(event.get("message")).get("usage")))
            # A placeholder until ``message_delta``: not the call's output count.
            usage.pop("output_tokens", None)
        elif kind == "message_delta" and provider == "anthropic":
            usage.update(
                {k: v for k, v in _dict(event.get("usage")).items() if v is not None})
            stop_reason = _dict(event.get("delta")).get("stop_reason") or stop_reason
        elif event.get("object") == "chat.completion.chunk":
            provider = "openai"
            model = model or event.get("model")  # Azure's first chunk says ""
            usage = _dict(event.get("usage")) or usage
            for choice in event.get("choices") or []:
                index = _dict(choice).get("index", 0)
                choices[index] = _dict(choice).get("finish_reason") or choices.get(index)
        elif kind == "message-start":  # Cohere v2 spells its events with a hyphen
            provider = "cohere"
        elif kind == "message-end":
            provider = "cohere"
            delta = _dict(event.get("delta"))
            usage = _dict(delta.get("usage"))
            stop_reason = delta.get("finish_reason")
        elif _is_gemini(event):
            gemini.append(event)
    if provider in ("anthropic", "cohere"):
        return provider, model, usage, [stop_reason] if stop_reason else []
    if provider == "openai":
        reasons = _all_delivered([choices[i] for i in sorted(choices)])
        return provider, model, usage, reasons
    return _decode_gemini(gemini) if gemini else None


def _decode(text: str) -> _Decoded | None:
    try:
        body = json.loads(text)
    except ValueError:
        return _decode_stream(text)
    if isinstance(body, list):  # Gemini streamGenerateContent without ``alt=sse``
        replies = [r for r in body if isinstance(r, dict) and _is_gemini(r)]
        return _decode_gemini(replies) if replies else None
    return _decode_message(body) if isinstance(body, dict) else None


def apply_usage(record: dict[str, Any], chunks: list[str]) -> None:
    """Fill ``gen_ai.response.model``, ``gen_ai.usage.*``, ``nova.usage`` and the finish
    reasons of *record* from the recorded response text. Never raises."""
    try:
        decoded = _decode("".join(chunks))
        if decoded is None:
            return
        provider, model, usage, raw = decoded
        if isinstance(model, str) and model:
            record["gen_ai.response.model"] = model
            note_reported_model(record, model)  # a Hugging Face record's identity block only
        read = {
            "anthropic": usage_from_anthropic, "cohere": usage_from_cohere,
            "gemini": usage_from_gemini,
        }.get(provider, usage_from_openai)
        block = read(usage)
        reasons = [canonical_finish_reason(provider, r) for r in raw if isinstance(r, str)]
        finish = [r for r in reasons if r in CANONICAL_FINISH_REASONS]
        if block is not None:
            record["nova.usage"] = block
            for field in ("input_tokens", "output_tokens"):
                if field in block:
                    record[f"gen_ai.usage.{field}"] = block[field]
            # ``candidatesTokenCount`` leaves thinking tokens out, and they are output
            # tokens. ``nova.usage`` keeps both as sent.
            if provider == "gemini" and {"output_tokens", "reasoning_tokens"} <= set(block):
                record["gen_ai.usage.output_tokens"] = (
                    block["output_tokens"] + block["reasoning_tokens"])
        if finish and len(finish) == len(raw):
            record["gen_ai.response.finish_reasons"] = finish
            attach_provider_finish_reasons(record, raw, finish)
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass
