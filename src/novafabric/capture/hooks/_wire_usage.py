"""Model, token usage and finish reason of a recorded wire reply (ADR-0324 L3, experimental).

Response shapes are read by their own markers and never by host: Anthropic Messages
(``type: "message"`` / ``message_start``), OpenAI Chat Completions
(``object: "chat.completion"`` / ``"chat.completion.chunk"``), legacy completions
(``"text_completion"``), the Responses API (``"response"`` / ``response.*``), Cohere v2
chat (an assistant ``message`` beside ``finish_reason`` and ``usage`` / ``message-end``)
and Gemini (``generateContent``: ``modelVersion`` / ``usageMetadata``; the Interactions
API: ``status`` beside ``usage.total_input_tokens`` / ``interaction.completed`` and
``interaction.status_update``; finish reasons are not mapped), each buffered or as SSE; a
``generateContent`` stream may also be one JSON array.

Only the text capture already recorded is parsed: no stream is read here, and the
recorded bytes -- what mocked replay serves -- are not touched. Every value is the
provider's own; an unknown shape or a count it did not send leaves the record as it was.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote, urlsplit

from novafabric._lines import split_lines
from novafabric.capture.hooks._finish_reason import (
    CANONICAL_FINISH_REASONS,
    attach_provider_finish_reasons,
    canonical_finish_reason,
)
from novafabric.capture.hooks._hf_identity import note_reported_model
from novafabric.capture.hooks._openai import responses_choice
from novafabric.cost.usage_types import (
    usage_from_anthropic,
    usage_from_cohere,
    usage_from_gemini,
    usage_from_openai,
    usage_from_openai_responses,
)

#: Reverse-DNS extension key (additive, optional): why the usage in a reply was not counted.
USAGE_NOT_RECORDED_EXT = "io.novafabric.usage_not_recorded"
USAGE_OF_CANCEL = (
    "the reply to a cancel request: the API does not say whether its usage was already "
    "counted by the call that ran the interaction"
)
#: ``(provider, model, usage payload, raw finish reasons)``.
_Decoded = tuple[str, Any, dict[str, Any], list[str]]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _all_delivered(reasons: list[Any]) -> list[str]:
    """One finish reason per choice, or none: a partial list would shift choices."""
    out = [r for r in reasons if isinstance(r, str) and r]
    return out if len(out) == len(reasons) else []


def _responses_finish(response: dict[str, Any]) -> list[str]:
    """The finish reason of a Responses API reply, as the SDK hook derives it; none
    unless the reply says it completed, or why it did not."""
    status = response.get("status")
    why = _dict(response.get("incomplete_details")).get("reason")
    if status != "completed" and not (
            status == "incomplete" and why in ("max_output_tokens", "content_filter")):
        return []
    choice, _dropped = responses_choice(response)
    return [choice["finish_reason"]] if choice else []


def _decode_responses(response: dict[str, Any]) -> _Decoded:
    return ("openai_responses", response.get("model"), _dict(response.get("usage")),
            _responses_finish(response))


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


#: Usage names of the Gemini Interactions API -> the ``generateContent`` ones.
_INTERACTION_USAGE = {
    "total_input_tokens": "promptTokenCount",
    "total_output_tokens": "candidatesTokenCount",
    "total_cached_tokens": "cachedContentTokenCount",
    "total_thought_tokens": "thoughtsTokenCount",
    "total_tool_use_tokens": "toolUsePromptTokenCount",
    "total_tokens": "totalTokenCount",
}


def _is_interaction(body: dict[str, Any]) -> bool:
    """``total_tokens`` alone is not a marker: an OpenAI Responses reply has it too."""
    usage = _dict(body.get("usage"))
    return "status" in body and ("total_input_tokens" in usage or "total_output_tokens" in usage)


def _interaction_reply(interaction: dict[str, Any]) -> dict[str, Any]:
    """An Interactions API resource under the ``generateContent`` names. One that is
    still running has no final counts, so none are taken."""
    running = interaction.get("status") in ("queued", "in_progress")
    usage = {} if running else _dict(interaction.get("usage"))
    return {
        "modelVersion": interaction.get("model"),
        "usageMetadata": {
            name: usage[sent] for sent, name in _INTERACTION_USAGE.items() if sent in usage
        },
    }


def _decode_message(body: dict[str, Any]) -> _Decoded | None:
    """A buffered reply."""
    if body.get("type") == "message":
        reason = body.get("stop_reason")
        return "anthropic", body.get("model"), _dict(body.get("usage")), [reason] if reason else []
    if body.get("object") == "response":
        return _decode_responses(body)
    if body.get("object") in ("chat.completion", "text_completion"):
        choices = body.get("choices")
        reasons = [_dict(c).get("finish_reason") for c in choices or []]
        return "openai", body.get("model"), _dict(body.get("usage")), _all_delivered(reasons)
    message, reason = body.get("message"), body.get("finish_reason")
    if isinstance(reason, str) and _dict(message).get("role") == "assistant" and "usage" in body:
        return "cohere", None, _dict(body["usage"]), [reason]
    if _is_gemini(body):
        return _decode_gemini([body])
    if _is_interaction(body):
        return _decode_gemini([_interaction_reply(body)])
    return None


def _decode_stream(text: str) -> _Decoded | None:
    provider = ""
    model: Any = None
    usage: dict[str, Any] = {}
    stop_reason: str | None = None
    choices: dict[int, str | None] = {}  # OpenAI: choice index -> finish reason
    gemini: list[dict[str, Any]] = []
    response: dict[str, Any] = {}  # Responses API: the resource of the latest event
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
        elif event.get("object") in ("chat.completion.chunk", "text_completion"):
            provider = "openai"
            model = model or event.get("model")  # Azure's first chunk says ""
            usage = (_dict(event.get("usage"))
                     or _dict(_dict(event.get("x_groq")).get("usage"))  # Groq
                     or usage)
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
        elif _dict(event.get("response")).get("object") == "response":
            response = event["response"]
        elif _is_gemini(event):
            gemini.append(event)
        elif event.get("event_type") in ("interaction.created", "interaction.completed"):
            gemini.append(_interaction_reply(_dict(event.get("interaction"))))
        elif event.get("event_type") == "interaction.status_update":
            gemini.append(_interaction_reply(event))  # status and usage, no model
    if response:
        return _decode_responses(response)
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


#: ``object`` values of a reply that is the model call itself. Any other resource (a job,
#: a batch) may report the failure of earlier work in ``error``.
_REPLY_OBJECTS = (None, "chat.completion", "chat.completion.chunk", "text_completion")
_ERROR_LABEL = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _stated_error(reply: dict[str, Any]) -> Any:
    """What *reply* (a body, or one event of a stream) says failed, or ``None``."""
    kind = reply.get("type")
    if kind == "error":
        return _dict(reply.get("error")) or reply  # Responses puts the fields on the event
    resource = _dict(reply.get("response")) or reply
    if resource.get("object") == "response":
        return _dict(resource.get("error")) if resource.get("status") == "failed" else None
    # ``done`` marks a long-running operation: it reports on the work, not on the call.
    if reply.get("object") not in _REPLY_OBJECTS or "done" in reply:
        return None
    if reply.get("error"):
        return reply["error"]
    choices = reply.get("choices")
    for choice in choices if isinstance(choices, list) else []:
        if _dict(choice).get("error"):
            return choice["error"]
    return _dict(reply.get("x_groq")).get("error") or None


def _error_label(error: Any) -> str:
    """The provider's short name for *error*; never its message, which can quote content."""
    for key in ("type", "code"):
        value = _dict(error).get(key)
        if isinstance(value, int) or (isinstance(value, str) and value != "error"):
            if _ERROR_LABEL.fullmatch(str(value)):
                return str(value)
    return "ResponseError"


