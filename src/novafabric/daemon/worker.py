"""Post-fork capture worker.

``run_worker`` MUST be called only in a forked child: it rebinds stdio onto the
caller's passed fds, creates a fresh process group, and may signal that group on
cancellation. It takes on the caller's working directory, environment, umask and
signal dispositions, then runs ``nova capture --no-daemon``, so the capsule, its
file modes, the messages and the exit status are those of a direct capture. A run
it cannot make so is refused before the workload starts.
"""

from __future__ import annotations

import os
import select
import signal
import socket
import sys
import threading
import time
from typing import Any

from novafabric.capture._finalise_guard import EXIT_STATUS_ATTR, finalisation_started
from novafabric.daemon.client import has_project_masking_config
from novafabric.daemon.protocol import read_frame, recv_fds, write_frame
from novafabric.runners._local import INTERRUPT_GRACE_S

#: How long a cancelled worker gets before its whole group is SIGKILLed. The
#: SIGTERM reaches the orchestrator, whose local runner forwards it to the
#: workload's own session and SIGKILLs that after ``INTERRUPT_GRACE_S``; this must
#: be longer, or a workload that ignores SIGTERM outlives the worker that was
#: supervising it (review capture-runners-03).
_GRACE_KILL_S = INTERRUPT_GRACE_S + 5.0

#: How long a ready worker waits for the client's stdio and ``start``, which follow at once.
START_TIMEOUT_S = 30.0


def _await_start(conn: socket.socket) -> list[int] | None:
    """Say ``ready``; return the caller's stdin/stdout/stderr once ``start`` follows.

    ``None`` means the workload must not run: a client that stopped waiting (a stalled
    daemon) has closed the connection and runs the command itself, so running it here
    would run it twice.
    """
    fds: list[int] = []
    try:
        conn.settimeout(START_TIMEOUT_S)
        write_frame(conn, {"event": "ready"})
        fds = recv_fds(conn, 3)
        if len(fds) == 3:
            msg = read_frame(conn)
            conn.settimeout(None)
            if isinstance(msg, dict) and msg.get("op") == "start":
                return fds
    except (OSError, ValueError, RecursionError):
        pass
    for fd in fds:
        os.close(fd)
    return None


def _adopt_signals(ignored: object) -> None:
    """Give the run the caller's signal dispositions, not the daemon's.

    A daemon started in the background ignores SIGINT. A worker that kept that could
    not be interrupted, and handed the same to the workload.
    """
    numbers = {n for n in ignored if isinstance(n, int)} if isinstance(ignored, list) else set()
    for name in ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM"):
        sig = getattr(signal, name)
        default = signal.default_int_handler if sig == signal.SIGINT else signal.SIG_DFL
        signal.signal(sig, signal.SIG_IGN if sig in numbers else default)


def _deliverable(signum: int) -> int:
    """*signum*, or one the worker does not ignore: a cancel must still reach the run."""
    for candidate in (signum, signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        if signal.getsignal(candidate) is not signal.SIG_IGN:
            return int(candidate)
    return signum


def _apply_env(env: dict[str, str]) -> None:
    os.environ.clear()
    os.environ.update(env)


def _requested_signal(msg: object) -> int:
    """The signal a control frame asks for: SIGINT or SIGTERM, nothing else.

    Anything else (another number, not a number, not an object) is a SIGTERM, so
    that a bad frame still cancels the run and cannot end the watcher.
    """
    if isinstance(msg, dict) and msg.get("op") == "signal":
        if msg.get("signum") == signal.SIGINT:
            return int(signal.SIGINT)
    return int(signal.SIGTERM)


def _is_signal_request(msg: object) -> bool:
    return isinstance(msg, dict) and msg.get("op") == "signal"


def _start_cancel_watcher(
    conn: socket.socket, done: threading.Event, finalising: threading.Event | None = None
) -> threading.Thread:
    """Watch the control socket. On an inbound ``{op:"signal"}`` frame or a
    client disconnect (EOF) — and only while the run is still active — signal
    this worker's process group, and SIGKILL it after :data:`_GRACE_KILL_S`.
    Never fires once ``done`` is set, so a cleanly finished run is untouched.

    Once *finalising* is set the delay kills nothing: a SIGKILL during the secret
    scan would leave the recorded streams unredacted. Only a second signal frame
    ends the worker then."""
    finalising = finalising or threading.Event()

    def _watch() -> None:
        deadline: float | None = None  # set by the first request
        connected = True
        while not done.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                if not finalising.is_set():
                    break
                if not connected:
                    return
            try:
                ready, _, _ = select.select([conn] if connected else [], [], [], 0.2)
            except OSError:
                return
            if not ready:
                continue
            try:
                msg = read_frame(conn)
            except (OSError, ValueError, RecursionError):
                msg = None
            if done.is_set():
                return
            connected = msg is not None
            if deadline is None:
                try:
                    os.killpg(os.getpgrp(), _deliverable(_requested_signal(msg)))
                except OSError:
                    return
                deadline = time.monotonic() + _GRACE_KILL_S
            elif finalising.is_set() and _is_signal_request(msg):
                break
        if done.is_set():
            return
        try:
            os.killpg(os.getpgrp(), signal.SIGKILL)
        except OSError:
            pass

    thread = threading.Thread(target=_watch, daemon=True)
    thread.start()
    return thread


def _adopt_stdio(fds: list[int]) -> None:
    """Make the caller's descriptors this process's stdin, stdout and stderr."""
    for target, src in zip((0, 1, 2), fds, strict=True):
        os.dup2(src, target)
    for src in fds:
        if src not in (0, 1, 2):
            os.close(src)
    # New text streams: the daemon's were set up, and buffered, for its own files.
    sys.stdout, sys.stderr = (
        open(fd, "w", buffering=1, encoding="utf-8", errors="backslashreplace", closefd=False)
        for fd in (1, 2)
    )


def _flush_output() -> None:
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):  # the caller's end is closed
            pass


