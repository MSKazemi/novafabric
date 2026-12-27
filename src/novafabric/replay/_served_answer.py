"""What a recorded model call hands the workload, to tell two records apart.

Compared by default: every field and extension of the record is part of the answer
unless it is listed here as not served, or as differing between any two calls (ids,
timestamps, timings, rate-limit headers). A field that is added later therefore makes
two records read as different, never as the same.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

#: Record fields replay does not hand the workload, or that every call has its own of.
_UNSERVED_FIELDS = frozenset({
    "schema_version", "semconv_version", "model_call_id", "parent_span_id", "started_at",
    "finished_at", "duration_ms", "endpoint", "provider_request_id", "gen_ai.response.id",
    "log_level", "log_level_source", "status_message", "tool_choice_call_ids",
    "request_artifact_ref", "response_artifact_ref", "gen_ai.system",
    "gen_ai.system_instructions", "gen_ai.operation.name", "nova.cache", "nova.carbon",
    "nova.cost", "nova.hardware", "nova.judge", "nova.routing", "nova.usage",
    "novafabric.mapping_version",
})
_UNSERVED_PREFIXES = ("gen_ai.request.", "gen_ai.input.", "otlp.")

_PREFIX = "io.novafabric."
#: Extensions that say how the call was made or captured, not what it answered.
_UNSERVED_EXTENSIONS = frozenset({
    "api_surface", "bedrock.request", "bedrock.response_headers", "capture_method",
    "logical_call_id", "model_identity", "record_role", "replay.recorded_pack",
    "replay.rewritten_at_capture", "sdk_helper", "wire.request",
})
#: Keys of an extension that differ between two calls given the same answer.
_PER_CALL_KEYS = {
    "bedrock.final": ("metrics",),
    "ollama.final": (
        "created_at", "total_duration", "load_duration", "prompt_eval_duration",
        "eval_duration",
    ),
    "sdk_error": ("request_id", "response_headers"),
    # The digest covers the timestamps; the content it covers is compared by value.
    "stream_body": ("created_at", "sha256"),
}
#: A shorter "id" could be part of the answer's own text.
_MIN_ID = 6


def _without(value: Any, *keys: str) -> Any:
    if not isinstance(value, dict):
        return value
    return {k: v for k, v in value.items() if k not in keys}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _bedrock_event(event: Any) -> Any:
    """``[type, payload]`` without the latency the metadata event carries."""
    if isinstance(event, list) and len(event) == 2:
        return [event[0], _without(event[1], "metrics")]
    return event


def _extension(name: str, value: Any) -> Any:
    if name == "bedrock.events" and isinstance(value, list):
        return [_bedrock_event(event) for event in value]
    if name == "content_blocks" and isinstance(value, list):
        # A block's digest covers its ids; the block itself is compared.
        return [_without(entry, "sha256") for entry in value]
    return _without(value, *_PER_CALL_KEYS.get(name, ()))


def _call_ids(record: Mapping[str, Any], extensions: Mapping[str, Any]) -> list[str]:
    """The ids the provider made up for this call, from the places that hold them.
    An ``id`` elsewhere (a tool argument, say) is part of the answer."""
    found = [record.get("gen_ai.response.id"), record.get("provider_request_id")]
    for choice in _dicts(record.get("gen_ai.response.choices")):
        message = choice.get("message")
        if isinstance(message, dict):
            found += [call.get("id") for call in _dicts(message.get("tool_calls"))]
    for entry in _dicts(extensions.get(f"{_PREFIX}content_blocks")):
        block = entry.get("block")
        if isinstance(block, dict):
            found += [block.get("id"), block.get("tool_use_id")]
    events = extensions.get(f"{_PREFIX}bedrock.events")
    for event in events if isinstance(events, list) else []:
        if isinstance(event, list) and len(event) == 2 and isinstance(event[1], dict):
            start = event[1].get("start")
            tool = start.get("toolUse") if isinstance(start, dict) else None
            if isinstance(tool, dict):
                found.append(tool.get("toolUseId"))
    error = extensions.get(f"{_PREFIX}sdk_error")
    if isinstance(error, dict):
        body = error.get("body")
        found.append(error.get("request_id"))
        found.append(body.get("request_id") if isinstance(body, dict) else None)
    return list(dict.fromkeys(i for i in found if isinstance(i, str) and len(i) >= _MIN_ID))


def _marked(value: Any, marks: Mapping[str, str], *, in_text: bool) -> Any:
    """*value* with each id replaced by its place in the record; *in_text* also
    inside a longer string, as an error message quotes its request id."""
    if isinstance(value, str):
        if value in marks:
            return marks[value]
        if in_text:
            for found, mark in marks.items():
                value = value.replace(found, mark)
        return value
    if isinstance(value, dict):
        return {k: _marked(v, marks, in_text=in_text) for k, v in value.items()}
    if isinstance(value, list):
        return [_marked(v, marks, in_text=in_text) for v in value]
    return value


def served_answer(record: Mapping[str, Any]) -> str:
    """What serving *record* hands the workload, as text to compare."""
    raw = record.get("extensions")
    extensions: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
    marks = {found: f"<id:{n}>" for n, found in enumerate(_call_ids(record, extensions))}
    answer: dict[str, Any] = {}
    for key, value in record.items():
        if key in _UNSERVED_FIELDS or key == "extensions" or key.startswith(_UNSERVED_PREFIXES):
            continue
        if key == "nova.streaming" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if not k.endswith("_ms")}
        elif key == "error":
            value = _without(value, "traceback_ref")
        answer[key] = _marked(value, marks, in_text=key == "error")
    for key, value in extensions.items():
        name = key.removeprefix(_PREFIX)
        if name in _UNSERVED_EXTENSIONS:
            continue
        value = _extension(name, value)
        if name == "sdk_error" and isinstance(value, dict):
            value = {**value, "body": _without(value.get("body"), "request_id")}
        answer[f"extensions.{key}"] = _marked(value, marks, in_text=name == "sdk_error")
    return json.dumps(answer, sort_keys=True, default=str)
