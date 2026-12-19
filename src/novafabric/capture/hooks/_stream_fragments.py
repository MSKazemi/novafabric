"""Where a streamed response was cut, recorded without its content.

A model-call record holds a stream *folded*: one content string per choice and each
tool call's arguments parsed. That loses the chunk boundaries and the bytes of the
argument strings, so mocked replay also needs, under
:data:`STREAM_FRAGMENTS_EXT`:

* ``fragments``: ``[item, tool, length]`` per delivered content or argument string,
  in arrival order. ``item`` is the chat choice index (``0`` elsewhere); ``tool``
  is the tool call's position in the recorded ``tool_calls``, ``null`` for content;
* ``argument_styles``: ``[item, tool, style]``, how that argument string was written
  (:data:`ARGUMENT_STYLES`), ``null`` when no style rebuilds it from the parsed value;
* ``regrouped`` (present only when true): the stream carried the text or the
  fragments in a grouping the record does not keep;
* ``truncated`` (present only when true): more than :data:`MAX_FRAGMENTS`
  fragments arrived, so none was kept and both lists are empty;
* ``chunk_kinds_sha256``: a digest over what every chunk or event held, in order, by
  name only (:func:`chat_chunk_kind` and its siblings), so that a chunk or block
  without a compared string is compared too;
* ``role_chunks`` (chat): ``[item, "alone" | "tool"]`` when the role did not arrive
  with the first content;
* ``in_progress`` (present only when true): a ``response.in_progress`` event arrived;
* ``events`` (Responses): ``[event type, output item, count]`` per run of events of one
  type, in arrival order, for the types in :data:`RESPONSES_EVENT_TYPES`. ``output
  item`` is the item's position in the rebuilt response, ``null`` for an event of no
  item. Absent when replay could not follow it (see :meth:`EventOrder.runs`).

Lengths and names only: no prompt, answer or argument text is copied here.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from novafabric.capture.hooks._tool_call_refs import parse_tool_arguments

STREAM_FRAGMENTS_EXT = "io.novafabric.stream_fragments"

#: Most fragments recorded for one call; a longer stream records that it was longer.
MAX_FRAGMENTS = 20_000

#: Most runs of the Responses event order kept for one call.
MAX_EVENT_RUNS = 2_000

#: The Responses API events replay can rebuild from a record. Every other type is left
#: out of the recorded order, so no name the provider chose is stored.
RESPONSES_EVENT_TYPES = frozenset({
    "response.created", "response.in_progress", "response.output_item.added",
    "response.content_part.added", "response.output_text.delta", "response.output_text.done",
    "response.content_part.done", "response.function_call_arguments.delta",
    "response.function_call_arguments.done", "response.output_item.done",
    "response.completed", "response.incomplete", "response.failed", "error",
})

#: Style name to ``json.dumps`` separators and ``ensure_ascii``.
ARGUMENT_STYLES: dict[str, tuple[tuple[str, str], bool]] = {
    "spaced": ((", ", ": "), True),
    "compact": ((",", ":"), True),
    "spaced-utf8": ((", ", ": "), False),
    "compact-utf8": ((",", ":"), False),
}
#: The provider sent no argument text at all.
STYLE_EMPTY = "empty"
#: Not a JSON object: the record keeps the string itself (``_unparsed``).
STYLE_VERBATIM = "verbatim"


def arguments_text(parsed: Any, style: str) -> str | None:
    """The argument string *style* names for the recorded *parsed* value, or ``None``."""
    if isinstance(parsed, dict) and set(parsed) == {"_unparsed"}:
        return str(parsed["_unparsed"]) if style == STYLE_VERBATIM else None
    if style == STYLE_EMPTY:
        return "" if parsed == {} else None
    if style not in ARGUMENT_STYLES or not isinstance(parsed, dict):
        return None
    separators, ensure_ascii = ARGUMENT_STYLES[style]
    return json.dumps(parsed, separators=separators, ensure_ascii=ensure_ascii)


def argument_style(raw: str) -> str | None:
    """The style that rebuilds *raw* byte for byte from its parsed value, or ``None``."""
    parsed = parse_tool_arguments(raw)
    for style in (STYLE_EMPTY, STYLE_VERBATIM, *ARGUMENT_STYLES):
        if arguments_text(parsed, style) == raw:
            return style
    return None


def _fields(obj: Any) -> dict[str, Any]:
    """The non-null fields of an SDK model, attribute object or mapping."""
    if isinstance(obj, dict):
        items = list(obj.items())
    else:
        try:
            items = list(vars(obj).items())
        except TypeError:
            return {}
        items += list((getattr(obj, "__pydantic_extra__", None) or {}).items())
    return {str(k): v for k, v in items if v is not None and not str(k).startswith("_")}


def chat_chunk_kind(chunk: Any) -> str:
    """What one Chat Completions chunk held, by field name."""
    fields = _fields(chunk)
    parts = []
    for choice in fields.get("choices") or []:
        held = _fields(choice)
        delta = _fields(held.get("delta"))
        names = []
        for call in delta.pop("tool_calls", None) or []:
            of_call = _fields(call)
            function = _fields(of_call.pop("function", None))
            names.append(f"tool_calls({','.join(sorted([*of_call, *function]))})")
        rest = sorted(k for k in held if k not in ("delta", "index"))
        parts.append(f"{held.get('index', 0)}:{','.join(sorted([*delta, *names]))}|"
                     f"{','.join(rest)}")
    if "usage" in fields:
        parts.append("usage")
    return ";".join(parts)


def messages_event_kind(event: Any) -> str:
    """What one Messages stream event held: its type and its block or delta type."""
    fields = _fields(event)
    kind = f"{fields.get('type')}@{fields.get('index')}"
    block = _fields(fields.get("content_block"))
    if block:
        kind += f":{block.get('type')}" + (":citations" if block.get("citations") else "")
    delta_type = _fields(fields.get("delta")).get("type")
    if delta_type:
        kind += f":{delta_type}"
    if _fields(fields.get("message")).get("content"):
        kind += ":content"
    return kind


def responses_event_kind(event: Any) -> str:
    """What one Responses API stream event held: its type and its item or part type."""
    fields = _fields(event)
    held = _fields(fields.get("item")) or _fields(fields.get("part"))
    return f"{fields.get('type')}@{fields.get('output_index')}:{held.get('type')}"


class ChunkKinds:
    """A running digest of chunk kinds, in order. Constant memory."""

    def __init__(self) -> None:
        self._sha = hashlib.sha256()

    def add(self, kind: str) -> None:
        raw = kind.encode("utf-8", "replace")
        self._sha.update(len(raw).to_bytes(4, "big") + raw)

    def digest(self) -> str:
        # Labelled, or the capsule's secret scanner reads 64 bare hex digits as a key.
        return f"sha256:{self._sha.hexdigest()}"


class EventOrder:
    """The order of one Responses stream's events, as runs. Bounded."""

    def __init__(self) -> None:
        #: ``[event type, provider's output index or None, count]``.
        self._runs: list[list[Any]] = []
        self._overflow = False

    def add(self, event: Any) -> None:
        fields = _fields(event)
        kind, index = fields.get("type"), fields.get("output_index")
        if self._overflow or not isinstance(kind, str) or kind not in RESPONSES_EVENT_TYPES:
            return
        index = index if isinstance(index, int) else None
        if self._runs and self._runs[-1][:2] == [kind, index]:
            self._runs[-1][2] += 1
        elif len(self._runs) < MAX_EVENT_RUNS:
            self._runs.append([kind, index, 1])
        else:
            self._overflow = True

    def runs(self, messages: list[int], calls: list[int]) -> list[list[Any]] | None:
        """The runs, with each provider output index replaced by the item's position
        in the rebuilt response: its one message, then its tool calls.

        *messages* and *calls* are the provider's output indexes of the items the
        record holds. Events of other items (reasoning, hosted tools) are left out.
        ``None`` when the rebuilt response cannot keep the delivered order: several
        messages, a tool call ahead of the message, or too many runs.
        """
        held = [*messages, *calls]
        if self._overflow or len(messages) > 1 or held != sorted(held):
            return None
        position = {index: n for n, index in enumerate(held)}
        return [
            [kind, None if index is None else position[index], count]
            for kind, index, count in self._runs
            if index is None or index in position
        ]