def note_reply_error(record: dict[str, Any], chunks: list[str], *, status: int) -> None:
    """Mark *record* failed when its successful HTTP reply says the call failed. Never
    raises. A ``GET`` reads an earlier result back, so its content fails nothing."""
    try:
        if _reads_back(record):
            return
        text = "".join(chunks)
        try:
            body = json.loads(text)
        except ValueError:
            replies: Any = _sse_objects(text)
        else:
            replies = body if isinstance(body, list) else [body]
        for reply in replies:
            error = _stated_error(_dict(reply))
            if error is None:
                continue
            record["status"] = "error"
            record["error"] = {
                "type": _error_label(error),
                "message": f"the HTTP {status} reply reports an error",
                "traceback_ref": None,
            }
            return
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass


def _gemini_output(block: dict[str, Any]) -> int | None:
    """All output tokens of a Gemini reply: thinking tokens are output, and
    ``candidatesTokenCount`` leaves them out. A reply that only thought has no
    ``candidatesTokenCount``; its thoughts are the whole output when the total says so."""
    output: int | None = block.get("output_tokens")
    thoughts: int = block.get("reasoning_tokens", 0)
    if output is None and thoughts and "input_tokens" in block:
        tool = block.get("extra", {}).get("tool_use_prompt_tokens", 0)
        if block.get("total_tokens") == block["input_tokens"] + tool + thoughts:
            return thoughts
    return None if output is None else output + thoughts


