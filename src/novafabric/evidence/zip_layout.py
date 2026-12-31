"""Does a bundle archive have exactly one reading?

ZIP states most member facts twice (the header in front of the data and the central
directory) and lets an archive carry bytes a given reader skips. A bundle may do neither:
every byte belongs to the header or data of a listed member, to the central directory or
to the end record, and the two statements about a member agree. Nor may the directory mark
a member as a link or another special file, or give it a setuid, setgid or sticky mode,
because extraction tools act on those marks. And a member name must be a plain relative path:
a tool that unpacks ``./a``, ``a//b`` or ``x/../a`` writes it over the member ``a``.
This is what the NovaFabric builders write; the browser verifier applies the same rules,
except that it reports a member with ZIP64 fields as not verified.
"""

from __future__ import annotations

import json
import stat
import struct
import unicodedata
import zipfile
import zlib
from typing import IO, Final

_AGAIN: Final = " (if another tool rewrote this bundle, export it again)"
OUTSIDE: Final = "bundle has bytes outside its listed members" + _AGAIN
COMMENT: Final = "bundle has a ZIP comment" + _AGAIN
DISAGREE: Final = "bundle ZIP headers disagree" + _AGAIN
METHOD: Final = "bundle uses a compression method no builder writes" + _AGAIN
NOT_A_FILE: Final = "bundle marks a member as something other than a regular file" + _AGAIN
SPECIAL_MODE: Final = "bundle gives a member a setuid, setgid or sticky mode" + _AGAIN
NAME: Final = "bundle has a member name that is not a plain relative path" + _AGAIN
_SPECIAL_BITS: Final = stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX
#: A warning, not a problem: a capsule made on Linux may hold such names.
SAME_FILE: Final = "names that can land on one file when unpacked on macOS or Windows"
OUTSIDE_ON_WINDOWS: Final = "names that can be unpacked outside the folder on Windows"
_MAX_PAIRS: Final = 5

