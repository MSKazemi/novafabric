"""Compare a replayed model request with the recorded one (issue #59).

A served surface answers by position (ADR-0300), so a replay that sends another
prompt still gets every recorded response. This compares what the capsule keeps
of a request -- ``gen_ai.request.model`` and ``gen_ai.request.messages`` --
with what the replayed process sent, both through the capture serialisation and
the capsule's redaction. Nothing it returns holds a value.

A ``system`` argument is compared only when the record holds it as a leading
``system`` message. Not compared: any other system prompt passed outside
``messages``, Responses API ``input`` / ``instructions``, tool definitions and
sampling parameters.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture._jsonable import to_jsonable
from novafabric.capture._tool_codec import echo_digest


def _set_fields(value: Any) -> Any:
    """*value* without ``None`` and empty-list dict fields: an SDK object built
    from a served response sets fewer of them than the one the provider sent."""
    if isinstance(value, dict):
        return {k: _set_fields(v) for k, v in value.items() if v is not None and v != []}
    if isinstance(value, list):
        return [_set_fields(v) for v in value]
    return value


def _has_media(messages: list[Any]) -> bool:
    """Capture rewrote inline media to references (``capture/media.py``)."""
    return any(
        isinstance(part, dict) and isinstance(part.get("media"), dict)
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for part in message["content"]
    )


def compare_request(record: dict[str, Any], request: dict[str, Any]) -> list[str] | None:
    """The fields of *request* that differ from *record* (``[]``: none), or
    ``None`` when the messages cannot be compared."""
    recorded = record.get("gen_ai.request.messages")
    live = request.get("messages")
    # A one-shot iterable is never consumed here.
    if not isinstance(recorded, list) or not recorded or not isinstance(live, (list, tuple)):
        return None
    if _has_media(recorded):
        return None
    system = request.get("system")
    first = recorded[0]
    if (isinstance(system, (str, list)) and system
            and isinstance(first, dict) and first.get("role") == "system"):
        live = [{"role": "system", "content": system}, *live]
    differs = []
    model = request.get("model")
    if model is not None and str(model) != record.get("gen_ai.request.model"):
        differs.append("model")
    if echo_digest(_set_fields(to_jsonable(live))) != echo_digest(_set_fields(recorded)):
        differs.append("messages")
    return differs
