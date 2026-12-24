"""Whether an intervention's model-call substitution reaches the re-run (ADR-0086).

Decided by what replay hands the workload for the targeted call, built from the
record before and after the substitution by the code that serves it: a field
replay does not read changes nothing, whatever its name. When that cannot be
told, the substitution counts as delivered.
"""

from __future__ import annotations

import logging
from typing import Any

from novafabric.capture.hooks._bedrock import BEDROCK_HTTP_ERROR_EXT
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._sdk_errors import SDK_ERROR_EXT
from novafabric.capture.hooks._wire_body import WIRE_RESPONSE_EXT
from novafabric.replay._bedrock_serve import BEDROCK_QUEUES, BedrockServeError
from novafabric.replay._bedrock_serve import served_response as bedrock_response
from novafabric.replay._contract import model_queue_key, served_model_records
from novafabric.replay._dispatcher import build_served_response
from novafabric.replay._event_log_integrity import incomplete_divergence
from novafabric.replay._model_errors import (
    is_recorded_model_error,
    is_returned_failed_response,
    raised_mid_stream,
)
from novafabric.replay._ollama_serve import (
    OLLAMA_QUEUES,
    encode_objects,
    line_style,
    ollama_response_objects,
)
from novafabric.replay._stream_bytes import StreamPlan, stream_state
from novafabric.replay._wire_serve import GENERIC_WIRE_QUEUE
from novafabric.replay._wire_serve import served_response as wire_response
from novafabric.replay._wire_serve import unservable_reason as wire_unservable_reason

logger = logging.getLogger(__name__)

_CHECKS_ONLY = "it is applied to the output capsule's streams and the checks only"

NO_ANSWER_NOTE = (
    "capture recorded no response for the targeted model call, and no call of the "
    "re-executed workload was answered from the substituted record, so the workload never "
    f"saw the substitution; {_CHECKS_ONLY}"
)

NEVER_QUEUED_NOTE = (
    "no replay queue holds the targeted model call, before or after the substitution, so "
    f"the re-executed workload never saw the substitution; {_CHECKS_ONLY}"
)


class _Unservable(Exception):
    """The record cannot be served back: replay refuses the call or runs it live."""


class _AfterTheChunks(Exception):
    """Stands for the recorded error a broken stream raises after its chunks."""


def _ext(record: dict[str, Any]) -> dict[str, Any]:
    ext = record.get("extensions")
    return ext if isinstance(ext, dict) else {}


def _raises(record: dict[str, Any]) -> bool:
    """The call raises at this position instead of returning a response."""
    return is_recorded_model_error(record) and not is_returned_failed_response(record)


def _served(queue: str, record: dict[str, Any], *, stream: bool, broken: bool = False) -> Any:
    """What a served call returns; a stream as the list of its chunks."""
    if queue in OLLAMA_QUEUES:
        objects = ollama_response_objects(queue, record, stream=stream)
        return encode_objects(objects, stream=stream, style=line_style(record))
    answer = build_served_response(
        queue, record, stream=stream, asynchronous=False, kwargs={
            "stream_options": {"include_usage": True}},
        error=_AfterTheChunks() if broken else None,
        plan=StreamPlan(record) if stream else None,
    )
    if not stream:
        return answer
    chunks: list[Any] = []
    try:
        for chunk in answer:
            chunks.append(chunk)
    except _AfterTheChunks:
        pass
    return chunks


