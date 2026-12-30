"""Compare a replayed model request with the recorded one (issues #59, #697).

A served surface answers by position (ADR-0300), so a replay that sends another
prompt still gets every recorded response. This compares what the capsule keeps
of a request -- ``gen_ai.request.model`` and ``gen_ai.request.messages`` --
with what the replayed process sent. The sent request is read with the same
functions capture uses, and both sides go through the capsule's redaction, with
the rules the capsule was recorded with (:mod:`._recorded_pack`). Two different
values that one rule masks read as equal: the capsule does not hold them.
Nothing returned here holds a message value.

A heuristic, not a proof: a request whose messages differ only in text written
like a date or a time of day is told apart (:func:`differs_only_in_time`), since
replay does not substitute the clock. The heuristic yields to positive evidence
that two replies were swapped (:meth:`RecordedRequests.swapped`).

What differs only because of replay is not a difference. An earlier reply that
the workload sends back is compared on what replay serves of it: text and tool
calls (parsed arguments), not thinking or reasoning blocks, extra response
fields, or the item ids replay makes up.

A record that a masker or a PII token rewrote at capture cannot be compared, and
neither can a call sent after a response rewritten that way was served: the
workload was handed something other than what it received at capture.

A ``system`` argument is compared only when the record holds it as a leading
``system`` message. Not compared: any other system prompt passed outside
``messages`` (Responses ``instructions`` and Ollama ``system`` are compared),
tool definitions and sampling parameters.

A request holding inline media is not compared, except a Bedrock Converse one:
both sides are reduced to the media's type, size and SHA-256
(:func:`compared_messages`).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from novafabric._lines import split_lines
from novafabric.capture._jsonable import to_jsonable
from novafabric.capture._tool_codec import redact_for_digest
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_STREAM_SURFACE,
    BEDROCK_CONVERSE_SURFACE,
)
from novafabric.capture.hooks._ollama import OLLAMA_GENERATE_SURFACE
from novafabric.capture.hooks._ollama import request_body as ollama_request_body
from novafabric.capture.hooks._otel_genai import (
    _responses_messages,
    _with_system,
)
from novafabric.capture.hooks._tool_call_refs import parse_tool_arguments
from novafabric.capture.media import converse_comparison_form, iter_message_media
from novafabric.pii.envelope import TOKEN_RE
from novafabric.replay._recorded_pack import pack_of
from novafabric.replay._served_answer import served_answer

#: Set in the replayed process by a mocked replay that fails on a changed request.
REQUEST_CHANGES_ENV = "NOVAFABRIC_REPLAY_REQUEST_CHANGES"
REQUEST_CHANGES_FAIL = "fail"

#: Extension the engine adds to its *queue copy* of a record (never the capsule):
#: which sides of it a masker rewrote.
REWRITTEN_EXT = "io.novafabric.replay.rewritten_at_capture"
REQUEST_SIDE = "request"
RESPONSE_SIDE = "response"

#: ``model_request`` event reason for a call that a rewrite made incomparable.
REQUEST_CHECK_REWRITTEN = "rewritten_at_capture"
#: The same for the tool-result echo check.
ECHO_REWRITTEN = (
    "the capsule holds values a masker or a PII token rewrote at capture, so this "
    "result cannot be compared"
)

#: ``model_request`` event outcome, and the note, for a difference in dates and
#: times alone.
TIME_ONLY_OUTCOME = "time_only"
TIME_ONLY_NOTE = "request changed: time values only"

#: Event: the ``model_request`` already logged for ``(surface, call_index)`` was
#: exchanged with a later one, so it counts as mismatched and swapped.
SWAPPED_REQUEST_EVENT = "model_request_swapped"

_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November"
    r"|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?"
)
_WEEKDAY = r"(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|Mon|Tue|Wed|Thu|Fri|Sat|Sun),? "
_MM_DD = r"(?:0[1-9]|1[0-2])[-/](?:0[1-9]|[12]\d|3[01])"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = rf"(?:\d{{4}}[-/]{_MM_DD}|{_DAY} {_MONTH},? \d{{4}}|{_MONTH} {_DAY},? \d{{4}})"
_SECONDS = r"(?::[0-5]\d(?:[.,]\d{1,9})?)?"
_CLOCK = (
    rf"(?:(?:0?[1-9]|1[0-2]):[0-5]\d{_SECONDS} ?[AaPp][Mm]"
    rf"|(?:[01]\d|2[0-3]):[0-5]\d{_SECONDS}(?:Z| ?UTC| ?GMT|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?)"
)
#: A date (with or without a time) or a time of day. Bare numbers (epoch seconds),
#: a month or a weekday alone, and digits inside a word or a name do not match.
_TIME_VALUE = re.compile(
    rf"(?<![\w-])(?:(?:{_WEEKDAY})?{_DATE}(?:(?:T| at | ){_CLOCK})?|(?<![.:]){_CLOCK})"
    r"(?![\w-]|:\d)"
)

_CONVERSE_QUEUES = (BEDROCK_CONVERSE_SURFACE, BEDROCK_CONVERSE_STREAM_SURFACE)

_MODEL_CALLS_REF = re.compile(r"model-calls\.jsonl#L(\d+)(?: (.*))?", re.DOTALL)
#: Record fields a served reply is built from.
_RESPONSE_PATHS = ("gen_ai.response.", "extensions", "error")

#: Reply blocks and items a record does not keep, so replay cannot serve them.
_KEPT_BLOCK_TYPES = ("text", "tool_use")
_UNSERVED_ITEMS = frozenset({
    "reasoning", "web_search_call", "file_search_call", "code_interpreter_call",
    "image_generation_call", "computer_call", "local_shell_call", "mcp_list_tools",
    "mcp_call", "mcp_approval_request", "custom_tool_call",
})
_ROLES = frozenset({"system", "developer", "user", "assistant", "tool", "function"})
_ITEM_TYPES = frozenset({"function_call_output", "item_reference", "message"})
_FIELDS = ("role", "content", "tool_calls", "name", "tool_call_id", "call_id", "output")
_MAX_LABEL = 64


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


def _call(call: Any) -> Any:
    """A tool call of an earlier reply: id, name and parsed arguments."""
    if not isinstance(call, dict):
        return call
    function = call.get("function")
    function = function if isinstance(function, dict) else call
    return {
        "id": call.get("id"),
        "name": function.get("name"),
        "arguments": parse_tool_arguments(function.get("arguments")),
    }


def _served_fields(message: Any) -> Any:
    """An assistant message reduced to what replay serves of a reply."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return message
    content = message.get("content")
    raw_calls = message.get("tool_calls")
    calls = [_call(c) for c in raw_calls] if isinstance(raw_calls, list) else []
    # Typed blocks (Anthropic, content parts). Bedrock blocks carry no "type", and a
    # media reference in a Converse message is compared whole.
    if isinstance(content, list) and all(
        isinstance(b, dict) and isinstance(b.get("type"), str) and "media" not in b
        for b in content
    ):
        kept = [b for b in content if b["type"] in _KEPT_BLOCK_TYPES]
        calls += [
            {"id": b.get("id"), "name": b.get("name"), "arguments": b.get("input")}
            for b in kept if b["type"] == "tool_use"
        ]
        # Joined as capture joins the text blocks of a reply.
        content = " ".join(str(b.get("text") or "") for b in kept if b["type"] == "text")
    return {
        "role": "assistant", "content": content, "tool_calls": calls,
        "name": message.get("name"),
    }


