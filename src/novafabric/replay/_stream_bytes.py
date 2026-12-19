"""Serving a recorded stream as it was cut, and saying whether that was possible."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from novafabric.capture.hooks._sdk_streams import STREAMED_EXT
from novafabric.capture.hooks._stream_body import STREAM_BODY_EXT
from novafabric.capture.hooks._stream_fragments import (
    STREAM_FRAGMENTS_EXT,
    ChunkKinds,
    arguments_text,
)

#: What a served stream's strings are, against what capture received.
BYTES_EXACT = "exact"
BYTES_DIFFER = "differs"
BYTES_UNRECORDED = "unrecorded"
#: The stream had more fragments than capture keeps.
BYTES_TOO_LONG = "too_long"
#: The strings match, but some chunk or block was not served as it arrived.
BYTES_OTHER_CHUNKS = "other_chunks"
#: An Ollama or Bedrock stream that was not served as the recorded bytes.
BYTES_OTHER_BYTES = "other_bytes"

_Key = tuple[int, "int | None"]


def stream_state(record: dict[str, Any]) -> bool | None:
    """Whether the recorded call returned a stream; ``None`` when the record does
    not say (made before capture wrote ``STREAMED_EXT``)."""
    block = record.get("nova.streaming")
    if isinstance(block, dict):
        return block.get("streamed") is not False
    extensions = record.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    if extensions.get("io.novafabric.streaming"):
        return True
    return False if extensions.get(STREAMED_EXT) is False else None


def body_outcome(record: dict[str, Any], served: dict[str, str] | None) -> str:
    """``BYTES_*`` for a stream served as a body, from the signature of what was
    *served* (``None`` when it has none)."""
    extensions = record.get("extensions")
    recorded = extensions.get(STREAM_BODY_EXT) if isinstance(extensions, dict) else None
    if not isinstance(recorded, dict):
        return BYTES_UNRECORDED
    if served is None or recorded.get("sha256") != served["sha256"]:
        return BYTES_OTHER_BYTES
    return BYTES_EXACT


class StreamPlan:
    """One served stream: how to cut it, and what was served.

    A builder asks :meth:`arguments` for each tool call's argument string and
    :meth:`pieces` for each string it sends, and reports the chunks it built to
    :meth:`served_chunks`; :meth:`outcome` then compares what was sent with what
    was recorded. A capsule without the recorded fragments is served as before:
    each string whole, tool arguments as ``json.dumps`` writes them.
    """

    def __init__(self, record: dict[str, Any]) -> None:
        extensions = record.get("extensions")
        extensions = extensions if isinstance(extensions, dict) else {}
        self._lengths: dict[_Key, list[int]] = {}
        self._styles: dict[_Key, str | None] = {}
        self._recorded: list[tuple[int, int | None, int]] | None = None
        self._served: list[tuple[int, int | None, int]] = []
        self._differs = False
        self._truncated = False
        self._kinds: str | None = None
        self._served_kinds: str | None = None
        self._role_chunks: dict[int, str] = {}
        #: A ``response.in_progress`` event arrived at capture.
        self.in_progress = False
        #: ``(event type, output item, count)`` of a Responses stream, as delivered.
        self.event_order: list[tuple[str, int | None, int]] | None = None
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
            self._role_chunks = {int(i): str(s) for i, s in ext.get("role_chunks") or []}
        except (KeyError, TypeError, ValueError):
            return  # not a shape capture writes: as good as absent
        self._recorded = recorded
        kinds = ext.get("chunk_kinds_sha256")
        self._kinds = kinds if isinstance(kinds, str) else None
        self.in_progress = ext.get("in_progress") is True
        self._differs = bool(ext.get("regrouped"))
        for item, tool, length in recorded:
            self._lengths.setdefault((item, tool), []).append(length)
        try:
            self.event_order = [
                (str(kind), None if index is None else int(index), int(count))
                for kind, index, count in ext["events"]
            ]
        except (KeyError, TypeError, ValueError):
            pass  # not recorded, or not a shape capture writes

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

    def served_in(self, strings: list[tuple[int, int | None, int]]) -> None:
        """The order the pieces are sent in, when it is not the order they were built."""
        self._served = strings

    def role_chunk(self, item: int) -> str | None:
        """``"alone"`` / ``"tool"``: the chunk the role of choice *item* arrived in,
        when it was not the first content chunk."""
        return self._role_chunks.get(item)

    def served_chunks(self, kind_of: Callable[[Any], str], chunks: list[Any]) -> None:
        """What the built *chunks* hold, to compare with what arrived at capture."""
        kinds = ChunkKinds()
        for chunk in chunks:
            kinds.add(kind_of(chunk))
        self._served_kinds = kinds.digest()

    def outcome(self) -> str:
        """``BYTES_*`` for what was served as a stream."""
        if self._recorded is not None:
            if self._differs or self._served != self._recorded:
                return BYTES_DIFFER
            if self._kinds is None:
                return BYTES_UNRECORDED
            return BYTES_EXACT if self._served_kinds == self._kinds else BYTES_OTHER_CHUNKS
        return BYTES_TOO_LONG if self._truncated else BYTES_UNRECORDED