_LOCAL: Final = struct.Struct("<4sHHHIIIIHH")
_CENTRAL_SIZE: Final = 46
_END: Final = struct.Struct("<4sHHHHIIH")
_END64: Final = struct.Struct("<4sQHHIIQQQQ")
_LOCATOR: Final = struct.Struct("<4sIQI")
# what each field of the end record states when the ZIP64 record holds the value
_DEFERRED: Final = (0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
_CHUNK: Final = 64 * 1024
_IN_ZIP64: Final = 0xFFFFFFFF  # a 32-bit field whose value is in the ZIP64 extra field


def layout_problems(zf: zipfile.ZipFile) -> list[str]:
    """One line per kind of fault in the open archive *zf*; ``[]`` when it has one reading.

    Reads each member's compressed bytes once, a chunk at a time, and never inflates past
    the size the directory declares.
    """
    handle = zf.fp
    assert handle is not None, "the archive is closed"
    found: list[str] = []
    infos = sorted(zf.infolist(), key=lambda i: i.header_offset)
    if not all(_plain_name(i.orig_filename) for i in infos):
        found.append(NAME)
    position = 0
    for info in infos:
        if info.header_offset != position:
            found.append(OUTSIDE)
            if info.header_offset < position:
                break  # shared bytes: going on would inflate them once per entry
        position = _member_end(handle, info, found)
    directory = int(zf.start_dir)
    if position != directory:
        found.append(OUTSIDE)
    _check_directory(handle, zf.infolist(), directory, found)
    return list(dict.fromkeys(found))


def name_warnings(zf: zipfile.ZipFile) -> list[str]:
    """Names that an unpacking tool on macOS or Windows can take for something else.

    Pairs that differ only in letter case, Unicode form, a trailing dot or space, or ``\\``
    for ``/`` can land on one file, so the later member replaces the earlier. A ``\\`` can
    also lead out of the folder. The browser verifier gives the same lines.
    """
    seen: dict[str, str] = {}
    pairs: list[str] = []
    outside: list[str] = []
    for info in zf.infolist():
        name = info.orig_filename
        parts = name.replace("\\", "/").split("/")
        # A plain relative path can only name ``..`` or a root through a backslash.
        if _plain_name(name) and (".." in parts or name.startswith("\\")):
            outside.append(f"{OUTSIDE_ON_WINDOWS}: {json.dumps(name, ensure_ascii=False)}")
        folded = (
            unicodedata.normalize("NFC", p).upper().lower().rstrip(". ")
            for p in parts
            if p not in ("", ".", "..")
        )
        first = seen.setdefault("/".join(folded), name)
        if first != name:
            pair = " and ".join(json.dumps(n, ensure_ascii=False) for n in (first, name))
            pairs.append(f"{SAME_FILE}: {pair}")
    return [*_cut(pairs, SAME_FILE, "pair"), *_cut(outside, OUTSIDE_ON_WINDOWS, "name")]


def _cut(found: list[str], kind: str, noun: str) -> list[str]:
    """The first lines of *found*, and how many more there are."""
    if len(found) <= _MAX_PAIRS:
        return found
    return [*found[:_MAX_PAIRS], f"{kind}: {len(found) - _MAX_PAIRS} more {noun}(s)"]


def _plain_name(name: str) -> bool:
    """Whether *name* names one place: relative, no empty, ``.`` or ``..`` part, no NUL."""
    return "\0" not in name and all(
        part not in ("", ".", "..") for part in name.removesuffix("/").split("/")
    )


def _dos_stamp(info: zipfile.ZipInfo) -> int:
    """The directory's modification time and date, packed as a header states them."""
    year, month, day, hour, minute, second = info.date_time
    date = (year - 1980) << 9 | month << 5 | day
    return date << 16 | hour << 11 | minute << 5 | second // 2


def _past_limit(value: int) -> bool:
    return value > zipfile.ZIP64_LIMIT


def _zip64_field(*values: int) -> bytes:
    """The ZIP64 extra field holding *values*; empty when there are none."""
    if not values:
        return b""
    return struct.pack(f"<HH{len(values)}Q", 1, 8 * len(values), *values)


def _header_zip64(info: zipfile.ZipInfo) -> bytes:
    """The extra field ``zipfile`` writes in front of the data of this member."""
    # ``ZipFile.open(..., "w")`` decides before compressing, with this margin
    if info.file_size * 1.05 <= zipfile.ZIP64_LIMIT:
        return b""
    return _zip64_field(info.file_size, info.compress_size)


def _directory_zip64(info: zipfile.ZipInfo) -> tuple[bytes, tuple[int, int, int]]:
    """What ``zipfile`` writes in the directory for this member.

    The extra field, then the compressed size, size and header offset fields.
    """
    sizes = info.compress_size, info.file_size
    values: list[int] = []
    if _past_limit(max(sizes)):
        values += [info.file_size, info.compress_size]
        sizes = _IN_ZIP64, _IN_ZIP64
    offset = info.header_offset
    if _past_limit(offset):
        values.append(offset)
        offset = _IN_ZIP64
    return _zip64_field(*values), (*sizes, offset)


def _member_end(handle: IO[bytes], info: zipfile.ZipInfo, found: list[str]) -> int:
    """Check one member against its own header; return the offset after its data."""
    handle.seek(info.header_offset)
    head = handle.read(_LOCAL.size)
    if len(head) < _LOCAL.size or head[:4] != b"PK\x03\x04":
        found.append(DISAGREE)
        return info.header_offset
    _, version, flags, method, stamp, crc, csize, size, name_len, extra_len = _LOCAL.unpack(head)
    name = handle.read(name_len)
    extra = handle.read(extra_len)
    encoding = "utf-8" if info.flag_bits & 0x800 else "cp437"
    listed_version = info.extract_version | info.reserved << 8
    sizes = info.compress_size, info.file_size
    if extra or info.extra:  # only the ZIP64 fields ``zipfile`` itself writes
        if (extra, info.extra) != (_header_zip64(info), _directory_zip64(info)[0]):
            found.append(OUTSIDE)
        elif listed_version != zipfile.ZIP64_VERSION:
            found.append(DISAGREE)
        elif extra:
            sizes = _IN_ZIP64, _IN_ZIP64
        else:  # only the directory needs ZIP64, so the header was not raised to its version
            listed_version = zipfile.DEFAULT_VERSION
    stated = (version, flags, method, stamp, crc, csize, size, name)
    listed = (
        listed_version, info.flag_bits, info.compress_type, _dos_stamp(info), info.CRC,
        *sizes, info.orig_filename.encode(encoding, "replace"),
    )
    if stated != listed:
        found.append(DISAGREE)
    if info.comment:
        found.append(COMMENT)
    # the Unix file type; 0 when the writer recorded none
    mode = info.external_attr >> 16
    if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
        found.append(NOT_A_FILE)
    if mode & _SPECIAL_BITS:
        found.append(SPECIAL_MODE)
    start = info.header_offset + _LOCAL.size + name_len + extra_len
    if not info.flag_bits & 0x1:  # an encrypted member is already unreadable
        handle.seek(start)
        _check_stream(handle, info, found)
    return int(start) + info.compress_size


def _check_stream(handle: IO[bytes], info: zipfile.ZipInfo, found: list[str]) -> None:
    """The compressed bytes are one whole stream of the declared size and nothing else."""
    if info.compress_type == zipfile.ZIP_STORED:
        if info.compress_size != info.file_size:
            found.append(OUTSIDE)
        return
    if info.compress_type != zipfile.ZIP_DEFLATED:
        found.append(METHOD)
        return
    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
    remaining, produced = info.compress_size, 0
    try:
        while remaining and not inflater.eof:
            chunk = handle.read(min(_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            while chunk and not inflater.eof and produced <= info.file_size:
                produced += len(inflater.decompress(chunk, _CHUNK))
                chunk = inflater.unconsumed_tail
            if produced > info.file_size:
                break
    except zlib.error:
        return  # a damaged stream fails the digest check
    if not inflater.eof or remaining or inflater.unused_data or produced != info.file_size:
        found.append(OUTSIDE)


def _check_directory(
    handle: IO[bytes], infos: list[zipfile.ZipInfo], directory: int, found: list[str]
) -> None:
    """The central directory and the end record fill the rest of the file exactly."""
    total = handle.seek(0, 2)
    end = total - _END.size
    handle.seek(max(end, 0))
    tail = handle.read(_END.size)
    if end < 0 or tail[:4] != b"PK\x05\x06" or tail[-2:] != b"\0\0":
        found.append(COMMENT if _has_comment(handle, total) else OUTSIDE)
        return
    stated = _END.unpack(tail)[1:-1]
    values = stated
    handle.seek(max(end - _LOCATOR.size, 0))
    locator = handle.read(_LOCATOR.size)
    if end >= _LOCATOR.size and locator[:4] == b"PK\x06\x07":  # ZIP64
        end -= _LOCATOR.size + _END64.size
        handle.seek(max(end, 0))
        record = handle.read(_END64.size)
        if end < 0 or record[:4] != b"PK\x06\x06" or _LOCATOR.unpack(locator)[2] != end:
            found.append(OUTSIDE)
            return
        values = _END64.unpack(record)[4:]
        if any(s not in (d, v) for s, d, v in zip(stated, _DEFERRED, values, strict=True)):
            found.append(DISAGREE)
    disk, start_disk, here, count, size, offset = values
    if disk or start_disk or here != len(infos) or count != len(infos):
        found.append(DISAGREE)
    if offset != directory or directory + size != end:
        found.append(OUTSIDE)
        return
    position = directory
    for info in infos:  # in directory order
        handle.seek(position)
        record = handle.read(_CENTRAL_SIZE)
        if len(record) < _CENTRAL_SIZE or record[:4] != b"PK\x01\x02":
            break
        if info.extra:
            fields = struct.unpack("<II", record[20:28]) + struct.unpack("<I", record[42:46])
            if fields != _directory_zip64(info)[1]:
                found.append(DISAGREE)
        position += _CENTRAL_SIZE + sum(struct.unpack("<HHH", record[28:34]))
    if position != end:
        found.append(OUTSIDE)


def _has_comment(handle: IO[bytes], total: int) -> bool:
    """Whether the file ends in an end record followed by exactly the comment it declares."""
    handle.seek(max(total - _END.size - 0xFFFF, 0))
    tail = handle.read()
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < _END.size:
        return False
    length = int.from_bytes(tail[at + 20 : at + 22], "little")
    return bool(length) and len(tail) - at - _END.size == length