def _item_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(part.get("text") or part.get("refusal") or "")
        for part in content if isinstance(part, dict)
    )


def _output_turns(items: list[Any]) -> list[Any]:
    """Responses API reply items sent back, merged into one assistant turn each,
    as capture folds a reply (``responses_choice``)."""
    out: list[Any] = []
    turn: dict[str, Any] | None = None
    for item in items:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind in _UNSERVED_ITEMS:
            continue
        message = (
            isinstance(item, dict) and item.get("role") == "assistant"
            and kind in (None, "message")
        )
        if not (message or kind == "function_call"):
            turn = None
            out.append(item)
            continue
        if turn is None:
            turn = {"role": "assistant", "content": "", "tool_calls": []}
            out.append(turn)
        if kind == "function_call":
            turn["tool_calls"].append({
                "id": item.get("call_id"), "name": item.get("name"),
                "arguments": item.get("arguments"),
            })
        else:
            turn["content"] += _item_text(item.get("content"))
    return out


def compared_messages(queue: str, messages: Any) -> Any:
    """A recorded or sent message list as *queue* compares it."""
    return converse_comparison_form(messages) if queue in _CONVERSE_QUEUES else messages


def _view(queue: str, messages: list[Any], pack: str | None) -> list[Any]:
    """*messages* as they are compared: JSON values, redacted, earlier replies
    reduced to what replay serves."""
    messages = compared_messages(queue, messages)
    plain = redact_for_digest(_set_fields(to_jsonable(messages)), pack=pack)
    # Twice: masking one of two keys written together can uncover the other, and the recorded
    # side has been through the rules once more than the sent one.
    plain = redact_for_digest(plain, pack=pack)
    if queue == "openai.responses":
        plain = _output_turns(plain)
    return [_set_fields(_served_fields(m)) for m in plain]