def _sent_request(record: dict[str, Any]) -> dict[str, Any]:
    """The method and path a wire hook recorded; empty for a ``nova api-proxy`` record."""
    return _dict(_dict(record.get("extensions")).get("io.novafabric.wire.request"))


def _reads_back(record: dict[str, Any]) -> bool:
    """Whether the request was a ``GET``: it runs no model, so the usage in its reply is
    that of an earlier call (a polled interaction) or of a stored resource."""
    return _sent_request(record).get("method") == "GET"


def _cancels_response(record: dict[str, Any], url: str) -> bool:
    """Whether the request cancelled a stored Responses API response."""
    path = urlsplit(url).path if url else str(_sent_request(record).get("path") or "")
    return path.rstrip("/").endswith("/cancel")


def _cancels_interaction(record: dict[str, Any], url: str) -> bool:
    """Whether the request was the Interactions API cancel: ``.../interactions/{id}/cancel``
    (Gemini API) or ``.../interactions/{id}:cancel`` (Vertex AI).

    The captured program chooses the URL, so the work is linear in its length. The path is
    percent-decoded twice at most (``%2F``, ``%3A`` and ``%252F``) and empty segments are
    dropped (doubled and trailing slashes).
    """
    path = urlsplit(url).path if url else str(_sent_request(record).get("path") or "")
    segments = [segment for segment in unquote(unquote(path)).split("/") if segment]
    if not segments:
        return False
    *before, last = segments
    if last == "cancel":
        return "interactions" in before[:-1]  # an id must stand between the two
    return last != ":cancel" and last.endswith(":cancel") and "interactions" in before


def apply_usage(record: dict[str, Any], chunks: list[str], *, url: str = "") -> None:
    """Fill ``gen_ai.response.model``, ``gen_ai.usage.*``, ``nova.usage`` and the finish
    reasons of *record* from the recorded response text. Never raises.

    *url* is the request URL, for a record that holds no ``io.novafabric.wire.request``.
    """
    try:
        decoded = _decode("".join(chunks))
        if decoded is None:
            return
        provider, model, usage, raw = decoded
        if provider == "gemini" and _reads_back(record):
            usage = {}
        elif provider == "openai_responses" and (
                _reads_back(record) or _cancels_response(record, url)):
            usage = {}  # that of the call which ran the response, counted there
        elif provider == "gemini" and usage and _cancels_interaction(record, url):
            usage = {}
            record["nova.usage"] = {}  # the api-proxy's generic reading may have filled it
            record.setdefault("extensions", {})[USAGE_NOT_RECORDED_EXT] = USAGE_OF_CANCEL
        if isinstance(model, str) and model:
            record["gen_ai.response.model"] = model
            note_reported_model(record, model)  # a Hugging Face record's identity block only
        read = {
            "anthropic": usage_from_anthropic, "cohere": usage_from_cohere,
            "gemini": usage_from_gemini, "openai_responses": usage_from_openai_responses,
        }.get(provider, usage_from_openai)
        block = read(usage)
        reasons = [canonical_finish_reason(provider, r) for r in raw if isinstance(r, str)]
        finish = [r for r in reasons if r in CANONICAL_FINISH_REASONS]
        if block is not None:
            record["nova.usage"] = block
            for field in ("input_tokens", "output_tokens"):
                if field in block:
                    record[f"gen_ai.usage.{field}"] = block[field]
            # ``nova.usage`` keeps the thinking tokens and the rest as sent.
            if provider == "gemini" and (output := _gemini_output(block)) is not None:
                record["gen_ai.usage.output_tokens"] = output
        if finish and len(finish) == len(raw):
            record["gen_ai.response.finish_reasons"] = finish
            attach_provider_finish_reasons(record, raw, finish)
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass
