"""A decoding error that no longer holds the document it is about.

``bytes.decode`` raises a ``UnicodeDecodeError`` that keeps all the bytes it was given,
and its ``repr`` shows them. Kept as the cause of a NovaFabric error it takes a whole
capsule or configuration file along to whatever logs or reports the full chain.
"""

from __future__ import annotations

from typing import TypeVar

__all__ = ["decode_utf8", "without_document"]

_E = TypeVar("_E", bound=BaseException)


def without_document(exc: _E) -> _E:
    """*exc* itself; a ``UnicodeDecodeError`` keeps its message but not the bytes.

    For ``raise OurError(...) from without_document(exc)``. Any other error is
    returned as it is, so a handler of several kinds can use it too.
    """
    if isinstance(exc, UnicodeDecodeError):
        start, end = exc.start, exc.end
        # The message names one bad byte and its place, both read from ``object``.
        bad = exc.object[start:end] if end - start == 1 else bytes(end - start)
        exc.object = bytes(start) + bad
        exc.args = (exc.encoding, b"", start, end, exc.reason)  # its repr
    return exc


def decode_utf8(raw: bytes, errors: str = "strict") -> str:
    """``raw.decode("utf-8", errors)``, whose error does not hold *raw*."""
    try:
        return raw.decode("utf-8", errors)
    except UnicodeDecodeError as exc:
        without_document(exc)
        raise