def _sent_messages(queue: str, request: Mapping[str, Any]) -> list[Any] | None:
    """The messages of the sent *request*, read as capture reads them; ``None``
    when there are none to read. A one-shot iterable is never consumed."""
    if queue == "openai.responses" and "messages" not in request:
        if not isinstance(request.get("input"), (str, list, tuple)):
            return None
        return _responses_messages(dict(request))
    if queue == OLLAMA_GENERATE_SURFACE and "messages" not in request:
        body = ollama_request_body(dict(request), queue)
        return _with_system(body, body["messages"])
    messages = request.get("messages")
    return list(messages) if isinstance(messages, (list, tuple)) else None


def _without_repeated_system(messages: list[Any]) -> list[Any]:
    """Drop one copy of a system message that a capture before #721 recorded twice.

    Those captures hold ``[system, system, user]`` for ``/api/generate``; the sent
    request had one system prompt. Only an identical leading pair is collapsed.
    """
    if (len(messages) >= 2 and isinstance(messages[0], dict) and messages[0] == messages[1]
            and messages[0].get("role") == "system"):
        return messages[1:]
    return messages


def _recorded_messages(record: Mapping[str, Any], queue: str) -> list[Any] | None:
    """The messages *record* holds, or ``None`` when they cannot be compared."""
    recorded = record.get("gen_ai.request.messages")
    if queue == OLLAMA_GENERATE_SURFACE and isinstance(recorded, list):
        recorded = _without_repeated_system(recorded)
    if not isinstance(recorded, list) or not recorded:
        return None
    if queue not in _CONVERSE_QUEUES and _has_media(recorded):
        return None
    return recorded


def _holds_system(recorded: list[Any]) -> bool:
    return isinstance(recorded[0], dict) and recorded[0].get("role") == "system"


def _sent_beside(
    holds_system: bool, request: Mapping[str, Any], queue: str
) -> list[Any] | None:
    """The sent messages as read against a record that does or does not start with a
    ``system`` message."""
    live = _sent_messages(queue, request)
    system = request.get("system")
    if (live is not None and holds_system and queue != OLLAMA_GENERATE_SURFACE
            and isinstance(system, (str, list)) and system):
        live = [{"role": "system", "content": system}, *live]
    return live


def _sides(
    record: Mapping[str, Any], request: Mapping[str, Any], queue: str
) -> tuple[list[Any], list[Any]] | None:
    """``(recorded, sent)`` messages as compared, or ``None`` when they cannot be."""
    recorded = _recorded_messages(record, queue)
    if recorded is None:
        return None
    live = _sent_beside(_holds_system(recorded), request, queue)
    if live is None:
        return None
    pack = pack_of(record)
    return _view(queue, recorded, pack), _view(queue, live, pack)