def _answer(
    queue: str, record: dict[str, Any], *, streams: tuple[bool, ...], stand_in: bool
) -> tuple[str, Any]:
    """What replay answers the call with, and what to call that in a note.

    *streams*: the ways the call asks for it (``stream=True`` or not). *stand_in*:
    the re-run could not rebuild the recorded exception, so it raised one made
    from the ``error`` block.
    """
    ext = _ext(record)
    if queue == GENERIC_WIRE_QUEUE:  # ADR-0324: the bytes, only
        why = wire_unservable_reason(record)
        if why is not None:
            raise _Unservable(why)
        response = ext.get(WIRE_RESPONSE_EXT)
        status = response.get("status") if isinstance(response, dict) else None
        return f"its recorded response (HTTP {status})", wire_response(record)
    if _raises(record):
        # What the SDK exception is rebuilt from (``_model_errors``).
        detail = ext.get(SDK_ERROR_EXT)
        url = detail.get("request_url") if isinstance(detail, dict) else None
        error = record.get("error")
        chunks = None
        # A stream that broke part-way hands over chunks built from the reply first.
        streaming = record.get("nova.streaming")
        if (raised_mid_stream(record) and isinstance(streaming, dict)
                and streaming.get("chunk_count")):
            chunks = _served(queue, record, stream=True, broken=True)
        raised = (
            (error.get("type"), str(error.get("message", "")))
            if stand_in and isinstance(error, dict) else None
        )
        return "its recorded failure", (
            record.get("gen_ai.system"), detail, url or record.get("endpoint"), chunks, raised)
    failed = record.get("status", "success") != "success"
    if queue in BEDROCK_QUEUES:
        try:
            served = bedrock_response(queue, record)
        except BedrockServeError as why:
            raise _Unservable(str(why)) from why
        http_error = failed and isinstance(ext.get(BEDROCK_HTTP_ERROR_EXT), dict)
        return ("its recorded HTTP error" if http_error
                else "the recorded fields it serves"), served
    return "the recorded fields it serves", [
        _served(queue, record, stream=stream) for stream in streams
    ]


def _queued_indexes(calls: list[dict[str, Any]]) -> set[int]:
    queued = {id(r) for r in served_model_records(calls)}
    return {i for i, r in enumerate(calls) if id(r) in queued}


def _served_events(
    events: list[dict[str, Any]], queue: str, record: dict[str, Any],
    calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The re-run's ``model_served`` events for *record*, by its queue position."""
    ahead = [r for r in served_model_records(calls) if model_queue_key(r) == queue]
    position = next(i for i, r in enumerate(ahead) if r is record)
    return [
        e for e in events
        if e.get("event") == "model_served" and e.get("queue") == queue
        and e.get("call_index") == position
    ]


def undelivered_note(
    before: list[dict[str, Any]], after: list[dict[str, Any]], index: int,
    events: list[dict[str, Any]],
) -> str | None:
    """The substitution note when the re-run cannot have seen the substitution at
    *index*, else ``None``. *events* are the re-run's replay events.

    A record that lost its queue position is the engine's case, not this one.
    """
    queued_before, queued_after = _queued_indexes(before), _queued_indexes(after)
    queue = model_queue_key(after[index]) if index in queued_after else None
    if index not in queued_before:
        # Replay serves only queued records: no events are needed to know this one never was.
        if index not in queued_after:
            return (NO_ANSWER_NOTE if RESPONSE_NOT_RECORDED_EXT in _ext(before[index])
                    else NEVER_QUEUED_NOTE)
        # A reply put on a record with no answer queues it for an SDK the workload may
        # never call, so only the re-run can say whether it was served. A change to what
        # else is queued, or an event log with lines missing, leaves it unknown.
        if (queued_after - {index} != queued_before
                or incomplete_divergence(events) is not None
                or _served_events(events, str(queue), after[index], after)):
            return None
        return NO_ANSWER_NOTE
    if queue is None or model_queue_key(before[index]) != queue:
        return None
    recorded = stream_state(before[index])
    streams = (False, True) if recorded is None else (recorded,)
    # The ``error`` block is served only when the re-run could not rebuild the SDK's
    # exception; without proof that it did, a change to that block counts.
    stand_in = _raises(after[index]) and not any(
        e.get("faithful") is True
        for e in _served_events(events, queue, after[index], after)
    )
    try:
        try:
            label, served = _answer(queue, after[index], streams=streams, stand_in=stand_in)
        except _Unservable as why:
            return (
                f"replay cannot serve the targeted call with this substitution ({why}), so "
                "it did not answer the call from it and the re-executed workload never saw "
                f"the substitution; {_CHECKS_ONLY}"
            )
        if _answer(queue, before[index], streams=streams, stand_in=stand_in)[1] != served:
            return None
    except Exception:  # noqa: BLE001 -- records are data; a report never fails the replay
        logger.warning(
            "novafabric replay: could not compare the answers built for the substituted "
            "call; it is reported as delivered", exc_info=True,
        )
        return None
    return (
        f"replay answers this call from {label}, which the substitution does not change, "
        f"so the re-executed workload never saw the substitution; {_CHECKS_ONLY}"
    )
