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
  fragments arrived, so none was kept and both lists are empty.

Lengths and names only: no prompt, answer or argument text is copied here.
"""

from __future__ import annotations

import json
from typing import Any

from novafabric.capture.hooks._tool_call_refs import parse_tool_arguments

STREAM_FRAGMENTS_EXT = "io.novafabric.stream_fragments"

#: Most fragments recorded for one call; a longer stream records that it was longer.
MAX_FRAGMENTS = 20_000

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


class StreamFragments:
    """Collects one stream's fragments as its chunks or events arrive."""

    def __init__(self) -> None:
        #: ``(item, provider's tool key or None, length)``.
        self._fragments: list[tuple[int, int | None, int]] = []
        self.regrouped = False
        self._overflow = False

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
        self, tools: list[tuple[int, int, str]], *, regrouped: bool = False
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
        }
        if self.regrouped or regrouped:
            value["regrouped"] = True
        return value
