"""Thin capture-daemon client.

STDLIB ONLY — importing this module must not pull in the ``novafabric`` package
(that would re-introduce the ~3 s cold-start this daemon exists to avoid). It
carries its own copies of the frame helpers. Console-script entry point:
``novacap``.

A directory with a ``.novafabric/masking.yaml`` is never sent to the daemon: the
client runs it through ``nova capture --no-daemon``, which applies the maskers
(ADR-0135).

Never-block contract (ADR-0092): whenever the daemon cannot take a run — no
socket, unreachable, or it *refuses* the run (``busy``, ``bad-op``,
``uid-denied``) — the client runs the workload directly via
``nova capture --no-daemon``. A refusal always arrives before the daemon forks a
worker, so the fallback can never start a second copy of the workload. A daemon
that disappears *after* accepting a run is reported as a failure (exit 1) and the
workload is not re-run, because it may already have side effects.

The client checks who it is talking to before it sends anything: the request
carries the caller's whole environment and its stdin/stdout/stderr. A socket
served by another user's process (a shared ``NOVAFABRIC_HOME``, a
``NOVAFABRIC_CAPTURE_SOCKET`` in a shared directory) — or one whose owner cannot
be read — gets nothing, and the run goes direct as for a refusal.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import struct
import sys
from typing import Any

PROTO_VERSION = 1
_HEADER = struct.Struct(">I")
_UCRED = struct.Struct("iII")  # pid, uid, gid (Linux ``struct ucred``)
_TIMEVAL = struct.Struct("ll")  # seconds, microseconds
#: Longest wait, in seconds, for the daemon to take the connection or part of a request.
SOCKET_TIMEOUT_S = 10.0


class DaemonRefused(Exception):
    """The daemon declined the run before forking a worker (workload not started)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def resolve_socket_path() -> str:
    env = os.environ.get("NOVAFABRIC_CAPTURE_SOCKET")
    if env:
        return env
    home = os.environ.get("NOVAFABRIC_HOME") or os.path.join(
        os.path.expanduser("~"), ".novafabric"
    )
    return os.path.join(home, "run", "capture.sock")


def has_project_masking_config() -> bool:
    """Whether this directory has the masking config ``nova capture`` would read.

    The daemon's workers run no maskers, so such a run goes to ``nova capture``.
    Only "no such entry" is absent. A link that leads nowhere, a directory or a
    failed lookup counts as present: ``nova capture`` then stops the run, rather
    than it going out unmasked (the rule of ``masking/_project.py``, repeated here
    so that this client stays stdlib-only).
    """
    try:
        for entry in (".novafabric", os.path.join(".novafabric", "masking.yaml")):
            try:
                os.lstat(entry)
            except (FileNotFoundError, NotADirectoryError):
                return False
            os.stat(entry)
    except OSError:
        return True
    return True


def build_fallback_argv(command: list[str]) -> list[str]:
    """Direct-spawn argv used when no daemon is reachable. ``--no-daemon``
    prevents `nova capture` from bouncing back to this client (no loop)."""
    return ["nova", "capture", "--no-daemon", *command]


def connect(path: str) -> socket.socket:
    """A connection to the daemon socket at *path*.

    A listener that has stopped accepting holds ``connect`` for ever once its queue is
    full. ``SO_SNDTIMEO`` limits that wait and every send, but no read: a workload may
    take as long as it needs. (``settimeout`` would make a full queue fail at once, so
    a daemon that is only busy would be passed over.)

    Raises:
        BlockingIOError: a listener is there and took no connection in the time allowed.
        OSError: nothing listens there.
    """
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        seconds = int(SOCKET_TIMEOUT_S)
        limit = _TIMEVAL.pack(seconds, int((SOCKET_TIMEOUT_S - seconds) * 1_000_000))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, limit)
        sock.connect(path)
    except BaseException:
        sock.close()
        raise
    return sock


def try_connect() -> socket.socket | None:
    path = resolve_socket_path()
    if not os.path.exists(path):
        return None
    try:
        return connect(path)
    except OSError:
        return None


def peer_uid(sock: socket.socket) -> int | None:
    """UID of the process serving *sock* (``SO_PEERCRED``), or ``None`` if unknown.

    On a connected ``AF_UNIX`` socket the kernel reports the credentials of the
    process that called ``listen()`` — the daemon itself, not whoever owns the
    socket file. ``None`` when the platform has no ``SO_PEERCRED`` or the query
    fails; the caller treats that as "not verified", never as "ours".
    """
    option = getattr(socket, "SO_PEERCRED", None)
    if option is None:
        return None
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, option, _UCRED.size)
        _pid, uid, _gid = _UCRED.unpack(raw)
    except (OSError, struct.error):
        return None
    return int(uid)