def _digest(viewed: Any) -> str:
    """A digest of what :func:`_view` returned: its text is masked as it is compared."""
    text = json.dumps(
        viewed, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def compare_request(
    record: Mapping[str, Any], request: Mapping[str, Any], queue: str = "openai"
) -> list[str] | None:
    """The fields of *request* that differ from *record* (``[]``: none), or
    ``None`` when the messages, or a model the record does not name, cannot be compared."""
    sides = _sides(record, request, queue)
    if sides is None:
        return None
    differs = []
    model = request.get("model")
    # An imported record may name no model (ADR-0428): nothing to differ from.
    unnamed = "gen_ai.request.model" not in record and bool(
        record.get("novafabric.mapping_version")
    )
    if model is not None and not unnamed and str(model) != record.get("gen_ai.request.model"):
        differs.append("model")
    if _digest(sides[1]) != _digest(sides[0]):
        differs.append("messages")
    return None if unnamed and not differs else differs


def _without_time_values(value: Any) -> Any:
    if isinstance(value, str):
        return _TIME_VALUE.sub("\x00", value)
    if isinstance(value, dict):
        return {k: _without_time_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_time_values(v) for v in value]
    return value


def differs_only_in_time(
    record: Mapping[str, Any], request: Mapping[str, Any], queue: str, fields: list[str]
) -> bool:
    """Whether the *fields* :func:`compare_request` named differ only in dates and
    times. A changed model is never such a difference."""
    if fields != ["messages"]:
        return False
    sides = _sides(record, request, queue)
    if sides is None:
        return False
    recorded, sent = (_without_time_values(side) for side in sides)
    return _digest(recorded) == _digest(sent)


#: Most recorded requests walked to close one cycle of exchanged requests; a longer
#: cycle is not reported.
MAX_EXCHANGE_CYCLE = 64

#: ``(starts with a system message, digest of the messages)``.
_Key = tuple[bool, str]


def _other_answer_on_the_wrong_side(
    members: list[tuple[int, str, str]], *, later_start: bool
) -> Iterator[int]:
    """Of ``(position, started_at, answer)`` in scan order, the positions that an
    earlier member in the scan, with another answer, started after (*later_start*)
    or before. Two members of different answers are all that need keeping."""
    kept: list[tuple[str, str]] = []
    for position, started, answer in members:
        if any(
            a != answer and (s > started if later_start else s < started) for s, a in kept
        ):
            yield position
        kept.append((started, answer))
        kept.sort(reverse=later_start)
        second = next((e for e in kept[1:] if e[1] != kept[0][1]), None)
        kept = kept[:1] if second is None else [kept[0], second]


class RecordedRequests:
    """One queue's recorded requests, to ask whether two replies were swapped.

    A queue answers by position, and a position names the call that *finished* there.
    Calls in flight together may finish in another order than they were made, and are
    then handed each other's replies. Overlapping in time is not evidence of that:
    calls that overlap and finish in the order they were made keep their replies.
    """

    def __init__(self, records: list[dict[str, Any]], queue: str) -> None:
        self._records = records
        self._queue = queue
        self._pack = next((p for r in records if (p := pack_of(r)) is not None), None)
        #: Request -> the positions that recorded it.
        self._exact: dict[_Key, list[int]] = {}
        self._key_of: dict[int, _Key] = {}
        self._answers: dict[int, str] = {}
        #: Recorded request -> request sent in its place -> the position it was sent at.
        self._exchanges: dict[_Key, dict[_Key, int]] = {}
        #: Positions another call's reply may have been written to, built on first use.
        self._uncertain: set[int] | None = None
        for index, record in enumerate(records):
            recorded = _recorded_messages(record, queue)
            if recorded is None or rewritten_at_capture(record)[0]:
                continue
            key = (_holds_system(recorded), _digest(_view(queue, recorded, self._pack)))
            self._exact.setdefault(key, []).append(index)
            self._key_of[index] = key

    def _sent_keys(self, request: Mapping[str, Any]) -> Iterator[_Key]:
        """The recorded requests that *request* is exactly, model aside."""
        for system in (False, True):
            live = _sent_beside(system, request, self._queue)
            if live is None:
                continue
            key = (system, _digest(_view(self._queue, live, self._pack)))
            if key in self._exact:
                yield key

    def _equal(self, request: Mapping[str, Any]) -> Iterator[int]:
        """The positions whose recorded model and messages are those of *request*."""
        model = request.get("model")
        for key in self._sent_keys(request):
            for index in self._exact[key]:
                recorded = self._records[index].get("gen_ai.request.model")
                if model is None or str(model) == recorded:
                    yield index

    def _answer(self, index: int) -> str:
        if index not in self._answers:
            self._answers[index] = served_answer(self._records[index])
        return self._answers[index]

    def swapped(self, index: int, request: Mapping[str, Any]) -> bool:
        """Whether *request*, which differs from the record at *index*, is exactly that
        of a record with another answer whose call and the one at *index* finished in
        the other order than they were made."""
        own = self._records[index].get("started_at")
        if not isinstance(own, str):
            return False
        for other in self._equal(request):
            # Capture writes one fixed-width UTC form, so text order is time order.
            started = self._records[other].get("started_at")
            if (isinstance(started, str) and started != own
                    and (started < own) != (other < index)
                    and self._answer(other) != self._answer(index)):
                return True
        return False

    def exchanged(self, index: int, request: Mapping[str, Any]) -> list[int]:
        """The positions whose requests *request*, sent at *index*, shows were
        exchanged: each was sent exactly the recorded request of the next, round to
        the first, and they were not all answered alike. ``[]``: no such evidence.

        Times play no part, so it holds for calls that finished in the order they were
        made. A loop whose dates moved on by one run reads like a chain, never a ring.
        """
        own = self._key_of.get(index)
        if own is None:
            return []
        found: list[int] = []
        for target in (k for i in self._equal(request) if (k := self._key_of[i]) != own):
            if not found:
                path = self._path(target, own)
                if path is not None and len({self._answer(i) for i in (*path, index)}) > 1:
                    found = [*path, index]
            self._exchanges.setdefault(own, {}).setdefault(target, index)
        return found

    def _path(self, start: _Key, goal: _Key) -> list[int] | None:
        """The positions of the exchanges leading from *start* to *goal*."""
        queue: list[tuple[_Key, list[int]]] = [(start, [])]
        seen = {start}
        for key, path in queue:
            for target, position in self._exchanges.get(key, {}).items():
                if target == goal:
                    return [*path, position]
                if target not in seen and len(seen) < MAX_EXCHANGE_CYCLE:
                    seen.add(target)
                    queue.append((target, [*path, position]))
        return None

    def may_be_swapped(self, index: int) -> bool:
        """Whether the reply at *index* may be that of another call whose request is
        the same apart from dates and times: the two finished in the other order than
        they were made and were answered differently. For a request that differs from
        its record in those values only, nothing says which of the two it is."""
        if self._uncertain is None:
            groups: dict[tuple[Any, bool, str], list[tuple[int, str, str]]] = {}
            for position, record in enumerate(self._records):
                recorded = _recorded_messages(record, self._queue)
                started = record.get("started_at")
                if (recorded is None or not isinstance(started, str)
                        or rewritten_at_capture(record)[0]):
                    continue
                viewed = _without_time_values(_view(self._queue, recorded, self._pack))
                key = (
                    str(record.get("gen_ai.request.model")), _holds_system(recorded),
                    _digest(viewed),
                )
                groups.setdefault(key, []).append((position, started, ""))
            self._uncertain = set()
            for group in groups.values():
                if len(group) < 2:
                    continue
                members = [(p, s, self._answer(p)) for p, s, _ in group]
                self._uncertain.update(
                    _other_answer_on_the_wrong_side(members, later_start=True)
                )
                self._uncertain.update(
                    _other_answer_on_the_wrong_side(members[::-1], later_start=False)
                )
        return index in self._uncertain


def _label(value: Any) -> str:
    """A model id, safe to print."""
    text = str(redact_for_digest(str(value)))[:_MAX_LABEL]
    return repr(text)


def _messages_difference(recorded: list[Any], sent: list[Any]) -> str:
    """Where the first differing message is and how big the difference is.
    Positions, field names and lengths only -- never a value."""
    count = f"{len(recorded)} message(s) recorded, {len(sent)} sent"
    for index, (a, b) in enumerate(zip(recorded, sent, strict=False)):
        if _digest(a) == _digest(b):
            continue
        a = a if isinstance(a, dict) else {}
        b = b if isinstance(b, dict) else {}
        role, kind = b.get("role"), b.get("type")
        who = role if role in _ROLES else kind if kind in _ITEM_TYPES else "other"
        field = next((f for f in _FIELDS if a.get(f) != b.get(f)), "another field")
        text = f"message {index + 1} ({who}) {field} differs"
        old, new = a.get(field), b.get(field)
        if isinstance(old, str) and isinstance(new, str):
            at = next(
                (i for i, (x, y) in enumerate(zip(old, new, strict=False)) if x != y),
                min(len(old), len(new)),
            )
            text += (
                f" (recorded {len(old)} characters, sent {len(new)}, "
                f"first difference at character {at + 1})"
            )
        return f"{text}; {count}"
    return f"{count}; message {min(len(recorded), len(sent)) + 1} is the first without a match"


def describe_difference(
    record: Mapping[str, Any], request: Mapping[str, Any], queue: str, fields: list[str]
) -> str:
    """A short, redacted account of the *fields* :func:`compare_request` named."""
    parts = []
    if "model" in fields:
        parts.append(
            f"the model differs (recorded {_label(record.get('gen_ai.request.model'))}, "
            f"sent {_label(request.get('model'))})"
        )
    sides = _sides(record, request, queue) if "messages" in fields else None
    if sides is not None:
        parts.append(_messages_difference(*sides))
    return "; ".join(parts)


def rewritten_at_capture(record: Mapping[str, Any]) -> tuple[bool, bool]:
    """``(request, response)``: whether that side of *record* holds something a
    masker or a PII token put there."""
    ext = record.get("extensions")
    marked = ext.get(REWRITTEN_EXT) if isinstance(ext, dict) else None
    marked = marked if isinstance(marked, list) else []

    def side(name: str, key: str) -> bool:
        if name in marked:
            return True
        # A stored media blob that was masked: its hash and size are not what was sent.
        if name == REQUEST_SIDE and any(
            media.get("redacted") and media.get("blob_ref")
            for media in iter_message_media(record.get(key))
        ):
            return True
        return TOKEN_RE.search(json.dumps(record.get(key), default=str)) is not None

    return (
        side(REQUEST_SIDE, "gen_ai.request.messages"),
        side(RESPONSE_SIDE, "gen_ai.response.choices"),
    )


def masked_sides(model_calls_text: str, proof: Mapping[str, Any]) -> dict[str, set[str]]:
    """``model_call_id`` -> the sides of its record a masker rewrote, from the
    findings and errors of ``redaction-proof.json``."""
    lines = split_lines(model_calls_text)
    out: dict[str, set[str]] = {}
    for key in ("masker_findings", "masker_errors"):
        entries = proof.get(key)
        for entry in entries if isinstance(entries, list) else []:
            ref = entry.get("target_ref") if isinstance(entry, dict) else None
            found = _MODEL_CALLS_REF.fullmatch(ref) if isinstance(ref, str) else None
            if found is None or not 0 < int(found[1]) <= len(lines):
                continue
            path = found[2] or ""
            sides = set()
            if not path or path.startswith("gen_ai.request."):
                sides.add(REQUEST_SIDE)
            if not path or path.startswith(_RESPONSE_PATHS):
                sides.add(RESPONSE_SIDE)
            try:
                record = json.loads(lines[int(found[1]) - 1])
            except ValueError:
                continue
            if sides and isinstance(record, dict):
                out.setdefault(str(record.get("model_call_id")), set()).update(sides)
    return out


def mark_rewritten(
    records: list[dict[str, Any]], sides: Mapping[str, set[str]]
) -> list[dict[str, Any]]:
    """Copies of *records* carrying :data:`REWRITTEN_EXT` where *sides* names them."""
    out = []
    for record in records:
        found = sides.get(str(record.get("model_call_id")))
        if found:
            ext = record.get("extensions")
            ext = dict(ext) if isinstance(ext, dict) else {}
            ext[REWRITTEN_EXT] = sorted(found)
            record = {**record, "extensions": ext}
        out.append(record)
    return out
