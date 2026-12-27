"""Assistant tool-call requests as ``Message.tool_calls`` (model-call.schema.json).

``ToolCallRef`` is ``{id, name, arguments: object}`` for both providers. OpenAI sends
arguments as a JSON string: it is parsed, and a string the model emitted as invalid
JSON is kept verbatim under ``_unparsed`` so replay can serve it back unchanged.
Only real lists / real ``"tool_use"`` blocks are read, never duck-typed guesses.

This is the one implementation of that shape: the direct SDK hooks and the API
proxy (streaming and Anthropic-synthesized responses) all call it, so every capture
path emits the same canonical form.

Missing-name policy (issue #12): a tool-call entry whose ``name`` is absent or not a
non-empty string cannot be served back by replay (the schema requires ``name``), so
it is **dropped from** ``tool_calls`` -- but never silently. The number dropped is
recorded on the model-call record under
``extensions["io.novafabric.tool_calls_dropped"]`` and a warning is logged. The same
count holds the Responses API action items that have no place in the record.

A custom tool call (``type: custom``, a free-text ``input``) and the legacy
``message.function_call`` do not fit ``ToolCallRef``, and replay must not serve them
as function calls. They are recorded beside the choices, as
``[[choice index, {type, name, input | arguments}]]`` under
:data:`OTHER_TOOL_CALLS_EXT`, without their call ids (new on every run).
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: Reverse-DNS extension key: tool-call entries dropped because they had no name.
TOOL_CALLS_DROPPED_EXT = "io.novafabric.tool_calls_dropped"
#: Reverse-DNS extension key: the calls of a reply that are not ``Message.tool_calls``.
OTHER_TOOL_CALLS_EXT = "io.novafabric.other_tool_calls"


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def tool_delta_position(
    calls: dict[int, dict[str, Any]], index: Any, call_id: Any, name: Any = None
) -> int:
    """The position in *calls* of the call that a Chat Completions tool-call delta belongs to.

    Each call has its ``id`` and its ``name`` (or ``function.name``, the pieces so far).
    Some gateways send no *index*: then an id not seen before starts a call, and anything
    else continues the last one. The id may also come late: it belongs to the last call
    when that has none yet, unless both state a name, which makes them two calls.
    """
    if isinstance(index, int):
        return index
    last = max(calls, default=0)
    if not isinstance(call_id, str) or not call_id or not calls:
        return last
    known = next((i for i, call in calls.items() if call["id"] == call_id), None)
    if known is not None:
        return known
    open_call = calls[last]
    has_name = open_call["name"] if "name" in open_call else any(open_call["function"]["name"])
    return last if not open_call["id"] and not (has_name and name) else last + 1


def parse_tool_arguments(raw: Any) -> dict[str, Any]:
    """Parse a provider's tool arguments into the canonical object form."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return {"_unparsed": raw}
        return parsed if isinstance(parsed, dict) else {"_unparsed": raw}
    return {}


def _named(name: Any) -> bool:
    return isinstance(name, str) and bool(name)


def _custom_call(name: Any, value: Any) -> dict[str, Any] | None:
    if not _named(name) or not isinstance(value, str):
        return None
    return {"type": "custom", "name": name, "input": value}


def _openai_custom_call(call: Any) -> dict[str, Any] | None:
    custom = _get(call, "custom")
    return _custom_call(_get(custom, "name"), _get(custom, "input"))


def openai_custom_calls(message: Any) -> list[dict[str, Any]]:
    """The custom tool calls of an OpenAI message."""
    calls = _get(message, "tool_calls")
    if not isinstance(calls, (list, tuple)):
        return []
    return [entry for call in calls if (entry := _openai_custom_call(call)) is not None]


def openai_legacy_function_call(message: Any) -> list[dict[str, Any]]:
    """The pre-tools ``message.function_call``, as a list of none or one."""
    call = _get(message, "function_call")
    name = _get(call, "name")
    if not _named(name):
        return []
    arguments = parse_tool_arguments(_get(call, "arguments"))
    return [{"type": "function_call", "name": name, "arguments": arguments}]


def responses_custom_calls(response: Any) -> list[dict[str, Any]]:
    """The ``custom_tool_call`` output items of a Responses API reply."""
    output = _get(response, "output")
    if not isinstance(output, (list, tuple)):
        return []
    return [
        entry
        for item in output
        if _get(item, "type") == "custom_tool_call"
        and (entry := _custom_call(_get(item, "name"), _get(item, "input"))) is not None
    ]


def note_other_tool_calls(record: dict[str, Any], calls: list[list[Any]]) -> None:
    """Record ``[choice index, call]`` pairs under :data:`OTHER_TOOL_CALLS_EXT`."""
    if calls:
        record.setdefault("extensions", {})[OTHER_TOOL_CALLS_EXT] = calls


def openai_tool_call_refs_with_dropped(message: Any) -> tuple[list[dict[str, Any]], int]:
    """Canonical refs from an OpenAI message, plus how many nameless entries were dropped.

    A custom tool call is neither: :func:`openai_custom_calls` returns it.
    """
    calls = _get(message, "tool_calls")
    if not isinstance(calls, (list, tuple)):
        return [], 0
    refs: list[dict[str, Any]] = []
    dropped = 0
    for call in calls:
        function = _get(call, "function")
        name = _get(function, "name")
        if not _named(name):
            if _openai_custom_call(call) is None:
                dropped += 1
            continue
        refs.append({
            "id": str(_get(call, "id") or ""),
            "name": name,
            "arguments": parse_tool_arguments(_get(function, "arguments")),
        })
    return refs, dropped


def anthropic_tool_call_refs_with_dropped(content: Any) -> tuple[list[dict[str, Any]], int]:
    """Canonical refs from Anthropic content blocks, plus nameless entries dropped."""
    if not isinstance(content, (list, tuple)):
        return [], 0
    refs: list[dict[str, Any]] = []
    dropped = 0
    for block in content:
        if _get(block, "type") != "tool_use":
            continue
        name = _get(block, "name")
        if not _named(name):
            dropped += 1
            continue
        refs.append({
            "id": str(_get(block, "id") or ""),
            "name": name,
            "arguments": parse_tool_arguments(_get(block, "input")),
        })
    return refs, dropped


def openai_tool_call_refs(message: Any) -> list[dict[str, Any]]:
    return openai_tool_call_refs_with_dropped(message)[0]


def anthropic_tool_call_refs(content: Any) -> list[dict[str, Any]]:
    return anthropic_tool_call_refs_with_dropped(content)[0]


def note_dropped_tool_calls(record: dict[str, Any], dropped: int) -> None:
    """Record (and log) the tool-call entries a capture path could not keep: nameless
    ones, and reply items of a kind the record does not hold."""
    if dropped <= 0:
        return
    ext = record.setdefault("extensions", {})
    ext[TOOL_CALLS_DROPPED_EXT] = int(ext.get(TOOL_CALLS_DROPPED_EXT, 0)) + dropped
    logger.warning(
        "novafabric capture: dropped %d tool-call entr%s without a name or of a kind "
        "that is not recorded, from a %s response; counted under extensions[%r]",
        dropped,
        "y" if dropped == 1 else "ies",
        record.get("gen_ai.system", "model"),
        TOOL_CALLS_DROPPED_EXT,
    )
