"""How a capsule event's model, token and time fields are read, shared by both accumulators.

``POST /capsule`` accepts two spellings for the same facts (``collector_app.CapsuleEvent``):
``model`` / ``tokens_in`` / ``tokens_out`` (the DuckDB columns) and ``model_id`` /
``tokens_total`` (the ClickHouse ones). Each accumulator used to read only its own, so the
same event was counted by one backend and lost by the other. Both now read through here.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

#: Fields both accumulators index directly (``event[key]``) and store in a NOT NULL
#: text column, per kind. An event without one of them as a string fails the whole
#: ``ingest_*`` call it is batched into, so the consumers check this first.
EDGE_REQUIRED_FIELDS: tuple[str, ...] = ("from_ref", "to_ref", "edge_type")
CAPSULE_EVENT_REQUIRED_FIELDS: tuple[str, ...] = ("run_id", "event_type")


def missing_required_fields(event: Mapping[str, Any]) -> list[str]:
    """The required fields *event* lacks or holds as a non-string, for its kind.

    The kind is the consumers' routing rule: ``event_type == "lineage_edge"`` is an
    edge, anything else a capsule event. An empty list means the event can be ingested.
    """
    required = (
        EDGE_REQUIRED_FIELDS
        if event.get("event_type") == "lineage_edge"
        else CAPSULE_EVENT_REQUIRED_FIELDS
    )
    return [key for key in required if not isinstance(event.get(key), str)]


def event_label(event: Any) -> str:
    """Which event a log line is about: its ``event_id`` and ``run_id``, nothing else.

    Both come from the publisher, so each is shown escaped and cut short.
    """
    if not isinstance(event, Mapping):
        return "event_id=None run_id=None"
    return " ".join(f"{key}={ascii(event.get(key))[:80]}" for key in ("event_id", "run_id"))


_INT32 = (-(2**31), 2**31 - 1)  # DuckDB tokens_in / tokens_out are INTEGER (pa.int32)
_INT64 = (-(2**63), 2**63 - 1)  # ClickHouse tokens_total is Int64


def _int_in(value: Any, bounds: tuple[int, int]) -> bool:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return bounds[0] <= number <= bounds[1]


def invalid_fields(event: Mapping[str, Any]) -> list[str]:
    """Optional fields present with a value an accumulator cannot store, by name.

    Mirrors the coercions the accumulators apply: ``tenant`` goes into a NOT NULL text
    column (a string when present); ``tool_name`` into a text column, written only when
    truthy; ``tokens_in``/``tokens_out`` through ``int(value or 0)`` into an int32
    column; ``tokens_total`` through ``int(value)`` when not ``None``, into Int64.
    """
    bad = []
    if "tenant" in event and not isinstance(event["tenant"], str):
        bad.append("tenant")
    if event.get("event_type") == "lineage_edge":
        return bad
    tool_name = event.get("tool_name")
    if tool_name and not isinstance(tool_name, str):
        bad.append("tool_name")
    for key in ("tokens_in", "tokens_out"):
        if not _int_in(event.get(key) or 0, _INT32):
            bad.append(key)
    total = event.get("tokens_total")
    if total is not None and not _int_in(total, _INT64):
        bad.append("tokens_total")
    return bad


def event_model(event: Mapping[str, Any]) -> str | None:
    """The model name: ``model_id``, else ``model``; ``None`` when neither is a non-empty string."""
    for key in ("model_id", "model"):
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def event_tokens_in_out(event: Mapping[str, Any]) -> tuple[int, int]:
    """``(tokens_in, tokens_out)``, 0 for an absent count (the DuckDB columns' default)."""
    return int(event.get("tokens_in") or 0), int(event.get("tokens_out") or 0)


def event_tokens_total(event: Mapping[str, Any]) -> int | None:
    """``tokens_total`` when given, else ``tokens_in + tokens_out`` when either is given.

    ``None`` when the event reports no token count at all: "not reported" must stay
    distinguishable from a measured zero (``SUM`` skips ``NULL``).
    """
    total = event.get("tokens_total")
    if total is not None:
        return int(total)
    if event.get("tokens_in") is None and event.get("tokens_out") is None:
        return None
    tokens_in, tokens_out = event_tokens_in_out(event)
    return tokens_in + tokens_out


def event_time(value: object) -> datetime | None:
    """A ``datetime`` or ISO-8601 string as aware UTC; ``None`` when unreadable.

    A time without an offset is taken to be UTC.
    """
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