def _refusal(request: dict[str, Any]) -> str | None:
    """Why this worker cannot run the request as a direct capture would, or ``None``."""
    # The worker runs no maskers; the client runs such a run itself (ADR-0135).
    if has_project_masking_config():
        return "project-masking-config"
    umask = request.get("umask")
    if type(umask) is not int or not 0 <= umask <= 0o777:
        return "bad-request"
    # Files would belong to the daemon's groups, whose members could then read them.
    if request.get("gid") != os.getegid() or request.get("groups") != sorted(os.getgroups()):
        return "different-groups"
    return None


def _run_capture(command: list[str]) -> int:
    """``nova capture --no-daemon`` on *command*, in this process; return its exit status.

    The command line itself, so that the result, the warnings and the error messages
    are those of a direct capture.
    """
    from rich.console import Console  # noqa: PLC0415

    from novafabric.cli import capture as capture_cli  # noqa: PLC0415
    from novafabric.cli.main import app  # noqa: PLC0415

    # The module's console was made for the daemon's terminal and environment.
    capture_cli.console = Console(emoji=False)
    try:
        app.only("capture")(["capture", "--no-daemon", "--", *command], prog_name="nova")
    except BaseException as exc:
        return _exit_status(exc)
    return 0


def run_worker(conn: socket.socket, request: dict[str, Any]) -> int:  # pragma: no cover
    """Execute one capture run; return its exit code. Forked-child only.

    Not coverage-instrumented because it runs only inside a forked child (it
    rebinds stdio, ``setpgrp``s, and may ``killpg`` its group) — it is exercised
    for real via a fork in ``tests/daemon/test_worker_integration.py`` and the
    end-to-end ``tests/daemon/test_fidelity_e2e.py``.
    """
    command = list(request["argv"])
    cwd = request.get("cwd") or os.getcwd()
    env = request.get("env")
    if env is None:  # an empty environment is the caller's, and stays empty
        env = dict(os.environ)

    _apply_env(env)
    _adopt_signals(request.get("ignored_signals"))
    try:
        os.chdir(cwd)
        refusal = _refusal(request)
    except OSError:
        refusal = "working-directory-unavailable"  # its masking config is unknown
    if refusal is not None:
        # Refused before the workload starts: the client falls back to
        # `nova capture --no-daemon`, as for any other refusal.
        write_frame(conn, {"event": "error", "reason": refusal})
        return 1
    os.umask(request["umask"])  # before the first file of the run
    fds = _await_start(conn)
    if fds is None:
        return 1
    _adopt_stdio(fds)
    os.setpgrp()  # isolate the workload's process group for clean cancellation

    done = threading.Event()
    _start_cancel_watcher(conn, done, finalisation_started)
    try:
        code = _run_capture(command)
    finally:
        done.set()

    _flush_output()  # all of it before the client, told the status, exits
    try:
        write_frame(conn, {"event": "exit", "code": code})
    except OSError:  # the client has gone
        pass
    return code


def _exit_status(exc: BaseException) -> int:
    """The status a direct ``nova capture`` would exit with for *exc*, said on stderr."""
    if isinstance(exc, KeyboardInterrupt):
        return 130
    if isinstance(exc, SystemExit):
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    # The type only: the message of an unexpected error may quote run content.
    print(f"[novafabric] ✗ nova capture stopped: {type(exc).__name__}", file=sys.stderr, flush=True)
    return int(getattr(exc, EXIT_STATUS_ATTR, 0)) or 1
