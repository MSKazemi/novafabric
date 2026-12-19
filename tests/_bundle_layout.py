"""Ways to give a bundle archive a second reading; shared by both verifiers' tests."""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from collections.abc import Callable

_OUTSIDE = "bundle has bytes outside its listed members"
_COMMENT = "bundle has a ZIP comment"
_DISAGREE = "bundle ZIP headers disagree"
# offset in the header in front of the data: what is stated there
_LOCAL_FIELDS = {
    "version": 4, "flags": 6, "method": 8, "time": 10, "date": 12, "crc": 14,
    "compressed-size": 18, "size": 22,
}


def _end(data: bytes) -> int:
    return data.rfind(b"PK\x05\x06")


def _directory(data: bytes) -> int:
    return int(struct.unpack("<I", data[_end(data) + 16 : _end(data) + 20])[0])


def _entry(name: bytes, body: bytes) -> bytes:
    """A stored member header and data that no directory lists."""
    return (
        struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04", 20, 0, 0, 0, 0x21, zlib.crc32(body), len(body), len(body), len(name), 0,
        )
        + name
        + body
    )


def _insert(data: bytes, at: int, extra: bytes) -> bytes:
    """*extra* at offset *at*, with every later offset the directory states moved along."""
    out = bytearray(data[:at] + extra + data[at:])
    end = _end(data)
    p = _directory(data)
    while data[p : p + 4] == b"PK\x01\x02":
        offset = struct.unpack("<I", data[p + 42 : p + 46])[0]
        if offset >= at:
            moved = p + len(extra) if p >= at else p
            out[moved + 42 : moved + 46] = struct.pack("<I", offset + len(extra))
        p += 46 + sum(struct.unpack("<HHH", data[p + 28 : p + 34]))
    if _directory(data) >= at:
        moved = end + len(extra)
        out[moved + 16 : moved + 20] = struct.pack("<I", _directory(data) + len(extra))
    return bytes(out)


def _second_member(data: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return sorted(i.header_offset for i in zf.infolist())[1]


def _commented(data: bytes) -> bytes:
    return data[: _end(data) + 20] + struct.pack("<H", 4) + b"note"


_ADDED: dict[str, tuple[Callable[[bytes], bytes], str]] = {
    "entry-at-the-front": (lambda d: _entry(b"x", b"other") + d, _OUTSIDE),
    "entry-before-the-directory": (
        lambda d: _insert(d, _directory(d), _entry(b"x", b"other")), _OUTSIDE,
    ),
    "bytes-between-members": (lambda d: _insert(d, _second_member(d), b"other"), _OUTSIDE),
    "bytes-at-the-front": (lambda d: _insert(d, 0, b"other"), _OUTSIDE),
    "bytes-at-the-end": (lambda d: d + b"other", _OUTSIDE),
    "archive-comment": (_commented, _COMMENT),
}
