"""How a capsule event becomes a row, shared by both accumulators.

An event arrives in one of two shapes:

* **Flat**, from ``POST /capsule`` (``collector_app.CapsuleEvent``), with two spellings for
  the same facts: ``model`` / ``tokens_in`` / ``tokens_out`` (the DuckDB columns) and
  ``model_id`` / ``tokens_total`` (the ClickHouse ones).
* **Event Envelope v1**, which ``nova capture --emit-spool`` writes and the NATS consumer
  receives: ``tenant_id``, ``started_at``, and the call's own facts under ``payload``.

Each accumulator used to read only its own flat spelling, and neither read the envelope: its
events were stored for the tenant ``default``, at the ingest time, without model or tokens.
Both now read through :func:`analytic_fields`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from novafabric.cost.pricing_catalog import usage_incomplete

#: Fields both accumulators index directly (``event[key]``) and store in a NOT NULL
#: text column, per kind. An event without one of them as a string fails the whole
#: ``ingest_*`` call it is batched into, so the consumers check this first.
EDGE_REQUIRED_FIELDS: tuple[str, ...] = ("from_ref", "to_ref", "edge_type")
CAPSULE_EVENT_REQUIRED_FIELDS: tuple[str, ...] = ("run_id", "event_type")
#: Of the edge fields, those that name a graph node. "" is not one: every edge with it
#: would share that node, which joins unrelated refs in a traversal.
_EDGE_ENDPOINT_FIELDS: tuple[str, ...] = ("from_ref", "to_ref")

#: The tenant under which a row is stored when its event does not say whose it is. Kept
#: apart, so that no tenant's usage or cost contains it. The brackets keep it from being
#: mistaken for a tenant's name; a tenant must not be given this name.
UNKNOWN_TENANT = "(unknown)"

#: Every ``event_type`` that is one model call: the flat one, and the envelope's
#: (``capture.spool_sink``). A failed call counts, as it does in a report from the capsules.
MODEL_CALL_EVENT_TYPES: tuple[str, ...] = (
    "model_call",
    "ModelCallCompleted",
    "ModelCallFailed",
)
TOOL_CALL_EVENT_TYPES: tuple[str, ...] = ("tool_call", "ToolCallCompleted", "ToolCallFailed")


def missing_required_fields(event: Mapping[str, Any]) -> list[str]:
    """The required fields *event* lacks or holds as a non-string, for its kind.

    An edge's ``from_ref`` and ``to_ref`` must also not be empty.

    The kind is the consumers' routing rule: ``event_type == "lineage_edge"`` is an
    edge, anything else a capsule event. An empty list means the event can be ingested.
    """
    required = (
        EDGE_REQUIRED_FIELDS
        if event.get("event_type") == "lineage_edge"
        else CAPSULE_EVENT_REQUIRED_FIELDS
    )
    return [
        key
        for key in required
        if not isinstance(event.get(key), str)
        or (key in _EDGE_ENDPOINT_FIELDS and not event[key])
    ]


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


def _call_payload(event: Mapping[str, Any], event_types: tuple[str, ...]) -> Mapping[str, Any]:
    """The envelope ``payload`` of an event of one of *event_types*, else an empty mapping.

    Only of a call: another event may summarise its run (a model, token totals), and
    reading that as well would count the same tokens twice.
    """
    payload = event.get("payload")
    if event.get("event_type") in event_types and isinstance(payload, Mapping):
        return payload
    return {}


def _payload_tokens(event: Mapping[str, Any]) -> dict[str, Any]:
    """An envelope's token counts by their path in the event, input first.

    Beside ``input_tokens``, which capture writes, the envelope examples have them one
    level down, in ``usage``.
    """
    payload = _call_payload(event, MODEL_CALL_EVENT_TYPES)
    usage = payload.get("usage")
    found = {}
    for key in ("input_tokens", "output_tokens"):
        if payload.get(key) is None and isinstance(usage, Mapping):
            found[f"payload.usage.{key}"] = usage.get(key)
        else:
            found[f"payload.{key}"] = payload.get(key)
    return found


def invalid_fields(event: Mapping[str, Any]) -> list[str]:
    """Optional fields present with a value an accumulator cannot store, by name.

    Mirrors the coercions the accumulators apply: ``tenant`` and ``tenant_id`` go into a
    NOT NULL text column (a string when present; an envelope's ``tenant_id`` may be null);
    ``tool_name`` into a text column, written only when truthy;
    ``tokens_in``/``tokens_out`` and an envelope's token counts through
    ``int(value or 0)`` into an int32 column; ``tokens_total`` through ``int(value)``
    when not ``None``, into Int64.
    """
    bad = []
    if "tenant" in event and not isinstance(event["tenant"], str):
        bad.append("tenant")
    if not isinstance(event.get("tenant_id"), (str, type(None))):
        bad.append("tenant_id")
    if event.get("event_type") == "lineage_edge":
        return bad
    tool_name = event.get("tool_name")
    if tool_name and not isinstance(tool_name, str):
        bad.append("tool_name")
    tool_name = _call_payload(event, TOOL_CALL_EVENT_TYPES).get("tool_name")
    if tool_name and not isinstance(tool_name, str):
        bad.append("payload.tool_name")
    for key in ("tokens_in", "tokens_out"):
        if not _int_in(event.get(key) or 0, _INT32):
            bad.append(key)
    for path, value in _payload_tokens(event).items():
        if not _int_in(value or 0, _INT32):
            bad.append(path)
    total = event.get("tokens_total")
    if total is not None and not _int_in(total, _INT64):
        bad.append("tokens_total")
    return bad


def named_tenants(event: Mapping[str, Any]) -> set[Any]:
    """The tenants *event* names, in ``tenant`` and ``tenant_id``: none, one, or two."""
    return {event.get(key) for key in ("tenant", "tenant_id")} - {None, ""}


def event_tenant(event: Mapping[str, Any]) -> str:
    """Whose event it is: ``tenant``, else ``tenant_id``, else :data:`UNKNOWN_TENANT`.

    Unknown as well when the two name different tenants: either could be wrong, and the
    row must not count for a tenant it may not belong to.
    """
    named = named_tenants(event)
    return str(named.pop()) if len(named) == 1 else UNKNOWN_TENANT


@dataclass(frozen=True)
class AnalyticFields:
    """What both accumulators store of one event, whichever shape it came in."""

    tenant: str
    #: When it happened, aware UTC. ``None``: not said, or unreadable.
    time: datetime | None
    #: A time was given and could not be read.
    time_unreadable: bool
    model: str | None
    tool_name: str | None
    #: ``None``: not reported, which is not a measured 0.
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    #: The counts are the whole of what the call reported using.
    usage_reported: bool


def _first_text(*values: Any) -> str | None:
    return next((v for v in values if isinstance(v, str) and v), None)


def _count(value: Any) -> int | None:
    return None if value is None else int(value)


def analytic_fields(event: Mapping[str, Any]) -> AnalyticFields:
    """Read *event*, flat or an envelope, into the values both accumulators store.

    A flat field wins over the envelope's. The event must have passed
    :func:`invalid_fields`: a token count that is not a number raises.
    """
    call = _call_payload(event, MODEL_CALL_EVENT_TYPES)
    tool = _call_payload(event, TOOL_CALL_EVENT_TYPES)
    tokens_in, tokens_out = _count(event.get("tokens_in")), _count(event.get("tokens_out"))
    total = _count(event.get("tokens_total"))
    if tokens_in is None and tokens_out is None and total is None:
        tokens_in, tokens_out = map(_count, _payload_tokens(event).values())
        # An envelope says null for a count it does not have, so its 0 is a measured 0.
        # The counts of a cut stream stop where it did, and capture says so in a flag.
        usage_reported = (
            tokens_in is not None
            and tokens_out is not None
            and call.get("usage_incomplete") is not True
        )
        summed = usage_reported  # part of a call's tokens is not its total
    else:
        # The rule of a capsule record: a flat 0/0 is how "no usage" is written, and one
        # count without the other is only part of what the call used.
        usage_reported = not usage_incomplete(
            {
                "gen_ai.usage.input_tokens": tokens_in,
                "gen_ai.usage.output_tokens": tokens_out,
                "nova.usage": event.get("nova.usage"),
            }
        )
        summed = tokens_in is not None or tokens_out is not None
    if total is None and summed:
        total = (tokens_in or 0) + (tokens_out or 0)
    when = event.get("ts")
    if when is None:
        when = event.get("started_at")
    time = event_time(when)
    return AnalyticFields(
        tenant=event_tenant(event),
        time=time,
        time_unreadable=time is None and when is not None,
        model=_first_text(
            event.get("model_id"), event.get("model"), call.get("model_id"), call.get("model")
        ),
        tool_name=_first_text(event.get("tool_name"), tool.get("tool_name")),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        tokens_total=total,
        usage_reported=usage_reported,
    )


def unknown_tenant_warning(store: str, tenants: Sequence[object], what: str) -> str | None:
    """The warning for the rows of one batch kept apart as unknown, ``None`` when none is."""
    count = tenants.count(UNKNOWN_TENANT)
    if not count:
        return None
    return (
        f"{store}: {count} {what}(s) of an unknown tenant (none is named, or two that "
        f"differ); stored under {UNKNOWN_TENANT!r} and not counted for any tenant"
    )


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
