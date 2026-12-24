"""Hold at most a bounded part of a message the MCP proxy forwards, for its record.

The proxy forwards every byte; this only decides what it keeps. A message within
:data:`MAX_RECORDED_MESSAGE_BYTES` is kept whole and parsed as before. Past it,
the bytes are dropped as they come and only what names the message is read from
them: its ``id``, ``method``, tool name, whether it carries a ``result`` or an
``error``, and the result's ``isError`` and ``resultType``. That takes a tokenizer
rather than a prefix, because a server may write the ``id`` after a large ``result``.
"""
from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterable
from typing import Any

from novafabric.capture.hooks._fail_open import note_capture_failure

#: Largest JSON-RPC line, JSON answer or SSE event kept for a record.
MAX_RECORDED_MESSAGE_BYTES = 16 * 1024 * 1024

#: Longest key or value read from a message past the cap.
_MAX_TOKEN_BYTES = 512
_MAX_DEPTH = 1000
_MAX_MESSAGES = 1000

_RESULT_TYPE = ("result", "resultType")
#: Kept for a ``resultType`` that cannot be read back (a list, an object, ``null``,
#: an over-long string): dropping it would read as absent, which means ``complete``.
_UNREADABLE = "(unreadable)"

_STRUCTURAL = re.compile(rb'[{}\[\]":,]')
_IN_STRING = re.compile(rb'["\\]')
_VALUES = frozenset({
    ("id",), ("method",), ("params", "name"), ("result", "isError"), ("result", "resultType"),
})