class StreamFragments:
    """Collects one stream's fragments as its chunks or events arrive."""

    def __init__(self) -> None:
        #: ``(item, provider's tool key or None, length)``.
        self._fragments: list[tuple[int, int | None, int]] = []
        self.regrouped = False
        self._overflow = False
        self.kinds = ChunkKinds()

    def add(self, strings: list[tuple[int, int | None, str]]) -> None:
        """The content and argument strings one chunk or event carried.

        An empty string carries no bytes: it is kept as a fragment only when it is
        all the chunk carried, so replay can deliver that chunk too.
        """
        carried = [s for s in strings if s[2]] or strings[:1]
        if len(carried) > 1:
            self.regrouped = True  # replay sends one string per chunk
        if len(self._fragments) + len(carried) > MAX_FRAGMENTS:
            self._overflow = True
            return
        self._fragments.extend((item, tool, len(text)) for item, tool, text in carried)

    def extension(
        self, tools: list[tuple[int, int, str]], *, regrouped: bool = False,
        role_chunks: list[list[Any]] | None = None, in_progress: bool = False,
        events: list[list[Any]] | None = None,
    ) -> dict[str, Any]:
        """The :data:`STREAM_FRAGMENTS_EXT` value.

        *tools*: ``(item, provider's tool key, argument string)`` of every recorded
        tool call, in recorded order.
        """
        if self._overflow:
            return {"fragments": [], "argument_styles": [], "truncated": True}
        positions: dict[tuple[int, int], int] = {}
        styles: list[list[Any]] = []
        for item, key, raw in tools:
            position = sum(1 for other, _ in positions if other == item)
            positions[(item, key)] = position
            styles.append([item, position, argument_style(raw)])
        value: dict[str, Any] = {
            "fragments": [
                [item, None if key is None else positions.get((item, key), -1), length]
                for item, key, length in self._fragments
            ],
            "argument_styles": styles,
            "chunk_kinds_sha256": self.kinds.digest(),
        }
        if role_chunks:
            value["role_chunks"] = role_chunks
        if in_progress:
            value["in_progress"] = True
        if events:
            value["events"] = events
        if self.regrouped or regrouped:
            value["regrouped"] = True
        return value
