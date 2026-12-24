"""Minimal bounded, deterministic CBOR (RFC 8949) for COSE_Sign1 envelopes.

Only the subset a COSE header and signature structure need: integers, byte and
text strings, arrays, maps with integer or text keys, tags, ``null`` and the two
booleans. Floats, indefinite lengths, duplicate map keys, trailing bytes and
over-deep nesting are refused, so a decoder never has to guess what was signed.
Private to :mod:`novafabric.envelopes.scitt`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from novafabric._decode_error import without_document

#: Deepest nesting the decoder follows.
MAX_DEPTH = 16


class CborError(ValueError):
    """The value cannot be encoded, or the bytes are not acceptable CBOR."""


@dataclass(frozen=True)
class Tag:
    """A tagged CBOR item (major type 6)."""

    number: int
    value: Any


def _head(major: int, argument: int) -> bytes:
    if argument < 24:
        return bytes([(major << 5) | argument])
    for extra, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if argument < 1 << (8 * size):
            return bytes([(major << 5) | extra]) + argument.to_bytes(size, "big")
    raise CborError("integer does not fit in 64 bits")


def encode(value: Any) -> bytes:
    """Encode *value* with shortest-form heads and sorted map keys."""
    if value is None:
        return b"\xf6"
    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    if isinstance(value, int):
        return _head(0, value) if value >= 0 else _head(1, -1 - value)
    if isinstance(value, bytes):
        return _head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _head(3, len(raw)) + raw
    if isinstance(value, (list, tuple)):
        return _head(4, len(value)) + b"".join(encode(v) for v in value)
    if isinstance(value, dict):
        pairs = sorted((encode(k), encode(v)) for k, v in value.items())
        return _head(5, len(pairs)) + b"".join(k + v for k, v in pairs)
    if isinstance(value, Tag):
        return _head(6, value.number) + encode(value.value)
    raise CborError(f"cannot encode {type(value).__name__}")


def _decode_item(data: bytes, pos: int, depth: int) -> tuple[Any, int]:
    if depth > MAX_DEPTH:
        raise CborError("CBOR is nested too deeply")
    if pos >= len(data):
        raise CborError("CBOR is truncated")
    major, extra = data[pos] >> 5, data[pos] & 0x1F
    pos += 1
    if major == 7:
        simple: dict[int, Any] = {20: False, 21: True, 22: None}
        if extra not in simple:
            raise CborError("floats and other simple values are not accepted")
        return simple[extra], pos
    if extra < 24:
        argument = extra
    elif extra <= 27:
        size = 1 << (extra - 24)
        if pos + size > len(data):
            raise CborError("CBOR is truncated")
        argument = int.from_bytes(data[pos : pos + size], "big")
        pos += size
    else:
        raise CborError("indefinite or reserved CBOR lengths are not accepted")
    if major == 0:
        return argument, pos
    if major == 1:
        return -1 - argument, pos
    if major in (2, 3):
        if argument > len(data) - pos:
            raise CborError("CBOR is truncated")
        raw = data[pos : pos + argument]
        if major == 2:
            return raw, pos + argument
        try:
            return raw.decode("utf-8"), pos + argument
        except UnicodeDecodeError as exc:
            raise CborError("CBOR text string is not UTF-8") from without_document(exc)
    if major == 6:
        inner, pos = _decode_item(data, pos, depth + 1)
        return Tag(argument, inner), pos
    # An array or map cannot hold more items than there are bytes left.
    if argument > len(data) - pos:
        raise CborError("CBOR is truncated")
    if major == 4:
        items: list[Any] = []
        for _ in range(argument):
            item, pos = _decode_item(data, pos, depth + 1)
            items.append(item)
        return items, pos
    mapping: dict[Any, Any] = {}
    for _ in range(argument):
        key, pos = _decode_item(data, pos, depth + 1)
        if isinstance(key, bool) or not isinstance(key, (int, str)):
            raise CborError("CBOR map keys must be integers or text")
        if key in mapping:
            raise CborError(f"duplicate CBOR map key {key!r}")
        mapping[key], pos = _decode_item(data, pos, depth + 1)
    return mapping, pos


def decode(data: bytes) -> Any:
    """Decode exactly one CBOR item occupying all of *data*."""
    value, pos = _decode_item(data, 0, 0)
    if pos != len(data):
        raise CborError("trailing bytes after the CBOR item")
    return value
