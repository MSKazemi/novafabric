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
_NOT_A_FILE = "bundle marks a member as something other than a regular file"
_SPECIAL_MODE = "bundle gives a member a setuid, setgid or sticky mode"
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


# the fields of the end record, in order, and the value that says "see the ZIP64 record"
_END_FIELDS = {
    "disk": 0xFFFF, "directory-disk": 0xFFFF, "entries-on-disk": 0xFFFF, "entries": 0xFFFF,
    "directory-size": 0xFFFFFFFF, "directory-offset": 0xFFFFFFFF,
}


def _zip64(data: bytes, *, saturate: bool = True, wrong: str | None = None) -> bytes:
    """*data* with its index closed by ZIP64 records.

    The end record defers to them (*saturate*) or repeats their values; the field named
    *wrong* does neither.
    """
    at = _end(data)
    values = list(struct.unpack("<4sHHHHIIH", data[at:])[1:-1])
    record = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, *values)
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, at, 1)
    stated = list(_END_FIELDS.values()) if saturate else list(values)
    if wrong is not None:
        index = list(_END_FIELDS).index(wrong)
        stated[index] = values[index] + 1
    end = struct.pack("<4sHHHHIIH", b"PK\x05\x06", *stated, 0)
    return data[:at] + record + locator + end


def _marked_as(data: bytes, kind: int) -> bytes:
    """*data* with the first index entry giving its member the Unix file type *kind*.

    One byte: the type is in the top four bits of the external attributes.
    """
    at = _directory(data) + 41
    return data[:at] + bytes([data[at] & 0x0F | kind >> 8]) + data[at + 1 :]


def _with_special_mode(data: bytes, bit: int) -> bytes:
    """*data* with the first index entry's Unix mode also holding *bit* (setuid, setgid, sticky).

    One byte: mode bits 8-15 are the top byte of the external attributes.
    """
    at = _directory(data) + 41
    return data[:at] + bytes([data[at] | bit >> 8]) + data[at + 1 :]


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
