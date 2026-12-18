"""Serving a recorded stream as it was cut, and saying whether that was possible."""

from __future__ import annotations

from typing import Any

from novafabric.capture.hooks._stream_fragments import (
    STREAM_FRAGMENTS_EXT,
    arguments_text,
)

#: What a served stream's strings are, against what capture received.
BYTES_EXACT = "exact"
BYTES_DIFFER = "differs"
BYTES_UNRECORDED = "unrecorded"
#: The stream had more fragments than capture keeps.
BYTES_TOO_LONG = "too_long"

_Key = tuple[int, "int | None"]


def _streamed_at_capture(record: dict[str, Any], extensions: dict[str, Any]) -> bool:
    return isinstance(record.get("nova.streaming"), dict) or bool(
        extensions.get("io.novafabric.streaming")
    )


class StreamPlan:
    """One served stream: how to cut it, and what was served.

    A builder asks :meth:`arguments` for each tool call's argument string and
    :meth:`pieces` for each string it sends; :meth:`outcome` then compares what
    was sent with what was recorded. A capsule without the recorded fragments is
    served as before: each string whole, tool arguments as ``json.dumps`` writes them.
    """

    def __init__(self, record: dict[str, Any]) -> None:
        extensions = record.get("extensions")
        extensions = extensions if isinstance(extensions, dict) else {}
        self._streamed = _streamed_at_capture(record, extensions)
        self._lengths: dict[_Key, list[int]] = {}
        self._styles: dict[_Key, str | None] = {}
        self._recorded: list[tuple[int, int | None, int]] | None = None
        self._served: list[tuple[int, int | None, int]] = []
        self._differs = False
        self._truncated = False
        ext = extensions.get(STREAM_FRAGMENTS_EXT)
        if not isinstance(ext, dict):
            return
        if ext.get("truncated"):
            self._truncated = True
            return
        try:
            recorded = [(int(i), None if t is None else int(t), int(n))
                        for i, t, n in ext["fragments"]]
            self._styles = {(int(i), int(t)): s for i, t, s in ext["argument_styles"]}
        except (KeyError, TypeError, ValueError):
            return  # not a shape capture writes: as good as absent
        self._recorded = recorded
        self._differs = bool(ext.get("regrouped"))
        for item, tool, length in recorded:
            self._lengths.setdefault((item, tool), []).append(length)

    def arguments(self, item: int, tool: int, parsed: Any) -> str | None:
        """The recorded argument string, or ``None`` when it cannot be rebuilt."""
        if self._recorded is None:
            return None
        style = self._styles.get((item, tool))
        text = None if style is None else arguments_text(parsed, style)
        if text is None:
            self._differs = True
        return text

    def pieces(self, item: int, tool: int | None, text: str) -> list[str]:
        """*text* cut as recorded; whole when the recorded cuts do not add up to it."""
        lengths = self._lengths.get((item, tool), [])
        if self._recorded is not None and not lengths and not text:
            return []  # nothing was delivered for it
        if not lengths or sum(lengths) != len(text) or min(lengths) < 0:
            pieces = [text]
        else:
            pieces, start = [], 0
            for length in lengths:
                pieces.append(text[start:start + length])
                start += length
        self._served.extend((item, tool, len(piece)) for piece in pieces)
        return pieces

    def outcome(self) -> str | None:
        """``BYTES_*`` for what was served; ``None`` for a call that was not streamed."""
        if self._recorded is not None:
            same = not self._differs and self._served == self._recorded
            return BYTES_EXACT if same else BYTES_DIFFER
        if not self._streamed:
            return None
        if not any(n for _, _, n in self._served):
            return BYTES_EXACT  # no string was served, so none can differ
        return BYTES_TOO_LONG if self._truncated else BYTES_UNRECORDED
