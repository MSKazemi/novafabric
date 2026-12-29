"""Project a capsule event through a run's content policy (internal, experimental).

The counterpart of :mod:`novafabric.capture._content_projection` for the streams an
:class:`~novafabric.capture.event_recorder.EventRecorder` writes, called just before an
event is appended and only for a run whose policy is not the legacy one.

*Minimized*, or *full* without a usable key: ids, names, operations, outcomes, scores,
counts, timings, a file's path and a request's method, host and port are kept when each is
a number, a boolean, null or a short string. Withheld:

* the fields in :data:`CONTENT_FIELDS`, which are then absent;
* of a request's ``url``, all but scheme, host, port and the words of a known API route
  (:func:`~novafabric.capture._content_projection._endpoint`);
* of a retrieved or reranked document, its ``content`` and ``content_hash``;
* a ``host`` that is not shaped like one, and any user info in it;
* ``error``, unless it is an exception type alone; the message can quote the query;
* the digests of a state transition, which are not keyed.

The withheld values are named, and committed to when the run has a key, in the same block
as an adapter's own stream. *Full* with a usable key: the event is stored as recorded,
with that block beside it.

``assets.jsonl`` holds names, versions and file hashes, and ``gateway_receipts.jsonl``
identifiers and numbers in a closed shape. Neither has content, so both are stored as
recorded under every policy.
"""

from __future__ import annotations

from typing import Any, Final

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import (
    WITHHELD_TEXT,
    _endpoint,
    _error_type,
    _host,
    _structural,
    apply_stream_content_policy,
    project_entry,
)

__all__ = ["CONTENT_FIELDS", "apply_event_content_policy"]

#: Per stream, the fields that hold content, whatever their value.
CONTENT_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "human_approvals.jsonl": ("rationale",),
    "state_transitions.jsonl": ("state_before", "state_after"),
    "memory_operations.jsonl": ("value",),
    "guardrail_events.jsonl": ("details",),
    "evaluator_events.jsonl": ("rationale",),
}
#: Streams with no content to withhold.
_CONTENT_FREE_STREAMS: Final[frozenset[str]] = frozenset(
    {"assets.jsonl", "gateway_receipts.jsonl"}
)
_STATE_DIGESTS: Final[frozenset[str]] = frozenset({"state_digest_before", "state_digest_after"})
_EXCEPTION_ENDINGS: Final[tuple[str, ...]] = ("Error", "Exception", "Timeout", "Interrupt")
_DOCUMENT_CONTENT: Final[frozenset[str]] = frozenset({"content", "content_hash"})


def _documents(value: Any) -> list[dict[str, Any]]:
    """The documents without their content; an odd one keeps nothing."""
    return [
        {k: v for k, v in d.items()
         if v is None or (k not in _DOCUMENT_CONTENT and _structural(v))}
        for d in value if isinstance(d, dict)
    ] if isinstance(value, list) else []


def _kept(stream: str, name: str, value: Any) -> Any:
    """What is stored for a field; ``None`` when it is withheld whole."""
    if name in CONTENT_FIELDS.get(stream, ()):
        return None
    if name == "url":
        return _endpoint(value) or WITHHELD_TEXT
    if name == "host" and value:
        return _host(value) or WITHHELD_TEXT
    if name == "error":
        # The caller's own text: one word is not enough to call it an exception type.
        named = _error_type(value)
        return named if named and named.endswith(_EXCEPTION_ENDINGS) else WITHHELD_TEXT
    if name in _STATE_DIGESTS:
        return WITHHELD_TEXT
    if name == "documents":
        return _documents(value)
    return value if _structural(value) else None


def apply_event_content_policy(
    stream: str, event: dict[str, Any], policy: RunContentPolicy
) -> dict[str, Any]:
    """The event of *stream* to store under *policy*; a legacy policy returns *event*."""
    if policy.is_legacy or stream in _CONTENT_FREE_STREAMS:
        return event
    if policy.retention is ContentRetention.FULL and policy.has_key:
        named = (*CONTENT_FIELDS.get(stream, ()), "url", "error", "documents", *_STATE_DIGESTS)
        present = [name for name in named if event.get(name)]
        return apply_stream_content_policy(event, present, policy)[0]
    kept: dict[str, Any] = {}
    values: dict[str, Any] = {}
    for name, value in event.items():
        stored = None if value is None else _kept(stream, name, value)
        if stored is not None or value is None:
            kept[name] = stored
        if stored != value:
            values[name] = value
    return project_entry(event, kept, values, policy)[0]
