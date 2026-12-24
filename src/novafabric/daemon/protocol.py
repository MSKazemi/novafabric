"""Wire protocol for the capture daemon.

Length-prefixed JSON frames plus SCM_RIGHTS file-descriptor passing. Stdlib
only. Used by the server and worker; the thin client (``client.py``) carries its
own stdlib copies of the frame helpers so that importing it never pulls in the
``novafabric`` package.
"""

from __future__ import annotations

import json
import socket
import struct
from typing import Any

from novafabric._decode_error import decode_utf8
from novafabric.daemon import PROTO_VERSION

__all__ = [
    "MAX_FRAME_BYTES",
    "PROTO_VERSION",
    "ProtocolError",
    "write_frame",
    "read_frame",
    "send_fds",
    "recv_fds",
]

_HEADER = struct.Struct(">I")  # 4-byte big-endian length prefix

#: Largest frame body ``read_frame`` accepts. A capture request carries argv,
#: cwd and the caller's environment, which Linux caps far below this (argv plus
#: environment share ``ARG_MAX``, 2 MiB by default). Without a cap the 4-byte
#: header alone decided how much the daemon buffered: an HTTP probe pointed at
#: the socket starts ``GET `` (0x47455420), read as a 1.1 GiB frame.
MAX_FRAME_BYTES = 16 * 1024 * 1024


class ProtocolError(ConnectionError):
    """The peer sent something that is not a valid frame.

    Raised for an oversized length prefix, a body that is not UTF-8 JSON, or
    JSON that is not an object. A ``ConnectionError`` (so an ``OSError``) on
    purpose: after a bad frame the byte stream can no longer be trusted, so
    every caller treats it exactly like a broken connection — the server drops
    that client, and a worker's cancel watcher cancels the run as it does when
    the client disconnects, rather than dying and leaving the run uncancellable.
    """


def write_frame(sock: socket.socket, obj: dict[str, Any]) -> None:
    """Serialize ``obj`` as JSON and send it as one length-prefixed frame."""
    body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    sock.sendall(_HEADER.pack(len(body)) + body)


def _recv_exactly(sock: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_frame(sock: socket.socket) -> dict[str, Any] | None:
    """Read one frame. Returns ``None`` on clean EOF (peer closed).

    Raises :class:`ProtocolError` when the length prefix exceeds
    :data:`MAX_FRAME_BYTES` (checked before any of the body is read), or the
    body is not a UTF-8 JSON object.
    """
    header = _recv_exactly(sock, _HEADER.size)
    if header is None:
        return None
    (length,) = _HEADER.unpack(header)
    if length > MAX_FRAME_BYTES:
        raise ProtocolError(
            f"frame of {length} bytes exceeds the {MAX_FRAME_BYTES}-byte limit"
        )
    body = _recv_exactly(sock, length)
    if body is None:
        return None
    try:
        result = json.loads(decode_utf8(body))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ProtocolError(f"frame is not UTF-8 JSON: {type(exc).__name__}") from None
    if not isinstance(result, dict):
        raise ProtocolError(f"frame is JSON {type(result).__name__}, not an object")
    return result


def send_fds(sock: socket.socket, fds: list[int]) -> None:
    """Send file descriptors over a unix socket via SCM_RIGHTS.

    A single 1-byte payload carries the ancillary control message.
    """
    socket.send_fds(sock, [b"\x00"], fds)


def recv_fds(sock: socket.socket, max_fds: int) -> list[int]:
    """Receive up to ``max_fds`` descriptors; returns the list of new fds."""
    _msg, fds, _flags, _addr = socket.recv_fds(sock, 1, max_fds)
    return list(fds)
