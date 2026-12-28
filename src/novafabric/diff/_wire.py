"""What ``nova diff`` compares for a generic-wire model call (issue #490).

A generic-wire record (ADR-0324) carries no parsed ``gen_ai.response.choices`` and no
token counts: the request is a match key (method, path and a digest of the canonical
query and body) and the response is the recorded HTTP body, as text chunks. Comparing
only ``gen_ai.response.choices`` saw ``[]`` on both sides, so two runs that got
different replies diffed as identical and ``--assert-no-regressions`` passed.

The comparable view keeps what the call returned and drops what changes on every
call to the same model: response ids, creation timestamps, token usage and backend
fingerprints. Without that, every rerun against a live API would be a "regression".
A JSON body is compared as JSON; a Server-Sent Events body event by event; anything
else as text. Pure functions, no IO.
"""

from __future__ import annotations

import json
from typing import Any

from novafabric._lines import split_lines
from novafabric.capture.hooks._sdk_streams import API_SURFACE_EXT
from novafabric.capture.hooks._wire_body import (
    GENERIC_WIRE_SURFACE,
    VOLATILE_BODY_KEYS,
    WIRE_REQUEST_EXT,
    WIRE_RESPONSE_EXT,
)

#: Keys of a recorded JSON response that differ between two calls with the same
#: result (any nesting level). Token usage is not compared for SDK records either.
VOLATILE_RESPONSE_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "created",
        "created_at",
        "system_fingerprint",
        "usage",
        "generation_id",
        "response_id",
        "meta",
        "eval_duration",
        "load_duration",
        "prompt_eval_duration",
        "total_duration",
    }
    | VOLATILE_BODY_KEYS
)


def _extensions(record: dict[str, Any]) -> dict[str, Any]:
    ext = record.get("extensions")
    return ext if isinstance(ext, dict) else {}


def is_generic_wire(record: dict[str, Any]) -> bool:
    return _extensions(record).get(API_SURFACE_EXT) == GENERIC_WIRE_SURFACE


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE_RESPONSE_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def _sse_events(text: str) -> list[Any] | None:
    """The ``data:`` payloads of a Server-Sent Events body, or None if it is not one.

    A payload nested too deeply to parse or strip (``RecursionError``) is kept as raw text,
    as a non-JSON payload is, exactly as :func:`_body_view` does for a whole body: the
    recorded reply is a server's bytes, and one deep event must not crash ``nova diff``.
    """
    events: list[Any] = []
    for line in split_lines(text):
        if not line.startswith("data:"):
            continue
        payload = line[len("data:") :].strip()
        try:
            events.append(_strip(json.loads(payload)))
        except (ValueError, RecursionError):
            events.append(payload)
    return events or None


def _body_view(text: str, content_type: str) -> Any:
    try:
        return {"json": _strip(json.loads(text))}
    except (ValueError, RecursionError):
        pass
    if "event-stream" in content_type or text.lstrip().startswith("data:"):
        events = _sse_events(text)
        if events is not None:
            return {"sse": events}
    return {"text": text}


def wire_request_view(record: dict[str, Any]) -> Any:
    """The recorded request match key of a generic-wire call (its body digest included).

    Its version ``v`` says how the digest was made, not what was asked, so it is left
    out: the same request recorded before and after a version change is not a change.
    """
    request = _extensions(record).get(WIRE_REQUEST_EXT)
    if not isinstance(request, dict):
        return request
    return {k: v for k, v in request.items() if k != "v"}


def wire_response_view(record: dict[str, Any]) -> Any:
    """The comparable form of a generic-wire call's recorded response.

    ``None`` when no response body was recorded (``io.novafabric.response_not_recorded``):
    two such calls are not a change, and the engine reports their reply as not comparable.
    """
    response = _extensions(record).get(WIRE_RESPONSE_EXT)
    if not isinstance(response, dict):
        return None
    chunks = response.get("chunks")
    text = "".join(c for c in chunks if isinstance(c, str)) if isinstance(chunks, list) else ""
    # Stored as ``[[name, value], ...]`` with lower-cased names (allowed_headers).
    headers = response.get("headers")
    content_type = next(
        (
            str(pair[1])
            for pair in (headers if isinstance(headers, list) else [])
            if isinstance(pair, list) and len(pair) == 2 and pair[0] == "content-type"
        ),
        "",
    )
    return {
        "status": response.get("status"),
        "complete": response.get("complete"),
        "body": _body_view(text, content_type),
    }
