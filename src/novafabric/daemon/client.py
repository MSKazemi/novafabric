"""Thin capture-daemon client.

STDLIB ONLY — importing this module must not pull in the ``novafabric`` package
(that would re-introduce the ~3 s cold-start this daemon exists to avoid). It
carries its own copies of the frame helpers. Console-script entry point:
``novacap``.

A directory with a ``.novafabric/masking.yaml`` is never sent to the daemon: the
client runs it through ``nova capture --no-daemon``, which applies the maskers
(ADR-0135). So does a run whose stdin, stdout or stderr is closed, decided before
a socket exists: the socket would take the free number and be passed to the
workload as that stream.

Never-block contract (ADR-0092): whenever the daemon cannot take a run — no
socket, unreachable, silent, or it *refuses* the run (``busy``, ``bad-op``,
``uid-denied``) — the client runs the workload directly via
``nova capture --no-daemon``.

A run starts in two steps, so that this can never start a second copy of the
workload: the worker answers ``ready``, the client then sends its
stdin/stdout/stderr and ``start``, and the worker runs nothing before that. A
client that gives up earlier runs the command itself, and the daemon, even one
that wakes up later, finds the connection closed. A daemon that disappears *after*
``start`` is reported as a failure (exit 1) and the workload is not re-run, because
it may already have side effects.

The descriptors are not part of the request: a daemon that is not answering would
keep them in its socket queue, and whoever reads the caller's pipe would wait for
an end of file until that daemon woke up or died.

The client checks who it is talking to before it sends anything: the request
carries the caller's whole environment, and its stdin/stdout/stderr follow. A socket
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
import time
from typing import Any

PROTO_VERSION = 2
#: Same value as ``novafabric.daemon.CAPTURE_OP`` (this module stays stdlib-only).
CAPTURE_OP = "capture-2"
_HEADER = struct.Struct(">I")
_UCRED = struct.Struct("iII")  # pid, uid, gid (Linux ``struct ucred``)
_TIMEVAL = struct.Struct("ll")  # seconds, microseconds
#: Longest wait, in seconds, for the daemon to take the connection or part of a request.
SOCKET_TIMEOUT_S = 10.0
#: Longest wait, in seconds, for the daemon to say that it can run a request.
READY_TIMEOUT_S = 10.0
_NO_ANSWER = "no-answer"
#: Signals whose "ignored" state a run takes from its caller, as a direct capture does.
_CALLER_SIGNALS = tuple(
    sig
    for name in ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM")
    if (sig := getattr(signal, name, None)) is not None
)


class DaemonRefused(Exception):
    """The daemon will not or did not take the run; the workload has not started."""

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


def _stdio_is_open() -> bool:
    """Whether descriptors 0, 1 and 2 are all open."""
    try:
        for fd in (0, 1, 2):
            os.fstat(fd)
    except OSError:
        return False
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


def answers(path: str) -> bool:
    """Whether a daemon at *path* answers; False when nothing listens there.

    A connection alone proves little: a stopped process still has a socket that
    takes connections.

    Raises:
        BlockingIOError: something listens there and did not answer in
            :data:`SOCKET_TIMEOUT_S`.
    """
    try:
        sock = connect(path)
    except BlockingIOError:
        raise
    except OSError:
        return False
    with sock:
        try:
            sock.settimeout(SOCKET_TIMEOUT_S)
            _write_frame(sock, {"op": "ping"})
            reply = _read_frame(sock)
        except (OSError, ValueError) as exc:
            raise BlockingIOError(f"no answer from {path}") from exc
    if reply is None:
        raise BlockingIOError(f"no answer from {path}")
    return True  # any answer: a daemon that does not know `ping` refuses it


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
    if reason == _NO_ANSWER:
        return (
            f"capture daemon did not answer in {READY_TIMEOUT_S:g} seconds; "
            "running the workload directly via `nova capture --no-daemon`"
        )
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


def _umask() -> int:
    mask = os.umask(0o077)  # setting it is the only way to read it
    os.umask(mask)
    return mask


def _ignored_signals() -> list[int]:
    return [int(sig) for sig in _CALLER_SIGNALS if signal.getsignal(sig) == signal.SIG_IGN]


def _send_request(sock: socket.socket, command: list[str]) -> None:
    request = {
        "op": CAPTURE_OP,
        "proto": PROTO_VERSION,
        "argv": command,
        "cwd": os.getcwd(),
        "env": dict(os.environ),
        "umask": _umask(),
        "gid": os.getegid(),
        "groups": sorted(os.getgroups()),
        "ignored_signals": _ignored_signals(),
    }
    _write_frame(sock, request)


def _request_run(sock: socket.socket, command: list[str]) -> None:
    """Send the request and wait for the worker's ``ready``, within one time limit.

    Raises :class:`DaemonRefused` when the time passes or the daemon will not run it.
    """
    deadline = time.monotonic() + READY_TIMEOUT_S
    try:
        # With a timeout, `sendall` limits the whole send, however large the environment.
        sock.settimeout(READY_TIMEOUT_S)
        _send_request(sock, command)
    except TimeoutError:
        raise DaemonRefused(_NO_ANSWER) from None
    _await_ready(sock, deadline)


def _await_ready(sock: socket.socket, deadline: float) -> None:
    """Wait until *deadline* for the worker to say that it can run the request.

    Nothing has run yet, so every other outcome raises :class:`DaemonRefused` and the
    caller may run the workload itself. SIGINT and SIGTERM act as usual here: a
    client that ends closes the connection, and the worker then runs nothing.
    """
    try:
        sock.settimeout(max(deadline - time.monotonic(), 0.1))
        msg = _read_frame(sock)
        sock.settimeout(None)
    except TimeoutError:
        raise DaemonRefused(_NO_ANSWER) from None
    except (OSError, ValueError) as exc:
        raise DaemonRefused(f"connection lost: {exc}") from None
    if msg is None:
        raise DaemonRefused("connection closed")
    if msg.get("event") != "ready":
        raise DaemonRefused(str(msg.get("reason") or "unspecified"))


def _await_exit(sock: socket.socket) -> int:
    """Give a ready worker stdin/stdout/stderr, tell it to start, wait for the exit code.

    Raises :class:`DaemonRefused` when the descriptors cannot be sent: ``start`` has
    not gone out, so nothing runs there. Returns 1 (and never re-runs)
    when the daemon goes away from ``start`` on.
    """

    def _forward(signum: int, _frame: object) -> None:
        try:
            _write_frame(sock, {"op": "signal", "signum": signum})
        except OSError:
            pass

    # An ignored signal stays ignored, as it would be in `nova capture` itself.
    forwarded = [
        sig for sig in (signal.SIGINT, signal.SIGTERM) if signal.getsignal(sig) != signal.SIG_IGN
    ]
    previous: dict[signal.Signals, Any] = {}
    try:
        # Held back until `start` is sent: a signal frame must not arrive before it.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, forwarded)
        try:
            for sig in forwarded:
                previous[sig] = signal.signal(sig, _forward)
            try:
                socket.send_fds(sock, [b"\x00"], [0, 1, 2])  # stdin/stdout/stderr
            except OSError as exc:
                raise DaemonRefused(f"cannot pass it stdin/stdout/stderr: {exc}") from None
            try:
                _write_frame(sock, {"op": "start"})
            except OSError as exc:
                _warn(f"lost the capture daemon as the run started ({exc}); not re-running it")
                return 1
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        while True:
            try:
                msg = _read_frame(sock)
            except (OSError, ValueError) as exc:
                _warn(f"lost the capture daemon mid-run ({exc}); not re-running the workload")
                return 1
            if msg is None:
                _warn("capture daemon closed the connection mid-run; not re-running the workload")
                return 1
            if msg.get("event") == "exit":
                return int(msg.get("code", 1))
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _run_via_daemon(sock: socket.socket, command: list[str]) -> int:
    _request_run(sock, command)
    return _await_exit(sock)


def _close_quietly(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:  # pragma: no cover
        pass


def main(argv: list[str] | None = None) -> int:
    command = list(sys.argv[1:] if argv is None else argv)
    # A leading `--` only ends the options. The fallback's command line reads it so;
    # the daemon takes the words as they are and would run `--` as the program.
    words = command[1:] if command[:1] == ["--"] else command
    if not words:
        sys.stderr.write("novacap: usage: novacap <command> [args...]\n")
        return 2
    if has_project_masking_config() or not _stdio_is_open():
        os.execvp("nova", build_fallback_argv(command))
    sock: socket.socket | None = None
    try:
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
            _request_run(sock, words)
        except DaemonRefused as refused:
            _warn(_refusal_message(refused.reason))
            _close_quietly(sock)
            os.execvp("nova", build_fallback_argv(command))
        except (OSError, ValueError) as exc:
            _warn(
                f"could not send the run to the capture daemon ({exc}); running the "
                "workload directly via `nova capture --no-daemon`"
            )
            _close_quietly(sock)
            os.execvp("nova", build_fallback_argv(command))
        try:
            return _await_exit(sock)
        except DaemonRefused as refused:  # raised only before `start` is sent
            _warn(_refusal_message(refused.reason))
            _close_quietly(sock)
            os.execvp("nova", build_fallback_argv(command))
    except KeyboardInterrupt:  # Ctrl-C before the run started: nothing ran
        if sock is not None:
            _close_quietly(sock)
        return 130
    raise AssertionError("unreachable: os.execvp never returns")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