def _foreign_daemon_message(owner: int | None) -> str:
    who = "an unknown user" if owner is None else f"uid {owner}"
    return (
        f"the capture daemon socket {resolve_socket_path()} is served by {who}, "
        f"not by you (uid {os.getuid()}); sending it nothing and running the "
        "workload directly via `nova capture --no-daemon`. Check "
        "NOVAFABRIC_CAPTURE_SOCKET / NOVAFABRIC_HOME"
    )


def _write_frame(sock: socket.socket, obj: dict[str, Any]) -> None:
    body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    sock.sendall(_HEADER.pack(len(body)) + body)


def _read_frame(sock: socket.socket) -> dict[str, Any] | None:
    def _recv(n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    header = _recv(_HEADER.size)
    if header is None:
        return None
    (length,) = _HEADER.unpack(header)
    body = _recv(length)
    if body is None:
        return None
    result: dict[str, Any] = json.loads(body.decode("utf-8"))
    return result


def _warn(message: str) -> None:
    try:
        sys.stderr.write(f"novacap: {message}\n")
        sys.stderr.flush()
    except (OSError, ValueError):  # pragma: no cover - stderr closed
        pass


def _refusal_message(reason: str) -> str:
    message = (
        f"capture daemon refused the run ({reason}); "
        "running it directly via `nova capture --no-daemon`"
    )
    if reason == "uid-denied":
        message += (
            f". The socket {resolve_socket_path()} belongs to another user — "
            "check NOVAFABRIC_CAPTURE_SOCKET / NOVAFABRIC_HOME"
        )
    return message


def _send_request(sock: socket.socket, command: list[str]) -> None:
    request = {
        "op": "capture",
        "proto": PROTO_VERSION,
        "argv": command,
        "cwd": os.getcwd(),
        "env": dict(os.environ),
    }
    _write_frame(sock, request)
    socket.send_fds(sock, [b"\x00"], [0, 1, 2])  # stdin/stdout/stderr


def _await_exit(sock: socket.socket) -> int:
    """Read frames until the run ends and return its exit code.

    Raises :class:`DaemonRefused` when the daemon declined the run. Returns 1
    (and never re-runs) when the daemon goes away after accepting it.
    """

    def _forward(signum: int, _frame: object) -> None:
        try:
            _write_frame(sock, {"op": "signal", "signum": signum})
        except OSError:
            pass

    previous = {
        signal.SIGINT: signal.signal(signal.SIGINT, _forward),
        signal.SIGTERM: signal.signal(signal.SIGTERM, _forward),
    }
    try:
        while True:
            try:
                msg = _read_frame(sock)
            except (OSError, ValueError) as exc:
                _warn(f"lost the capture daemon mid-run ({exc}); not re-running the workload")
                return 1
            if msg is None:
                _warn("capture daemon closed the connection mid-run; not re-running the workload")
                return 1
            if msg.get("event") == "error":
                raise DaemonRefused(str(msg.get("reason") or "unspecified"))
            if msg.get("event") == "exit":
                return int(msg.get("code", 1))
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _run_via_daemon(sock: socket.socket, command: list[str]) -> int:
    _send_request(sock, command)
    return _await_exit(sock)


def _close_quietly(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:  # pragma: no cover
        pass


def main(argv: list[str] | None = None) -> int:
    command = list(sys.argv[1:] if argv is None else argv)
    if not command:
        sys.stderr.write("novacap: usage: novacap <command> [args...]\n")
        return 2
    if has_project_masking_config():
        os.execvp("nova", build_fallback_argv(command))
    sock = try_connect()
    if sock is None:
        os.execvp("nova", build_fallback_argv(command))  # pragma: no cover
    owner = peer_uid(sock)
    if owner != os.getuid():
        # Checked before the first byte: the request carries the environment
        # (tokens, keys) and this terminal's stdio descriptors.
        _warn(_foreign_daemon_message(owner))
        _close_quietly(sock)
        os.execvp("nova", build_fallback_argv(command))
    try:
        _send_request(sock, command)
    except (OSError, ValueError):  # pragma: no cover - request never delivered
        _close_quietly(sock)
        os.execvp("nova", build_fallback_argv(command))
    try:
        return _await_exit(sock)
    except DaemonRefused as refused:
        _warn(_refusal_message(refused.reason))
        _close_quietly(sock)
        os.execvp("nova", build_fallback_argv(command))
    raise AssertionError("unreachable: os.execvp never returns")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