def unix_newlines(body: bytes) -> bytes:
    """An SSE *body* with each line ending, which may be CRLF, LF or CR, as LF."""
    return body.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def parse(raw: bytes) -> Any:
    """*raw* as JSON, or ``None``. Too deep or too large a number raises."""
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except UnicodeDecodeError:
        # Forwarded as it came, and a client that decodes leniently has an answer in
        # it: read it as such a client does.
        try:
            return json.loads(text.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return None
    except json.JSONDecodeError:
        return None


class _Frame:
    __slots__ = ("key", "kind", "want_key")

    def __init__(self, kind: bytes) -> None:
        self.kind = kind
        self.key: str | None = None
        self.want_key = kind == b"{"


class _Skeleton:
    """The naming fields of the JSON-RPC messages in a byte stream, piece by piece.

    A message counts only once its object closes, so a cut-off one is never taken
    for an answer.
    """

    def __init__(self) -> None:
        self._stack: list[_Frame] = []
        self._batch = False
        self._current: dict[str, Any] = {}
        self._done: list[dict[str, Any]] = []
        self._token: bytearray | None = None  # the string or scalar being read
        self._scalar: tuple[str, ...] | None = None
        self._in_string = False
        self._escaped = False
        self._over = 0  # levels open past _MAX_DEPTH, only counted

    def value(self) -> Any:
        if not self._done:
            return None
        return self._done if self._batch else self._done[0]

    def _take(self, part: bytes) -> None:
        if self._token is not None:
            room = _MAX_TOKEN_BYTES + 1 - len(self._token)
            self._token += part[:room]

    def _decoded(self) -> Any:
        token, self._token = self._token, None
        if token is None or len(token) > _MAX_TOKEN_BYTES:
            return None
        try:
            return json.loads(token.strip())
        except (ValueError, RecursionError):
            return None

    def _path(self) -> tuple[str, ...] | None:
        """The keys from the message's object down to the value being read."""
        frames = self._stack[1:] if self._batch else self._stack
        if not 1 <= len(frames) <= 2 or any(f.kind != b"{" or f.key is None for f in frames):
            return None
        return tuple(f.key for f in frames if f.key is not None)

    def _store(self, path: tuple[str, ...], value: Any) -> None:
        if value is None and path == _RESULT_TYPE:
            value = _UNREADABLE
        if value is None and path != ("id",):
            return
        if len(path) == 1:
            self._current[path[0]] = value
        else:
            self._current.setdefault(path[0], {})[path[1]] = value

    def feed(self, data: bytes) -> None:
        pos = 0
        while pos < len(data):
            if self._in_string:
                pos = self._string(data, pos)
                continue
            found = _STRUCTURAL.search(data, pos)
            end = found.start() if found else len(data)
            if self._scalar is not None:
                self._take(data[pos:end])
            if found is None:
                return
            self._punctuation(found.group())
            pos = found.end()

    def _string(self, data: bytes, pos: int) -> int:
        if self._escaped:
            self._take(data[pos:pos + 1])
            self._escaped = False
            return pos + 1
        found = _IN_STRING.search(data, pos)
        end = found.end() if found else len(data)
        self._take(data[pos:end])
        if found is None:
            return end
        if found.group() == b"\\":
            self._escaped = True
            return end
        self._in_string = False
        frame = self._stack[-1] if self._stack else None
        if frame is not None and frame.want_key:
            key = self._decoded()
            frame.key = key if isinstance(key, str) else None
        return end

    def _punctuation(self, char: bytes) -> None:
        if self._over and char != b'"':
            self._over += (char in (b"{", b"[")) - (char in (b"}", b"]"))
            return
        frame = self._stack[-1] if self._stack else None
        if char == b'"':
            self._in_string = True
            if frame is not None and frame.want_key:
                self._token = bytearray(b'"') if len(self._stack) <= 3 else None
            elif self._scalar is not None:
                self._take(b'"')
            return
        if char == b":" and frame is not None and frame.want_key:
            frame.want_key = False
            path = self._path()
            if path is not None:
                if path in (("result",), ("error",)):
                    self._current.setdefault(path[0], {})
                if path in _VALUES:
                    self._scalar, self._token = path, bytearray()
            return
        if char in (b",", b"}", b"]"):
            if self._scalar is not None:
                self._store(self._scalar, self._decoded())
                self._scalar = None
            if char == b",":
                if frame is not None and frame.kind == b"{":
                    frame.want_key, frame.key = True, None
                return
            self._close()
            return
        if char in (b"{", b"["):
            if self._scalar == _RESULT_TYPE:
                self._store(self._scalar, None)
            self._scalar, self._token = None, None
            if len(self._stack) >= _MAX_DEPTH:
                self._over = 1
                return
            if not self._stack:
                self._batch = char == b"["
                self._current = {}
            elif self._batch and len(self._stack) == 1:
                self._current = {}
            self._stack.append(_Frame(char))

    def _close(self) -> None:
        if not self._stack:
            return
        closed = self._stack.pop()
        if (
            closed.kind == b"{"
            and len(self._stack) == int(self._batch)
            and len(self._done) < _MAX_MESSAGES
        ):
            self._done.append(self._current)


class BoundedMessage:
    """One JSON-RPC line, answer body or event, fed as it is forwarded."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._size = 0
        self._skeleton: _Skeleton | None = None

    @property
    def truncated(self) -> bool:
        return self._skeleton is not None

    def feed(self, piece: bytes) -> None:
        if self._skeleton is not None:
            self._skeleton.feed(piece)
            return
        self._parts.append(piece)
        self._size += len(piece)
        if self._size > MAX_RECORDED_MESSAGE_BYTES:
            self._skeleton = _Skeleton()
            for part in self._parts:
                self._skeleton.feed(part)
            self._parts = []

    def value(self) -> tuple[Any, bool]:
        """``(parsed, truncated)``. Past the cap, or nested too deep to parse, ``parsed``
        has the same shape (an object or a batch) with only the naming fields."""
        if self._skeleton is not None:
            return self._skeleton.value(), True
        try:
            return parse(b"".join(self._parts)), False
        except RecursionError:
            skeleton = _Skeleton()
            for part in self._parts:
                skeleton.feed(part)
            return skeleton.value(), True


class Answer:
    """An HTTP answer body as it is relayed: what a record needs from it, and no more.

    A JSON body is one :class:`BoundedMessage`. An SSE stream is read event by
    event, and of its messages only the responses to *ids* are kept, so a long
    stream costs one event at a time. Safe to read from the thread that records
    the calls open at a stop while the relay is still feeding it.
    """

    def __init__(self, content_type: str, ids: Iterable[str]) -> None:
        self._sse = content_type == "text/event-stream"
        self._ids = frozenset(ids)
        self._lock = threading.Lock()
        self._message = BoundedMessage()  # the JSON body, or the current event
        self._found: dict[str, tuple[dict[str, Any], bool]] = {}
        self._events = 0
        self._head = b""  # of the current line, until it is known to be data or not
        self._is_data: bool | None = None
        self._blank = True
        self._has_data = False
        self._after_cr = False

    def feed(self, piece: bytes) -> None:
        with self._lock:
            if not self._sse:
                self._message.feed(piece)
                return
            if self._after_cr and piece.startswith(b"\n"):
                piece = piece[1:]  # the rest of a CRLF
                self._after_cr = False
            if piece:
                self._after_cr = piece.endswith(b"\r")
            piece = unix_newlines(piece)
            start = 0
            while True:
                end = piece.find(b"\n", start)
                self._line_part(piece[start:] if end < 0 else piece[start:end])
                if end < 0:
                    return
                self._line_end()
                start = end + 1

    def _line_part(self, part: bytes) -> None:
        if not part:
            return
        if self._blank and part.strip():
            self._blank = False
        if self._is_data is None:
            self._head += part
            if len(self._head) < 5:
                return
            self._is_data = self._head.startswith(b"data:")
            part, self._head = self._head[5:], b""
        if self._is_data:
            self._message.feed(part)

    def _line_end(self) -> None:
        if self._is_data:
            self._has_data = True
        elif self._blank and self._has_data:
            self._events += 1
            self._keep(self._found)
            self._message, self._has_data = BoundedMessage(), False
        self._head, self._is_data, self._blank = b"", None, True

    def _keep(self, found: dict[str, tuple[dict[str, Any], bool]]) -> None:
        """Add the current event's responses to *found*; the first per id wins."""
        try:
            parsed, truncated = self._message.value()
        except (ValueError, RecursionError) as exc:
            note_capture_failure("mcp-proxy", "tool-calls", exc)
            return
        for msg in parsed if isinstance(parsed, list) else [parsed]:
            if (
                isinstance(msg, dict)
                and "method" not in msg
                and ("result" in msg or "error" in msg)
                and "id" in msg
                and str(msg["id"]) in self._ids
            ):
                found.setdefault(str(msg["id"]), (msg, truncated))

    @property
    def events(self) -> int:
        """SSE events seen, an unterminated last one included."""
        with self._lock:
            return self._events + int(self._has_data or bool(self._is_data))

    def response(self, request_id: Any) -> tuple[dict[str, Any], bool]:
        """``(response, truncated)`` to *request_id* in an SSE stream, else ``({}, False)``."""
        with self._lock:
            found = dict(self._found)
            self._keep(found)  # an event the stream ended without terminating
            return found.get(str(request_id), ({}, False))

    def body(self) -> tuple[Any, bool]:
        """:meth:`BoundedMessage.value` of a JSON body."""
        with self._lock:
            return self._message.value()
