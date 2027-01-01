"""Observe the process tree of a mocked replay (ADR-0319).

**Standard library only -- this module must never import novafabric.** Its source
is also written into the replay's site directory as ``_nf_child_observer.py`` and
loaded by the generated ``sitecustomize.py`` in Python child processes whose
environment no longer carries the replay's dispatcher variables -- an MCP stdio
client, for example, starts its server with a short allowlisted environment. Such
a child runs this observer (sockets and child processes, reported, never blocked)
and serves nothing; a child that inherits the full environment loads the replay
dispatcher as before.

Pieces:

* :class:`ProcessObserver` -- a :func:`sys.addaudithook` hook on CPython's
  process-creation audit events (verified on CPython 3.12):

  * ``subprocess.Popen`` (``executable, args, cwd, env``) -- also behind
    ``subprocess.run``, ``os.popen`` and ``asyncio`` subprocesses;
  * ``os.system`` (``command``);
  * ``os.posix_spawn`` (``path, argv, env``) -- also ``os.posix_spawnp``; skipped
    when it is the spawn of the ``subprocess.Popen`` just reported (``Popen`` uses
    it when ``close_fds=False``);
  * ``os.fork`` / ``os.forkpty`` -- also behind ``os.spawn*`` and ``pty.spawn``;
  * ``os.exec`` (``path, args, env``) -- counted when the observed process itself
    becomes another program; in a fork child it only names the program the
    counted fork started.

  Only the basename of ``argv[0]`` is logged -- never arguments or environment,
  which may carry secrets. A process started through ``ctypes``/C code that
  bypasses these calls is not seen. An audit hook cannot be removed: after
  :meth:`ProcessObserver.uninstall` it stays registered and does nothing.

* :class:`SocketObserver` -- ``socket.socket.connect``/``connect_ex`` attempts (and
  their outcomes, :func:`observe_connect`) to
  IPv4/IPv6 addresses (host and port only), for the child bootstrap; the replayed
  process itself uses the dispatcher's ``NetworkObserver``.

* :class:`WriteObserver` -- the child's copy of ``capture/file_effects.py``'s
  replay write observer (ADR-0321 amendment): every open for writing, kept by
  absolute path with the same skip rules and cap, reported as
  ``file_observer_installed`` at start and ``files_written`` at interpreter exit,
  so ``replay_written_paths`` judges a child's writes like the dispatcher's -- and
  a child that dies without reporting makes them unknown. Its constants are
  duplicated (this module must not import novafabric); a test pins them equal.

* :func:`start_capture_propagation` / :func:`bootstrap_capture_child` -- the same
  for ``nova capture`` (local runner): a stripped-environment Python child records
  its opens-for-write through the capture's file-effects hand-off files.

* :func:`start_tree_observation` -- one ``observer_started`` event per observed
  process (``role``: ``root`` / ``child`` / ``fork``, with ``ppid``), the
  ``subprocess.Popen`` environment propagation (:func:`child_env`) and a fork
  hook. The engine folds these into ``child_processes_network_observed`` /
  ``child_processes_unobserved`` (``_contract.summarize``).
"""

from __future__ import annotations

import atexit
import errno
import functools
import itertools
import json
import os
import re
import shutil
import stat
import struct
import sys
import threading
import time
import urllib.parse
import weakref
from importlib.machinery import EXTENSION_SUFFIXES
from typing import IO, Any

#: Path of the replay's event log; set for every observed process.
OBSERVE_ENV = "NOVAFABRIC_REPLAY_OBSERVE_EVENTS_PATH"
#: The replay's site directory (``sitecustomize.py`` + this module's copy).
SITE_ENV = "NOVAFABRIC_REPLAY_SITE_DIR"
#: ``root`` for the process the engine started, ``child`` for its descendants.
ROLE_ENV = "NOVAFABRIC_REPLAY_OBSERVER_ROLE"
#: Present only where the full replay dispatcher activates (``_engine``).
QUEUE_ENV = "NOVAFABRIC_REPLAY_QUEUE_PATH"

#: Most ``child_process`` events one observed process writes; beyond it a single
#: ``child_process_capped`` event says the count is a lower bound.
CHILD_PROCESS_EVENT_CAP = 10_000
#: Most ``network_live`` events one observed process writes (as ``NetworkObserver``).
NETWORK_EVENT_CAP = 10_000

#: The event naming how one logged connect attempt ended. It follows the
#: attempt's ``network_live`` event, which is written *before* the call, so an
#: attempt is counted even when the process dies inside it.
CONNECT_OUTCOME_EVENT = "network_connect_outcome"
#: ``connect`` returned / ``connect_ex`` returned 0.
OUTCOME_OK = "ok"
#: A non-blocking connect was started; whether it completed is decided later and
#: not observed (``asyncio`` and ``anyio`` connect this way).
OUTCOME_IN_PROGRESS = "in_progress"
#: The socket's timeout expired (``socket.timeout`` carries no errno).
OUTCOME_TIMEOUT = "timeout"
#: Any other exception, e.g. an unusable address.
OUTCOME_ERROR = "error"
_IN_PROGRESS_ERRNOS = frozenset(
    {errno.EINPROGRESS, errno.EALREADY, errno.EWOULDBLOCK, errno.EAGAIN}
)

#: Audit events that start a process (counted).
_SPAWN_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.forkpty", "os.exec",
})

#: Audit events that start a process (counted).
_SPAWN_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.forkpty", "os.exec",
})

#: A program name safe to log: anything else is reported as ``?``.
_SAFE_NAME = re.compile(r"[A-Za-z0-9._+-]{1,64}")

# ── file writes: duplicated from capture/file_effects.py (pinned by a test) ──

#: Replay event-log events (``file_effects.REPLAY_OBSERVER_EVENT`` / ``_WRITES_EVENT``).
REPLAY_OBSERVER_EVENT = "file_observer_installed"
REPLAY_WRITES_EVENT = "files_written"
#: Distinct written paths one process keeps (``file_effects.MAX_PATHS_PER_PROCESS``).
MAX_WRITTEN_PATHS = 1024
#: Longest path kept, in characters (``file_effects.MAX_PATH_CHARS``).
MAX_PATH_CHARS = 4096
_WRITE_MODE_CHARS = frozenset("wax+")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
#: Pseudo filesystems: an open there is a device or kernel interface, not a file effect.
_PSEUDO_ROOTS = ("/dev", "/proc", "/sys")
#: Frames looked through for the code that asked for the open.
_MAX_CALLER_FRAMES = 8
#: Audit events the write observer reads (``file_effects._OBSERVED_EVENTS``).
_OBSERVED_EVENTS = frozenset({
    "open", "os.rename", "os.remove", "os.truncate", "os.link", "os.symlink",
    "sqlite3.connect", "subprocess.Popen", "os.posix_spawn", "os.system",
})
_STARTS_A_PROGRAM = frozenset({"subprocess.Popen", "os.posix_spawn", "os.system"})
#: The exclusion rules tied to the code that touched a file (``file_effects.RULE_*``).
RULE_PROBE = "stdlib_tempdir_probe"
RULE_BYTECODE = "import_bytecode_cache"
RULE_DEVICE = "kernel_or_device_interface"
#: ``file_effects.UNNAMED_FILE``.
UNNAMED_FILE = "(unnamed temporary file)"
#: Replay event log, as the dispatcher reads it; the child is told it under
#: OBSERVE_ENV when its environment lost this one.
EVENTS_ENV = "NOVAFABRIC_REPLAY_EVENTS_PATH"

#: ``depth > 0`` while this thread is inside ``subprocess.Popen.__init__``: a fork
#: there (``preexec_fn``) is Popen's own, already counted, and execs at once.
_IN_POPEN = threading.local()


#: Event-log line bookkeeping (``replay._event_log_integrity`` reads it): the per-writer
#: sequence number and the writer id of a line, and the ledger each writer keeps beside
#: the log, ``<log>.<pid>.<writer>`` + :data:`LOG_LEDGER_SUFFIX`.
LOG_SEQ_KEY = "log_seq"
LOG_WRITER_KEY = "log_writer"
LOG_LEDGER_SUFFIX = ".ledger"


def _raised_by_a_signal_handler(exc: BaseException) -> bool:
    """Did *exc* come out of a signal handler that ran while the observer did?

    Python calls a handler with the frame it interrupted. In the traceback that is the
    frame before the handler's own, and nothing the observer calls is given that one.
    """
    at = exc.__traceback__
    while at is not None and at.tb_next is not None:
        for value in at.tb_next.tb_frame.f_locals.values():
            given = value if isinstance(value, tuple) else (value,)  # ``def handler(*args)``
            if any(one is at.tb_frame for one in given):
                return True
        at = at.tb_next
    return False


def _stat(path: str, *, follow: bool) -> os.stat_result | None:
    """``None`` when nothing is there. ``os.path.isdir`` and ``lexists`` would also take
    a signal handler's ``TimeoutError`` for that."""
    try:
        return os.stat(path, follow_symlinks=follow)
    except (OSError, ValueError) as exc:
        if _raised_by_a_signal_handler(exc):
            raise
        return None


def _in_sealed_capsule(path: str) -> bool:
    """As ``capsule._manifest_write.sealed_capsule_containing`` (a test pins the two)."""
    try:
        current = os.path.realpath(path)
        while True:
            if os.path.lexists(os.path.join(current, ".seal")):
                return True
            parent = os.path.dirname(current)
            if parent == current:
                return False
            current = parent
    except (OSError, ValueError):
        return False


@functools.lru_cache(maxsize=1)
def _say_log_skipped() -> None:
    """One warning per process: the workload is not failed for a log it was not given."""
    import logging

    logging.getLogger("novafabric.replay").warning(
        "the replay event log is inside a sealed capsule; it was not written"
    )


def _append_event_line(path: str, line: str) -> None:
    """Append *line*, on a line of its own if a killed writer left a partial one.

    Stdlib only (this module is copied into the replayed process). The partial line
    stays in the log, where the engine reports it."""
    data = (line + "\n").encode("utf-8")
    try:
        fh: IO[bytes] = open(path, "a+b")
    except PermissionError:
        fh = open(path, "ab")  # write-only: the tail cannot be checked
    with fh:
        if fh.readable() and fh.seek(0, os.SEEK_END):
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        fh.write(data)


class EventLog:
    """Append one JSON line per event to the replay's event log; never raises an error
    of its own (what a signal handler of the workload raises meanwhile passes through).

    Each line carries this writer's id and its next sequence number. The writer also
    keeps a ledger beside the log: opened once, at its first event in a process, and then
    overwritten in place, after each line is written or fails, with the first and last
    number it tried to write, so it needs no new space and no permission on the log. A
    line that could not be written -- the last one too, with the log never writable
    again -- is therefore a number the ledger holds and the log lacks, which the engine
    sees. The workload is never told: a failed write is still not raised."""

    def __init__(self, path: str | os.PathLike[str] | None) -> None:
        self._path = os.fspath(path) if path else None
        if self._path is not None and _in_sealed_capsule(self._path):
            _say_log_skipped()
            self._path = None
        self._writer = os.urandom(6).hex()
        self._seq = itertools.count(1)
        self._ledger: tuple[int, int, int] | None = None  # (pid, fd, first number)
        self._last = 0
        self._lock = threading.Lock()
        self._lock_pid = os.getpid()

    def emit(self, event: str, **fields: Any) -> None:
        if self._path is None:
            return
        pid, seq = os.getpid(), next(self._seq)
        try:
            line = json.dumps(
                {
                    "event": event, "pid": pid, **fields,
                    LOG_SEQ_KEY: seq, LOG_WRITER_KEY: self._writer,
                },
                default=str,
            )
            _append_event_line(self._path, line)
        except OSError as exc:
            if _raised_by_a_signal_handler(exc):
                raise
        finally:  # also when a signal handler raised: the line may be missing
            self._account(pid, seq)

    def _account(self, pid: int, seq: int) -> None:
        """Record *seq* as tried in this process's ledger, after its line. Never raises.

        Under a lock, so two threads never write the ledger back to a narrower range. A
        thread may get here before one that took a lower number, so the first number
        is kept as the lowest seen, as the last is the highest. A forked child starts
        with a fresh lock: one held by another thread at the fork would never be
        released in it."""
        if self._lock_pid != pid:
            self._lock, self._lock_pid = threading.Lock(), pid
        with self._lock:
            ledger = self._ledger
            if ledger is None or ledger[0] != pid:  # first event here, or a forked child
                ledger = self._open_ledger(pid, seq)
                if ledger is None:
                    return
                self._ledger, self._last = ledger, seq
            if seq < ledger[2]:
                self._ledger = ledger = (pid, ledger[1], seq)
            self._last = max(self._last, seq)
            record = f"{pid} {self._writer} {ledger[2]:020d} {self._last:020d}\n".encode()
            try:
                os.pwrite(ledger[1], record, 0)  # same length every time: in place
            except OSError as exc:
                if _raised_by_a_signal_handler(exc):
                    raise

    def _open_ledger(self, pid: int, first: int) -> tuple[int, int, int] | None:
        path = f"{self._path}.{pid}.{self._writer}{LOG_LEDGER_SUFFIX}"
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            if _raised_by_a_signal_handler(exc):
                raise
            return None
        weakref.finalize(self, _close_quietly, fd)
        return pid, fd, first


def _close_quietly(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def program_name(argv0: Any) -> str:
    """Basename of ``argv[0]`` if it looks like a program name, else ``"?"``."""
    if isinstance(argv0, bytes):
        argv0 = argv0.decode("utf-8", "replace")
    elif isinstance(argv0, os.PathLike):
        argv0 = os.fspath(argv0)
        if isinstance(argv0, bytes):
            argv0 = argv0.decode("utf-8", "replace")
    if not isinstance(argv0, str) or not argv0:
        return "?"
    name = argv0.replace("\\", "/").rsplit("/", 1)[-1]
    return name if _SAFE_NAME.fullmatch(name) else "?"


def _first_arg(args: Any) -> Any:
    if isinstance(args, (list, tuple)):
        return args[0] if args else None
    if isinstance(args, (str, bytes)):
        return _shell_program(args)
    return args


def _shell_program(command: Any) -> str | None:
    """The program a shell command line runs: its first word that is not a
    ``NAME=value`` assignment (an assignment may carry a secret)."""
    if isinstance(command, bytes):
        command = command.decode("utf-8", "replace")
    if not isinstance(command, str):
        return None
    for word in command.split():
        if "=" not in word:
            return word
    return None


class ProcessObserver:
    """Log one ``child_process`` event per process the observed process starts."""

    def __init__(self, events: Any, *, cap: int = CHILD_PROCESS_EVENT_CAP) -> None:
        self._events = events
        self._cap = cap
        self._count = 0
        self._active = False
        self._pid = os.getpid()
        self._last_popen = threading.local()

    def install(self) -> bool:
        try:
            sys.addaudithook(self._hook)
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            return False
        self._pid = os.getpid()
        self._active = True
        return True

    def uninstall(self) -> None:
        """Stop observing (the audit hook itself cannot be removed)."""
        self._active = False

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        if not self._active or event not in _SPAWN_EVENTS:
            return
        try:
            self._seen(event, args, sys._getframe(1))
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise

    def _seen(self, event: str, args: tuple[Any, ...], frame: Any = None) -> None:
        probe = False
        if event == "subprocess.Popen":
            executable, argv, cwd, env = (list(args) + [None] * 4)[:4]
            program = executable if executable is not None else _first_arg(argv)
            name = program_name(program)
            probe = read_only_probe(program, argv, cwd, env) and popen_without_preexec(frame)
            # A Popen that itself goes through posix_spawn raises a second event with the
            # same argv, counted once. A probe is not counted as a spawn, so it must not
            # excuse a later posix_spawn of another program that was given the same argv.
            self._last_popen.argv = None if probe else argv
        elif event == "os.posix_spawn":
            argv = args[1] if len(args) > 1 else None
            if argv is not None and getattr(self._last_popen, "argv", None) == argv:
                self._last_popen.argv = None  # the Popen above, already counted
                return
            name = program_name(args[0] if args else None)
        elif event == "os.system":
            name = program_name(_shell_program(args[0] if args else None))
        elif event == "os.exec":
            name = program_name(args[0] if args else None)
            if os.getpid() != self._pid:
                # A fork child becoming a program: the fork was counted; this
                # ends the fork child's observation (summarize revokes it).
                self._events.emit("child_process_exec", argv0=name)
                return
        else:  # os.fork / os.forkpty: a copy of this process, no program yet
            name = None
        self._count += 1
        if self._count <= self._cap:
            self._events.emit(
                "child_process_probe" if probe else "child_process", audit_event=event,
                **({"argv0": name} if name is not None else {}),
            )
        elif self._count == self._cap + 1:
            self._events.emit("child_process_capped", cap=self._cap)


#: Logged once per process, past :data:`NETWORK_EVENT_CAP`, for the first
#: non-loopback attempt: the cap stops listing connections, never hides that the
#: process reached past loopback (the strict ``unserved_network`` rule).
UNSERVED_NETWORK_AFTER_CAP_EVENT = "network_unserved_after_cap"

#: Host names that resolve to loopback without asking DNS (RFC 6761 section 6.3).
_LOOPBACK_NAMES = ("localhost",)


def is_loopback_host(host: Any) -> bool:
    """Is *host* -- the address a ``connect`` was given -- this machine itself?

    True for 127.0.0.0/8, ``::1``, an IPv4-mapped loopback address, the unspecified
    addresses ``0.0.0.0`` / ``::`` (a connect to them reaches this host on Linux),
    and ``localhost`` or a name under ``.localhost``. Those names are loopback by
    definition (RFC 6761 section 6.3 reserves them for the local host), so they are
    classified by name, not by what a resolver returns. Everything else -- every
    other address and every other name, whatever it resolves to -- is not: apart
    from that reserved name, the rule never calls a destination local because of
    what it happens to resolve to.
    """
    import ipaddress

    if not isinstance(host, str) or not host:
        return False
    name = host.strip().rstrip(".").lower()
    if name in _LOOPBACK_NAMES or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return bool(address.is_loopback or address.is_unspecified)


class ConnectCounter:
    """Log IPv4/IPv6 connect attempts of this process: host and port, never a payload.

    One ``network_live`` event per attempt up to *cap*, then one
    ``network_live_capped``; past the cap, the first attempt to a non-loopback
    destination is still logged once (:data:`UNSERVED_NETWORK_AFTER_CAP_EVENT`).
    Never raises.
    """

    def __init__(self, events: Any, *, cap: int = NETWORK_EVENT_CAP) -> None:
        self._events = events
        self._cap = cap
        self._count = 0
        self._unserved_after_cap = False

    @property
    def events(self) -> Any:
        """The log this counter writes to (the path observer shares it)."""
        return self._events

    def seen(self, sock: Any, address: Any) -> bool:
        """Log one attempt; ``True`` when its ``network_live`` event was written
        (an attempt past the cap logs no outcome)."""
        try:
            import socket

            if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6):
                return False
            if not isinstance(address, tuple) or len(address) < 2:
                return False
            self._count += 1
            host, port = str(address[0]), int(address[1])
            if self._count <= self._cap:
                self._events.emit("network_live", host=host, port=port)
                return True
            if self._count == self._cap + 1:
                self._events.emit("network_live_capped", cap=self._cap)
            if not self._unserved_after_cap and not is_loopback_host(host):
                self._unserved_after_cap = True
                self._events.emit(UNSERVED_NETWORK_AFTER_CAP_EVENT, host=host, port=port)
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise
        return False

    def outcome(self, address: Any, outcome: str) -> None:
        """Log how one attempt :meth:`seen` logged ended."""
        try:
            self._events.emit(CONNECT_OUTCOME_EVENT, host=str(address[0]),
                              port=int(address[1]), outcome=outcome)
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise


def _errno_outcome(code: int) -> str:
    if code == 0:
        return OUTCOME_OK
    if code in _IN_PROGRESS_ERRNOS:
        return OUTCOME_IN_PROGRESS
    return errno.errorcode.get(code, f"errno_{code}")


def connect_outcome(*, result: Any = None, error: BaseException | None = None) -> str:
    """How one ``connect``/``connect_ex`` call ended: ``ok``, ``in_progress``,
    ``timeout``, ``error`` or the errno name (``ENETUNREACH``, ``ECONNREFUSED``)."""
    if error is None:
        return _errno_outcome(result) if isinstance(result, int) else OUTCOME_OK
    if isinstance(error, OSError) and isinstance(error.errno, int):
        return _errno_outcome(error.errno)
    if isinstance(error, TimeoutError):
        return OUTCOME_TIMEOUT
    return OUTCOME_ERROR


def observe_connect(original: Any, counter: ConnectCounter) -> Any:
    """Wrap ``socket.socket.connect``/``connect_ex``: ``counter.seen`` logs the
    attempt before the call and says whether it did; after the call, a logged
    attempt gets a :data:`CONNECT_OUTCOME_EVENT` (``counter.outcome``), so the
    outcome events are capped with the attempts. The call's result and exception
    pass through unchanged; observation never breaks the workload."""

    @functools.wraps(original)
    def observed(sock: Any, address: Any, *args: Any, **kwargs: Any) -> Any:
        logged = counter.seen(sock, address)
        try:
            result = original(sock, address, *args, **kwargs)
        except Exception as exc:
            if logged:
                counter.outcome(address, connect_outcome(error=exc))
            raise
        if logged:
            counter.outcome(address, connect_outcome(result=result))
        return result

    return observed


#: Ways a process reaches a peer that no ``connect`` wrapper sees and that are not an IP
#: destination to count. A closed set, named in ``network_observation_gaps``.
UNOBSERVED_PATHS: tuple[str, ...] = ("unix_socket",)
#: The event naming one such path a process used, once per process and path.
UNOBSERVED_PATH_EVENT = "network_path_unobserved"
#: Audit events the path observer reads (``sys.addaudithook``; they are raised in C, so they
#: also fire for ``_socket.socket`` used directly and for UDP sent without ``connect``).
_SOCKET_AUDIT_EVENTS = frozenset({"socket.connect", "socket.sendto", "socket.sendmsg"})
#: The same for a name lookup (``gethostbyname_ex`` raises ``socket.gethostbyname``).
_LOOKUP_AUDIT_EVENTS = frozenset({
    "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
})
#: The event of one name lookup. It never carries the name.
NAME_LOOKUP_EVENT = "network_name_lookup"
#: Most name lookups logged per process.
NAME_LOOKUP_EVENT_CAP = 1000
#: Most (socket, destination) pairs the path observer remembers to count a datagram once.
_DATAGRAM_MEMORY = 1024


class SocketPathObserver:
    """Report -- never block -- the socket paths the ``connect`` wrapper does not see.

    The wrapper patches ``socket.socket.connect`` / ``connect_ex``, so it misses a datagram
    sent with ``sendto`` / ``sendmsg`` and no ``connect``, a ``_socket.socket`` used
    directly, and an AF_UNIX connection. CPython raises the audit events ``socket.connect``,
    ``socket.sendto`` and ``socket.sendmsg`` for all of them, from C. This reads those:

    * an IPv4/IPv6 datagram, and a connect on a socket that is not a ``socket.socket``
      (so the wrapper never saw it), is counted like any other attempt, through the shared
      :class:`ConnectCounter`; a datagram is counted once per socket and destination while
      the memory lasts;
    * an AF_UNIX connect, or a datagram sent to an address, is not an IP destination: it is
      reported once per process as :data:`UNOBSERVED_PATH_EVENT` (``unix_socket``) and the
      coverage reads ``partial``. Past :data:`_DATAGRAM_MEMORY` pairs a datagram is still
      counted, only no longer de-duplicated;
    * a name lookup through ``socket`` is reported as :data:`NAME_LOOKUP_EVENT`, without the
      name. It may ask a name server, so it is said; it carries no request to a service, so
      it is neither a connection nor a gap. A literal address needs no lookup, and the local
      host's own names and addresses are not reported.

    The hook cannot be removed; ``uninstall`` makes it inert. Stdlib only: this module is
    copied into replayed children.
    """

    def __init__(self, counter: ConnectCounter) -> None:
        self._counter = counter
        self._active = False
        self._installed = False
        self._datagrams: set[tuple[int, str, int]] = set()
        self._reported: set[str] = set()
        self._lookups = 0
        self._lock = threading.Lock()

    def install(self) -> bool:
        try:
            if not self._installed:
                sys.addaudithook(self._hook)
                self._installed = True
            self._active = True
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            return False
        return True

    def uninstall(self) -> None:
        self._active = False

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        if not self._active:
            return
        try:
            if event in _SOCKET_AUDIT_EVENTS:
                self._seen(event, args)
            elif event in _LOOKUP_AUDIT_EVENTS:
                self._looked_up(event, args)
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise

    def _seen(self, event: str, args: tuple[Any, ...]) -> None:
        import socket

        sock, address = (list(args) + [None, None])[:2]
        family = getattr(sock, "family", None)
        if family == getattr(socket, "AF_UNIX", object()):
            # A connect, or a datagram sent to an address with no connect: either reaches a
            # local peer (a proxy that forwards to a provider). A send with no address uses
            # the socket's existing peer, which was named when it was connected.
            if event == "socket.connect" or address is not None:
                self._report("unix_socket")
            return
        if family not in (socket.AF_INET, socket.AF_INET6):
            return
        if not isinstance(address, tuple) or len(address) < 2:
            return
        if event == "socket.connect":
            # A ``socket.socket`` reaches the wrapper, which counts it and its outcome.
            if not isinstance(sock, socket.socket):
                self._counter.seen(sock, address)
            return
        key = (id(sock), str(address[0]), int(address[1]))
        with self._lock:
            if key in self._datagrams:
                return
            # Past the memory, stop de-duplicating but keep counting: a datagram that is
            # counted twice is a cosmetic error, one that is not counted can leave the
            # coverage reading complete. The counter bounds what it logs.
            if len(self._datagrams) < _DATAGRAM_MEMORY:
                self._datagrams.add(key)
        self._counter.seen(sock, address)

    def _looked_up(self, event: str, args: tuple[Any, ...]) -> None:
        import ipaddress

        host = args[0] if args else None
        if event == "socket.getnameinfo":
            host = host[0] if isinstance(host, tuple) and host else None
        if isinstance(host, (bytes, bytearray)):
            host = bytes(host).decode("ascii", "replace")
        if not isinstance(host, str) or not host or is_loopback_host(host):
            return
        if event in ("socket.getaddrinfo", "socket.gethostbyname"):
            try:
                ipaddress.ip_address(host.split("%", 1)[0])
                return  # an address already: nothing is asked
            except ValueError:
                pass
        with self._lock:
            self._lookups += 1
            if self._lookups > NAME_LOOKUP_EVENT_CAP:
                return
        self._counter.events.emit(NAME_LOOKUP_EVENT)

    def _report(self, path: str) -> None:
        with self._lock:
            if path in self._reported:
                return
            self._reported.add(path)
        self._counter.events.emit(UNOBSERVED_PATH_EVENT, path=path)


class SocketObserver:
    """Report -- never block -- IPv4/IPv6 connection attempts of this process,
    and how each ended (:func:`observe_connect`)."""

    def __init__(self, events: Any, *, cap: int = NETWORK_EVENT_CAP) -> None:
        self._counter = ConnectCounter(events, cap=cap)
        self._paths = SocketPathObserver(self._counter)

    def install(self) -> bool:
        try:
            import socket

            for name in ("connect", "connect_ex"):
                original = getattr(socket.socket, name)
                setattr(socket.socket, name, self._wrap(original))
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            return False
        self._paths.install()
        return True

    def _wrap(self, original: Any) -> Any:
        return observe_connect(original, self._counter)

    def seen(self, sock: Any, address: Any) -> bool:
        return self._counter.seen(sock, address)


#: Transports that open their connections in native code, which the socket observer
#: cannot see: ``grpcio``, ``uvloop``, the libcurl, Rust and Go HTTP client bindings, the
#: AWS CRT HTTP client (its module in ``smithy_http``), and the BAML and TensorZero runtimes,
#: which call model providers from their own Rust code. A closed set, named in
#: ``network_observation_gaps``: a process that loads one is reported. Compiled code that is
#: not listed here is the business of :class:`NativeLibraryObserver`.
NATIVE_TRANSPORTS: tuple[str, ...] = (
    "grpc",
    "uvloop",
    "curl_cffi",
    "primp",
    "pycurl",
    "pyreqwest",
    "rnet",
    "smithy_http.aio.crt",
    "wreq",
    "impit",
    "httpr",
    "tls_client",
    "baml_py",
    "tensorzero",
)
#: The event naming one native transport a process loaded, once per process and transport.
#: For a transport in :data:`USE_POINTS` it is written when the process first uses it.
NATIVE_TRANSPORT_EVENT = "native_transport_loaded"

#: What a process must call to reach a peer through a transport that is often loaded and
#: never used: ``google.api_core`` and the OTLP gRPC exporter import ``grpc``, and an event
#: loop from ``uvloop`` may connect to nothing. ``{transport: ((module, class, methods), ...)}``;
#: no methods means that creating an instance is the use. Every route the package offers to a
#: peer, a name server or a child process must be here: one that is missing would let a run
#: read ``complete`` that is not. A transport whose points cannot *all* be watched is reported
#: as soon as it is loaded, like the ones not listed.
USE_POINTS: dict[str, tuple[tuple[str, str, tuple[str, ...]], ...]] = {
    # Every client channel, sync or asyncio, secure or not, is one of these two objects. A
    # server is not a use; one with xDS on asks its control plane, and that is not reported.
    "grpc": (
        ("grpc._cython.cygrpc", "Channel", ()),
        ("grpc._cython.cygrpc", "AioChannel", ()),
    ),
    "uvloop": (
        ("uvloop", "Loop", (
            "create_connection", "create_unix_connection", "create_datagram_endpoint",
            "sock_connect", "sock_sendto", "getaddrinfo", "getnameinfo",
            # libuv starts the child itself: no audit event, so it is not counted either
            "subprocess_exec", "subprocess_shell",
        )),
        # The C class ``uvloop.Loop`` derives from: its methods cannot be watched.
        ("uvloop.loop", "Loop", ()),
    ),
}


class NativeTransportObserver:
    """Report -- never block, never import -- that this process may have used a native transport.

    A transport with :data:`USE_POINTS` is reported when one of them is called, so loading it
    is not mistaken for using it; any other one is reported when it is loaded.

    Three layers, so a long-lived child killed with SIGTERM is still seen: a transport
    already in ``sys.modules`` when the observer installs; a ``sys.meta_path`` finder that
    lets the normal import run and reports once the import of a transport has
    succeeded (a probe such as ``importlib.util.find_spec`` or a failing import reports
    nothing); and a sweep of ``sys.modules`` at interpreter exit. It reads names only: it
    never imports the transport and never raises into the workload. A process that leaves
    through ``os._exit``, before it has loaded the transport, is not seen. Stdlib only: this
    module is copied into replayed children.
    """

    def __init__(self, events: Any) -> None:
        self._events = events
        self._reported: set[tuple[int, str]] = set()
        self._lock = threading.Lock()
        self._guard = threading.local()
        self._finder: Any = None
        self._atexit = False
        #: Transports loaded and watched: not reported until they are used.
        self._watched: set[str] = set()
        self._replaced: list[tuple[Any, str, Any]] = []

    def install(self) -> bool:
        try:
            observer = self

            class _Finder:
                """Delegates to the other finders; wraps the loader to see the import finish."""

                @staticmethod
                def find_spec(fullname: str, path: Any = None, target: Any = None) -> Any:
                    if fullname not in NATIVE_TRANSPORTS or getattr(observer._guard, "busy", False):
                        return None
                    observer._guard.busy = True
                    try:
                        for finder in list(sys.meta_path):
                            if finder is observer._finder:
                                continue
                            spec = finder.find_spec(fullname, path, target)
                            if spec is not None:
                                observer._after_exec(spec, fullname)
                                return spec
                    except Exception as exc:  # noqa: BLE001 -- never break the import
                        if _raised_by_a_signal_handler(exc):
                            raise
                        return None
                    finally:
                        observer._guard.busy = False
                    return None

            self._finder = _Finder()
            sys.meta_path.insert(0, self._finder)
            atexit.register(self.sweep)
            self._atexit = True
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            self._finder = None
            return False
        self.sweep()
        return True

    def uninstall(self) -> None:
        try:
            if self._finder is not None and self._finder in sys.meta_path:
                sys.meta_path.remove(self._finder)
            self._finder = None
            if self._atexit:
                atexit.unregister(self.sweep)
                self._atexit = False
            while self._replaced:
                setattr(*self._replaced.pop())
            self._watched.clear()
        except Exception:  # noqa: BLE001
            pass

    def _after_exec(self, spec: Any, name: str) -> None:
        """Watch or report *name* when *spec*'s loader finishes executing the module."""
        loader = spec.loader
        original = loader.exec_module

        def exec_module(module: Any) -> None:
            original(module)
            if self._watch(name):
                self._watched.add(name)
            else:
                self._watched.discard(name)
                self._note(name)

        loader.exec_module = exec_module

    def _watch(self, name: str) -> bool:
        """Watch every use point of *name*; ``False`` when any of them cannot be."""
        points = USE_POINTS.get(name)
        if not points:
            return False
        try:
            # Look everything up first, so nothing is replaced for a layout not known here.
            found = []
            for module_name, class_name, methods in points:
                module = sys.modules[module_name]
                cls = getattr(module, class_name)
                found.append((module, class_name, cls, [(m, getattr(cls, m)) for m in methods]))
            for module, class_name, cls, methods_found in found:
                if not methods_found:
                    self._replace(module, class_name, cls, self._reporting_class(cls, name))
                for method, original in methods_found:
                    self._replace(cls, method, original, self._reporting(original, name))
        except Exception as exc:  # noqa: BLE001 -- reported as loaded instead
            if _raised_by_a_signal_handler(exc):
                raise
            return False
        return True

    def _replace(self, owner: Any, attribute: str, original: Any, new: Any) -> None:
        setattr(owner, attribute, new)
        self._replaced.append((owner, attribute, original))

    def _reporting(self, original: Any, name: str) -> Any:
        @functools.wraps(original)
        def used(*args: Any, **kwargs: Any) -> Any:
            self._note(name)
            return original(*args, **kwargs)

        return used

    def _reporting_class(self, cls: Any, name: str) -> Any:
        """A subclass of the C class *cls* that reports *name* when one is created."""

        def __new__(new_cls: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: N807
            self._note(name)
            return cls.__new__(new_cls, *args, **kwargs)

        return type(cls.__name__, (cls,), {
            "__new__": __new__, "__module__": cls.__module__, "__doc__": cls.__doc__,
        })

    def _note(self, name: str) -> None:
        try:
            key = (os.getpid(), name)
            with self._lock:
                if key in self._reported:
                    return
                self._reported.add(key)
            self._events.emit(NATIVE_TRANSPORT_EVENT, transport=name)
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise

    def sweep(self) -> None:
        """Report every native transport in ``sys.modules`` not reported yet, except the
        ones watched since they were loaded: those report their own use."""
        for name in NATIVE_TRANSPORTS:
            if sys.modules.get(name) is not None and name not in self._watched:
                self._note(name)


#: The event naming one loaded library that can open connections and is in no list above.
NATIVE_LIBRARY_EVENT = "native_library_loaded"
#: The event saying that a process could not examine its loaded libraries at all.
NATIVE_LIBRARIES_UNEXAMINED_EVENT = "native_libraries_unexamined"
#: Most such events one process writes: the first one already makes the coverage partial.
NATIVE_LIBRARY_CAP = 20
#: The C functions through which code reaches a peer. ``send`` and ``write`` need a socket
#: that one of these connected, or that Python opened and the socket observer saw.
_SOCKET_CALLS = frozenset({b"connect", b"sendto", b"sendmsg", b"sendmmsg"})
#: Sections of a library built by Go, whose runtime makes its system calls itself: what it
#: imports from the C library does not show whether it can connect.
_GO_SECTIONS = frozenset({b".go.buildinfo", b".note.go.buildid"})
#: Libraries that import those functions and are not reported, by the start of the file name:
#: the C library and its resolver (a caller is what matters), the interpreter's own library,
#: OpenSSL (its callers here hand it a socket Python opened), the X11 client libraries, which
#: only speak to a display and which Pillow loads, ``libuuid``, which asks a local daemon, and
#: Berkeley DB, whose replication the standard library's ``dbm`` does not offer.
_QUIET_LIBRARIES = (
    "ld-", "libc.so", "libc-", "libc.musl", "libpthread", "libresolv", "libanl", "libnss_",
    "libpython", "libcrypto", "libssl", "libxcb", "libX11", "libuuid", "libdb-",
)
#: Packages that are not reported by library: the listed transports, which
#: :class:`NativeTransportObserver` reports (``grpc`` and ``uvloop`` only on use), and
#: ``cryptography``, which carries OpenSSL's connecting code and offers no way to call it.
_QUIET_PACKAGES = frozenset({n.partition(".")[0] for n in NATIVE_TRANSPORTS} | {"cryptography"})
_LIBRARY_FILE = re.compile(r"\.so(?:\.| |$)")
#: Off Linux a library cannot be read for what it imports, so these are quiet by name too:
#: the compiled parsers, serialisers and compressors that the replay's own hooks import
#: with the libraries they serve. None of them connects (``connect`` through ``cffi`` is a
#: documented limit, on Linux too).
_QUIET_UNEXAMINED = _QUIET_PACKAGES | {
    "_brotli", "_cffi_backend", "aiohttp", "frozenlist", "jiter", "multidict", "propcache",
    "pydantic_core", "rpds", "watchfiles", "yaml", "yarl", "zstandard",
}
#: Quiet modules inside a namespace package: ``backports`` itself names no one library.
_QUIET_UNEXAMINED_MODULES = frozenset({"backports.zstd._zstd"})
#: Where Linux lists what a process has mapped; ``None`` where there is no such list.
_MAPS = "/proc/self/maps" if sys.platform == "linux" else None


#: Where an operating system keeps its own libraries: one opened from there is not reported
#: off Linux. ``/usr/local`` and ``/Library`` hold what somebody installed, and are not listed.
_SYSTEM_LIBRARY_DIRS = ("/usr/lib/", "/usr/lib64/", "/lib/", "/lib64/", "/System/") + (
    (os.environ.get("SystemRoot", "C:/Windows") + "/",) if os.name == "nt" else ()
)


def _installed(path: str) -> bool:
    """Whether *path* is in a folder that packages are installed into."""
    return "/site-packages/" in path or "/dist-packages/" in path


def _under_any(path: str, roots: tuple[str, ...]) -> bool:
    real = os.path.normcase(os.path.realpath(path))
    return real.startswith(tuple(os.path.normcase(root) for root in roots))


def library_name(path: str) -> str:
    """The package that owns the library at *path*, else its file name with no suffix.
    Never the path, which can name a person or a project."""
    parts = path.split("/")
    name = parts[-1]
    for i, part in enumerate(parts[:-1]):
        if part in ("site-packages", "dist-packages"):
            name = parts[i + 1]
    return name.partition(".")[0] or "unknown"


def opens_connections(path: str) -> bool:
    """Whether the library at *path* can open a connection, from the functions it imports.

    ``True`` when that cannot be read: a library that cannot be examined is not one that was
    seen to be harmless. A mapped file that is no library is ``False``.
    """
    try:
        with open(path, "rb", buffering=0) as file:
            if os.pread(file.fileno(), 4, 0) != b"\x7fELF":
                return False
            return _elf_opens_connections(file.fileno())
    except (ValueError, LookupError, OverflowError, struct.error):
        return True
    except OSError:  # e.g. removed after it was loaded: its name is all there is
        return _LIBRARY_FILE.search(path) is not None


def _elf_opens_connections(fd: int) -> bool:
    size = os.fstat(fd).st_size

    def read(form: str, at: int) -> tuple[Any, ...]:
        return struct.unpack(order + form, os.pread(fd, struct.calcsize(order + form), at))

    def text(at: int) -> bytes:
        return os.pread(fd, 20, at).partition(b"\0")[0]  # longer than any name looked for

    ident = os.pread(fd, 16, 0)
    wide = {1: False, 2: True}[ident[4]]
    order = {1: "<", 2: ">"}[ident[5]]
    (table,), (step, count, titles) = (
        (read("Q", 40), read("HHH", 58)) if wide else (read("I", 32), read("HHH", 46))
    )
    # name, type, flags, address, offset, size, link, info, alignment, entry size
    sections = [read("IIQQQQIIQQ" if wide else "10I", table + i * step) for i in range(count)]
    if any(text(sections[titles][4] + s[0]) in _GO_SECTIONS for s in sections):
        return True
    imports = [s for s in sections if s[1] == 11]  # SHT_DYNSYM
    if not imports:
        return True  # stripped of what would tell
    for _, _, _, _, at, length, link, *_ in imports:
        if at + length > size:
            raise ValueError("a symbol table past the end of the file")
        names = sections[link][4]
        for symbol in struct.iter_unpack(
            order + ("IBBHQQ" if wide else "IIIBBH"), os.pread(fd, length, at)
        ):
            # Section 0: not defined here, so taken from another library.
            if symbol[3 if wide else 5] == 0 and text(names + symbol[0]) in _SOCKET_CALLS:
                return True
    return False


class NativeLibraryObserver:
    """Report -- never block -- compiled code, in no list, that can open connections.

    :data:`NATIVE_TRANSPORTS` is a closed list, so a client that is not in it connects unseen.
    This looks at the libraries themselves: each one this process has mapped is read once,
    and one that imports a function that reaches a peer is reported, by package name. Whether
    it did connect is not known, which is what a partial coverage says.

    It looks when it is installed, after each compiled module is imported, when ``ctypes``
    looks up a function in a library it opened, at exit, and before ``os._exit``. Looking
    up ``connect`` itself through ``ctypes`` is reported as ``ctypes``.

    Reading the list needs ``/proc/self/maps`` (Linux); one that cannot be read there
    leaves the coverage partial. Elsewhere (*maps* ``None``) the compiled Python modules
    are looked at instead, when each is loaded (in ``sys.modules`` or not), and so are the
    paths ``ctypes`` and ``cffi`` open: compiled code that is neither the standard
    library's, the system's nor a quiet package's cannot be examined, which also leaves
    the coverage partial. Not seen there: a library a module loads itself, one ``ctypes``
    or ``cffi`` opens by a name with no directory in it, and one opened from a system
    library directory.
    Not seen: code that makes its system calls without the C library (other than Go's),
    ``connect`` taken from the C library through ``cffi``, and a library that another
    library loaded in a process that is killed or leaves through ``posix._exit``.
    The audit hook cannot be removed; ``uninstall`` makes it inert. Stdlib only: this module
    is copied into replayed children.
    """

    def __init__(self, events: Any, *, maps: str | None = _MAPS) -> None:
        self._events = events
        self._maps = maps
        self._active = False
        self._hooked = False
        self._atexit = False
        self._loader: tuple[Any, Any, Any] | None = None
        self._exit: tuple[Any, Any] | None = None
        #: ``_cffi_backend`` and what it had, while it is watched.
        self._cffi: tuple[Any, Any, Any] | None = None
        self._unexamined_said = False
        self._read: set[str] = set()
        self._reported: set[str] = set()
        #: A library may have been mapped since the last look.
        self._pending = False
        self._lock = threading.Lock()
        self._pid = os.getpid()

    def install(self) -> bool:
        try:
            from importlib.machinery import ExtensionFileLoader

            if self._maps is not None:
                with open(self._maps, "rb"):
                    pass
            owner: Any = ExtensionFileLoader
            original = owner.exec_module

            @functools.wraps(original)
            def exec_module(loader: Any, module: Any) -> None:
                original(loader, module)
                self.sweep()

            if not self._hooked:
                sys.addaudithook(self._hook)
                self._hooked = True
            self._loader = (owner, original, exec_module)
            owner.exec_module = exec_module
            self._watch_os_exit()
            atexit.register(self.sweep)
            self._atexit = True
            self._active = True
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            self._say_unexamined()
            return False
        self.sweep()
        return True

    def _watch_os_exit(self) -> None:
        """Look once more before ``os._exit``, which runs no exit handler."""
        leave = os._exit

        def look_and_leave(status: int) -> None:
            try:
                if self._active:
                    self.sweep()
            finally:
                leave(status)

        os._exit = look_and_leave  # type: ignore[assignment]
        self._exit = (leave, look_and_leave)

    def _say_unexamined(self) -> None:
        if self._unexamined_said:
            return
        self._unexamined_said = True
        try:
            self._events.emit(NATIVE_LIBRARIES_UNEXAMINED_EVENT)
        except Exception:  # noqa: BLE001, S110 -- observation must never break the workload
            pass

    def uninstall(self) -> None:
        self._active = False
        if self._exit is not None:
            leave, ours = self._exit
            if os._exit is ours:
                os._exit = leave
            self._exit = None
        if self._loader is not None:
            owner, original, ours = self._loader
            if owner.exec_module is ours:
                owner.exec_module = original
            self._loader = None
        if self._cffi is not None:
            backend, load, ffi = self._cffi
            backend.load_library, backend.FFI = load, ffi
            self._cffi = None
        if self._atexit:
            atexit.unregister(self.sweep)
            self._atexit = False

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        if not self._active:
            return
        if self._maps is None and event in ("import", "ctypes.dlopen"):
            try:
                if event == "ctypes.dlopen" and args:
                    self._opened(args[0])
                # "import" names a file only for a compiled module, as it is loaded
                elif len(args) > 1 and isinstance(args[1], str):
                    self._loading(str(args[0]), args[1])
            except Exception as exc:  # noqa: BLE001 -- never break the workload
                if _raised_by_a_signal_handler(exc):
                    raise
                self._say_unexamined()
        elif event == "ctypes.dlopen":
            self._pending = True  # raised before the library is mapped
        elif event == "ctypes.dlsym":
            name = args[1] if len(args) > 1 else None
            if isinstance(name, str):
                name = name.encode("utf-8", "replace")
            if name in _SOCKET_CALLS:
                self._note("ctypes")
            if self._pending:
                self.sweep()

    def sweep(self) -> None:
        """Report what was mapped since the last look. Never waits: a look that is running,
        in another thread or below this frame, looks again before it ends."""
        try:
            if self._pid != os.getpid():  # forked, perhaps while another thread was looking
                self._pid, self._lock = os.getpid(), threading.Lock()
            self._pending = True
            while self._pending and self._lock.acquire(blocking=False):
                try:
                    self._pending = False
                    self._look()
                finally:
                    self._lock.release()
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise
            self._say_unexamined()

    def _opened(self, name: Any) -> None:
        """Off Linux: a library opened by a path, from an installed package or from outside
        the system's directories, is compiled code."""
        try:
            raw = os.fsdecode(name)
        except TypeError:  # None: the program itself
            return
        if os.path.basename(raw) == raw:  # a name alone: the system's loader finds it
            return
        path = os.path.abspath(raw).replace(os.sep, "/")
        if _installed(path):
            if library_name(path) in _QUIET_UNEXAMINED:
                return
        elif _under_any(raw, _SYSTEM_LIBRARY_DIRS):
            return
        self._say_unexamined()

    def _loading(self, name: str, file: str) -> None:
        """Off Linux: say so unless the compiled module *name* in *file* is the standard
        library's or quiet. A name says nothing about a file that no package installed."""
        path = os.path.abspath(file).replace(os.sep, "/")
        if "/lib-dynload/" in path:  # the standard library's own modules
            return
        if _installed(path):
            if library_name(path) in _QUIET_UNEXAMINED or name in _QUIET_UNEXAMINED_MODULES:
                return
        elif name.partition(".")[0] in sys.stdlib_module_names and _under_any(
            file,
            tuple(os.path.realpath(p) + os.sep for p in (sys.base_prefix, sys.base_exec_prefix)),
        ):
            return
        self._say_unexamined()

    def _look_at_modules(self) -> None:
        """Off Linux: the compiled modules that are loaded, and ``cffi`` once it is."""
        if self._unexamined_said:
            return
        self._watch_cffi()
        suffixes = tuple(EXTENSION_SUFFIXES)
        for name, module in list(sys.modules.items()):
            try:  # no attribute access: that would load a lazy module
                file = object.__getattribute__(module, "__dict__").get("__file__")
            except AttributeError:
                continue
            if isinstance(file, str) and file.endswith(suffixes):
                self._loading(name, file)

    def _watch_cffi(self) -> None:
        """Off Linux: ``cffi`` opens a library with no audit event, through a function for
        the declarations it parses itself and through a class for a prebuilt module."""
        backend: Any = sys.modules.get("_cffi_backend")
        if backend is None or self._cffi is not None:
            return
        load, ffi = backend.load_library, backend.FFI
        observer = self

        def opened(args: tuple[Any, ...]) -> None:
            if not (observer._active and args):
                return
            try:
                observer._opened(args[0])
            except Exception as exc:  # noqa: BLE001 -- never break the workload
                if _raised_by_a_signal_handler(exc):
                    raise
                observer._say_unexamined()

        def load_library(*args: Any) -> Any:
            library = load(*args)
            opened(args)
            return library

        class Kind(type):
            def __instancecheck__(cls, instance: Any) -> bool:
                # a compiled module builds its own FFI object from the class in C
                return isinstance(instance, ffi) if cls is watched else super(
                ).__instancecheck__(instance)

        class Watched(ffi, metaclass=Kind):  # type: ignore[misc,valid-type]
            def dlopen(self, *args: Any) -> Any:
                library = super().dlopen(*args)
                opened(args)
                return library

        watched = Watched
        Watched.__name__ = Watched.__qualname__ = "FFI"
        Watched.__module__ = backend.__name__
        backend.load_library, backend.FFI = load_library, Watched
        self._cffi = (backend, load, ffi)

    def _look(self) -> None:
        if self._maps is None:
            self._look_at_modules()
            return
        with open(self._maps, "rb") as file:
            rows = [line.rstrip(b"\n").split(None, 5) for line in file]
        mapped = {r[5] for r in rows if len(r) == 6 and b"x" in r[1] and r[5].startswith(b"/")}
        for path in sorted(os.fsdecode(m) for m in mapped):
            if path in self._read:
                continue
            if not self._quiet(path) and opens_connections(path):
                self._note(library_name(path))
            self._read.add(path)

    @staticmethod
    def _quiet(path: str) -> bool:
        return (
            path.rpartition("/")[2].startswith(_QUIET_LIBRARIES)
            or "/lib-dynload/" in path  # the standard library's own modules
            or library_name(path) in _QUIET_PACKAGES
            or path == os.path.realpath("/proc/self/exe")
        )

    def _note(self, name: str) -> None:
        if name in self._reported or len(self._reported) >= NATIVE_LIBRARY_CAP:
            return
        self._reported.add(name)
        self._events.emit(NATIVE_LIBRARY_EVENT, library=name)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def scope_rule(path: str) -> str | None:
    """The rule that excludes *path* by where it is: a kernel or device interface."""
    if _under(path, "/dev/shm"):
        return None  # a memory file system: its files are files
    return RULE_DEVICE if any(_under(path, r) for r in _PSEUDO_ROOTS) else None


def _settled(raw: str, *, follow: bool) -> str:
    """The absolute path of *raw*. A name under a kernel interface that leads out of
    it (``/proc/self/cwd/...``) is the file it leads to, as this process sees it;
    *follow* False leaves the last component alone (a rename or removal)."""
    text = os.path.abspath(raw)
    if scope_rule(text) is None:
        return text
    real = os.path.realpath(raw) if follow else os.path.join(
        os.path.realpath(os.path.dirname(raw) or "."), os.path.basename(raw)
    )
    return text if scope_rule(real) else real


_PYTHON_NAME = re.compile(r"(?:python|pypy)(?:\d+(?:\.\d+)*)?[dt]?(?:\.exe)?", re.IGNORECASE)
#: Flags under which an interpreter does not load the observers' ``sitecustomize``.
_SKIPS_SITE = frozenset("IES")


def _skips_site(options: list[str]) -> bool:
    """Do the interpreter's own options include ``-I``, ``-E`` or ``-S``?"""
    words = iter(options)
    for word in words:
        if word == "--check-hash-based-pycs":
            next(words, None)
        elif word.startswith("--") and len(word) > 2:
            continue
        elif not word.startswith("-") or word in ("-", "--"):
            return False  # the script: what follows is the program's own
        else:
            for index, letter in enumerate(word[1:], start=1):
                if letter in "cm":
                    return False
                if letter in _SKIPS_SITE:
                    return True
                if letter in "WX":
                    if index == len(word) - 1:
                        next(words, None)
                    break
    return False


def _loader_dir() -> str | None:
    """The directory of the ``sitecustomize`` that installed the observers."""
    where = getattr(sys.modules.get("sitecustomize"), "__file__", None)
    return os.path.dirname(os.path.realpath(where)) if where else None


def _reaches_loader(env: Any, site: str | None) -> bool:
    """Does a child started with *env* find the observers' loader on ``PYTHONPATH``?"""
    if not site:
        return False
    try:
        mapping: Any = os.environ if env is None else env
        value = mapping["PYTHONPATH"] if "PYTHONPATH" in mapping else mapping.get(b"PYTHONPATH", "")
        entries = os.fsdecode(value).split(os.pathsep)
        return any(e and os.path.realpath(e) == site for e in entries)
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def observed_program(
    program: Any, argv: Any, cwd: Any, env: Any, site: str | None = None
) -> bool:
    """Is the program a spawn starts a Python that loads the observers? Anything
    that cannot be shown to be one (a shell, a compiled program, ``python -I``) is not."""
    try:
        if not _reaches_loader(env, site):
            return False
        name = os.fsdecode(program)
        if os.sep not in name:
            search = (env or os.environ).get("PATH", os.defpath)
            name = shutil.which(name, path=os.fsdecode(search)) or ""
        elif cwd:
            name = os.path.join(os.fsdecode(cwd), name)
        if not name:
            return False
        with open(name, "rb") as handle:
            header = handle.read(512)
        options = [os.fsdecode(a) for a in list(argv)[1:]]
        if header.startswith(b"#!"):
            words = header[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
            if words and os.path.basename(words[0]) == "env":
                words = words[1:]
                while words and (words[0].startswith("-") or "=" in words[0]):
                    # env's own -S only splits the line; any other option or a
                    # PYTHON* assignment may change the child's environment
                    if words[0] not in ("-S", "--split-string") or words[0].startswith("PYTHON"):
                        return False
                    words = words[1:]
            if not words:
                return False
            if words[0] == "/bin/sh":  # the trampoline pip and uv write for a long path
                lines = header.split(b"\n")
                return len(lines) > 1 and lines[1].startswith(b"'''exec' ")
            return bool(_PYTHON_NAME.fullmatch(os.path.basename(words[0]))) and not (
                _skips_site(words[1:] + ["-"])
            )
        real = os.path.basename(os.path.realpath(name))
        return bool(_PYTHON_NAME.fullmatch(real)) and not _skips_site(options)
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


#: Directories the probe rule trusts: the system's own, found by their real path.
_SYSTEM_DIRS = frozenset({"/usr/bin", "/bin", "/usr/sbin", "/sbin"})
#: ``uname`` with only these flags, and no operand, prints and writes nothing.
_UNAME_FLAGS = re.compile(r"-[amnoprsvi]+")
#: Variables that make the dynamic loader or the C library load code or write a
#: diagnostic file from inside the probe (``LD_PRELOAD``, ``LD_DEBUG_OUTPUT``,
#: ``DYLD_INSERT_LIBRARIES``, macOS ``MallocStackLogging``, ``GCONV_PATH`` modules).
#: ``NLSPATH``, ``LOCPATH`` and ``TZDIR`` only name data files and are not listed.
_LOADER_ENV_PREFIXES = ("LD_", "DYLD_", "MALLOC", "Malloc", "GLIBC_", "GCONV_")
#: Magic numbers of a native executable (ELF, Mach-O): a script is another program.
_NATIVE_MAGIC = (
    b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
)


def _process_environment_names() -> list[str]:
    """The names in the C environment of this process, which a child started without an
    ``env`` inherits. ``os.environ`` is a copy taken at start: ``os.putenv`` and C code
    change the environment and not the copy. Raises where libc does not expose it."""
    import ctypes

    environ = ctypes.POINTER(ctypes.c_char_p).in_dll(ctypes.CDLL(None), "environ")
    names: list[str] = []
    while len(names) < 65536:
        entry = environ[len(names)]
        if entry is None:
            return names
        names.append(os.fsdecode(entry.split(b"=", 1)[0]))
    raise OverflowError("environment too large to read")


def _loads_or_logs(env: Any) -> bool:
    """Does the child's environment hold a variable of the loader or the C library
    that can make it load code or write a file? Without an ``env`` the child inherits
    this process's real environment; when that cannot be read the answer is yes."""
    try:
        names = (
            _process_environment_names() if env is None
            else [os.fsdecode(key) for key, _ in env.items()]  # as subprocess reads it
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return True
    return any(name.startswith(_LOADER_ENV_PREFIXES) for name in names)


def popen_without_preexec(frame: Any) -> bool:
    """Did the ``subprocess.Popen`` that raised the audit event run no ``preexec_fn``?
    That function is Python code the forked child runs before it executes the program;
    the event does not carry it, so it is read from ``Popen._execute_child``'s locals.
    Anything else the event came from is not shown to be a plain Popen."""
    try:
        return bool(
            frame is not None
            and frame.f_code.co_name == "_execute_child"
            and os.path.basename(frame.f_code.co_filename) == "subprocess.py"
            and frame.f_locals.get("preexec_fn", True) is None
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def _system_program(program: Any, cwd: Any, env: Any) -> str | None:
    """The system program ``exec`` runs for *program*, else ``None``.

    A name with a directory is run as given: only an absolute one qualifies. A bare name
    is looked up on the child's ``PATH`` as ``subprocess`` does, entry by entry, and a
    relative entry is relative to the child's working directory. The first executable
    found decides: it must live in a system directory (by real path) and be native."""
    name = os.fsdecode(program)
    here = os.path.join(os.getcwd(), os.fsdecode(cwd)) if cwd else os.getcwd()
    if os.sep in name:
        found = [name] if os.path.isabs(name) else []
    else:
        found = [os.path.join(here, os.fsdecode(d), name) for d in os.get_exec_path(env)]
    for path in found:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            if os.path.realpath(os.path.dirname(path)) not in _SYSTEM_DIRS:
                return None
            with open(path, "rb") as handle:
                return path if handle.read(4).startswith(_NATIVE_MAGIC) else None
    return None


def read_only_probe(program: Any, argv: Any, cwd: Any, env: Any) -> bool:
    """Is the program a ``subprocess.Popen`` starts one of the system's own probes?

    Only ``uname``, with listed flags and no operand, found in a system directory
    (never a same-named program elsewhere on ``PATH``), as a native executable, under
    the name it is called by, and with no loader variable in the child's environment.
    ``os.posix_spawn`` is never asked: its file actions can open a file in the C library
    without an audit event, and its event does not say whether the name is searched for.
    A shell, any other program and any other flag are not probes: unknown is not observed.
    Whatever the probe prints goes where the parent sent it; a file the parent opens for
    that with ``open`` or ``os.open`` is itself observed."""
    try:
        if _loads_or_logs(env):
            return False
        path = _system_program(program, cwd, env)
        words = [os.fsdecode(a) for a in list(argv)]
        if path is None or not words or os.path.basename(words[0]) != os.path.basename(path):
            return False
        return os.path.basename(path) == "uname" and all(
            _UNAME_FLAGS.fullmatch(option) for option in words[1:]
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def _unnamed(flags: Any) -> bool:
    """``O_TMPFILE``: the path is the directory, the file opened has no name."""
    anonymous = getattr(os, "O_TMPFILE", 0)
    return bool(anonymous) and isinstance(flags, int) and flags & anonymous == anonymous


def code_rule(frame: Any, stdlib: tuple[str, ...]) -> str | None:
    """The exclusion rule tied to the code that asked for the file operation."""
    if frame is None:
        return None
    name, where = frame.f_code.co_name, frame.f_code.co_filename
    if (
        name == "_get_default_tempdir" and where.startswith(stdlib)
        and os.path.basename(where) == "tempfile.py"
    ):
        return RULE_PROBE
    frozen = "<frozen importlib._bootstrap_external>"
    if name != "_write_atomic" or where != frozen:
        return None
    # get_code computes the cache path from the source; a direct call does not.
    for caller in ("set_data", "_cache_bytecode", "get_code"):
        frame = frame.f_back
        if frame is None or (frame.f_code.co_name, frame.f_code.co_filename) != (caller, frozen):
            return None
    return RULE_BYTECODE


def write_intent(mode: Any, flags: Any) -> bool:
    """Does an ``open`` audit event's ``(mode, flags)`` open a file for writing?"""
    if isinstance(mode, str) and _WRITE_MODE_CHARS.intersection(mode):
        return True
    return isinstance(flags, int) and not isinstance(flags, bool) and bool(flags & _WRITE_FLAGS)


def _stdlib_prefixes() -> tuple[str, ...]:
    import sysconfig

    paths = sysconfig.get_paths()
    return tuple(
        os.path.abspath(paths[k]).rstrip(os.sep) + os.sep
        for k in ("stdlib", "platstdlib") if paths.get(k)
    )


def _own_code_prefixes() -> tuple[str, ...]:
    """Where NovaFabric's own code lives: this module's directory (the replay site
    dir in a child) and the ``novafabric`` package, located without importing it."""
    prefixes = [os.path.dirname(os.path.abspath(__file__)) + os.sep]
    try:
        import importlib.machinery

        spec = importlib.machinery.PathFinder.find_spec("novafabric")
        for location in (spec.submodule_search_locations or []) if spec else []:
            prefixes.append(os.path.abspath(location).rstrip(os.sep) + os.sep)
    except Exception:  # noqa: BLE001 -- not installed here: only this module's own opens
        pass
    return tuple(prefixes)


class WriteObserver:
    """Keep the absolute path of every file this process opens for writing
    (``file_effects.FileWriteObserver``'s rules: opens under *skip_roots*, under
    ``/dev``, ``/proc``, ``/sys`` and from NovaFabric's own code are not kept; past
    the cap the report is ``capped``)."""

    def __init__(self, skip_roots: list[str], *, cap: int = MAX_WRITTEN_PATHS) -> None:
        self._skip = tuple(os.path.abspath(r) for r in skip_roots)
        self._stdlib = _stdlib_prefixes()
        self._own = _own_code_prefixes()
        self._site = _loader_dir()
        self._own_code = self._own
        self._cap = cap
        self._paths: set[str] = set()
        self._renames: set[tuple[str, str, bool]] = set()
        self._removed: set[str] = set()
        self._remove_attempted: set[str] = set()
        self._ruled: dict[str, str] = {}
        self._databases: set[str] = set()
        #: ``time.monotonic_ns`` of each path's last write or rename into it, and of
        #: each rename away (path -> (when, is a directory)): which came last,
        #: across processes, says whether the path holds what was written.
        self._writes: dict[str, int] = {}
        self._left: dict[str, tuple[int, bool]] = {}
        #: Paths opened with truncation (they cannot have been left as found).
        self._truncated: set[str] = set()
        #: A program was started that does not report its file writes.
        self.unobserved_child = False
        #: This process forked: what the child writes is not observed.
        self.forked = False
        self.capped = False
        self._pid = os.getpid()
        self._active = False
        self._lock = threading.Lock()
        self._busy = threading.local()

    @property
    def paths(self) -> list[str]:
        with self._lock:
            return sorted(self._paths)

    @property
    def renamed(self) -> list[list[Any]]:
        with self._lock:
            return [list(m) for m in sorted(self._renames)]

    @property
    def removed(self) -> list[str]:
        with self._lock:
            return sorted(self._removed)

    @property
    def remove_attempted(self) -> list[str]:
        with self._lock:
            return sorted(self._remove_attempted)

    @property
    def ruled(self) -> list[list[str]]:
        with self._lock:
            return [list(m) for m in sorted(self._ruled.items())]

    @property
    def databases(self) -> list[str]:
        with self._lock:
            return sorted(self._databases)

    @property
    def writes(self) -> list[list[Any]]:
        with self._lock:
            return [[p, t] for p, t in sorted(self._writes.items())]

    @property
    def left(self) -> list[list[Any]]:
        with self._lock:
            return [[p, t, d] for p, (t, d) in sorted(self._left.items())]

    @property
    def truncated(self) -> list[str]:
        with self._lock:
            return sorted(self._truncated)

    def _fork(self) -> None:
        if self._active and os.getpid() == self._pid:
            self.forked = True

    def install(self) -> bool:
        try:
            sys.addaudithook(self._hook)
            # Runs before os.fork, forkpty and a subprocess preexec_fn.
            if hasattr(os, "register_at_fork"):
                os.register_at_fork(before=self._fork)
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            return False
        self._pid = os.getpid()
        self._active = True
        return True

    def stop(self) -> None:
        self._active = False

    def _called_from_own_code(self, frame: Any) -> bool:
        for _ in range(_MAX_CALLER_FRAMES):
            if frame is None:
                return False
            name = frame.f_code.co_filename
            if name.startswith(self._own):
                return True
            if not (name.startswith(self._stdlib) or name.startswith("<")):
                return False  # the workload's own code
            frame = frame.f_back
        return False

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        # Cheapest tests first: this runs for every audit event of the process.
        if (
            event not in _OBSERVED_EVENTS or not self._active
            or getattr(self._busy, "on", False)
        ):
            return
        self._busy.on = True
        try:
            if event == "open":
                if len(args) < 3 or not (_unnamed(args[2]) or write_intent(args[1], args[2])):
                    return
            if event in _STARTS_A_PROGRAM:
                self._started(event, args, sys._getframe(1))
                return
            frame = sys._getframe(1)
            if os.getpid() != self._pid or self._called_from_own_code(frame):
                return
            rule = code_rule(frame, self._stdlib)
            if event == "open":
                if rule is None:
                    self._opened(args)
                elif rule == RULE_PROBE:  # the bytecode cache is listed at its rename
                    self._exclude(os.path.abspath(os.fsdecode(args[0])), rule)
            elif rule is not None:
                if rule == RULE_BYTECODE and event == "os.rename":
                    self._exclude(os.path.abspath(os.fsdecode(args[1])), rule)
            elif event == "os.rename":
                self._renaming(args)
            elif event == "os.remove":
                self._removing(args)
            elif event == "os.truncate":
                self._written(args[0], None)
            elif event == "os.link":
                self._written(args[1], args[3])
            elif event == "os.symlink":
                self._written(args[1], args[2])
            elif event == "sqlite3.connect":
                self._connected(args[0])
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            if _raised_by_a_signal_handler(exc):
                raise
        finally:
            self._busy.on = False

    def _started(self, event: str, args: tuple[Any, ...], frame: Any) -> None:
        """A program is started: when it cannot be shown to report its file writes
        (a shell, a compiled program, ``python -I``), the record is incomplete."""
        if os.getpid() != self._pid:
            return
        origin = frame
        while frame is not None:  # the standard library and our own wrapper are not the caller
            name = frame.f_code.co_filename
            wrapper = frame.f_code.co_name == "__init__" and name.endswith("child_observer.py")
            if not (wrapper or name.startswith(self._stdlib) or name.startswith("<")):
                break
            frame = frame.f_back
        if frame is not None and frame.f_code.co_filename.startswith(self._own_code):
            return  # NovaFabric's own
        if event == "os.system":
            observed = False
        elif event == "subprocess.Popen":
            observed = observed_program(args[0], args[1], args[2], args[3], self._site) or (
                read_only_probe(args[0], args[1], args[2], args[3])
                and popen_without_preexec(origin)
            )
        else:
            observed = observed_program(args[0], args[1], None, args[2], self._site)
        if not observed:
            self.unobserved_child = True

    def _exclude(self, path: str, rule: str) -> None:
        with self._lock:
            if len(self._ruled) >= self._cap or len(path) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._ruled[path] = rule

    def _keep(self, path: str, *, database: bool = False) -> None:
        with self._lock:
            if database:
                self._databases.add(path)
            if path in self._writes or len(self._writes) < self._cap:
                self._writes[path] = time.monotonic_ns()
            if path in self._paths:
                return
            if len(self._paths) >= self._cap or len(path) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._paths.add(path)

    def _written(self, raw: Any, dir_fd: Any) -> None:
        """A change made without an ``open``: truncate, hard link, symbolic link."""
        if isinstance(raw, int):
            raw = os.readlink(f"/proc/self/fd/{raw}")
        path = self._target(raw, dir_fd)
        if path is not None and not any(_under(path, r) for r in self._skip):
            self._keep(path)

    def _connected(self, database: Any) -> None:
        """A SQLite connection that can write; SQLite's own writes raise no event."""
        text = os.fsdecode(database)
        if text.startswith("file:"):
            parts = urllib.parse.urlsplit(text)
            query = urllib.parse.parse_qs(parts.query)
            if query.get("mode") in (["memory"], ["ro"]) or query.get("immutable") == ["1"]:
                return
            text = urllib.parse.unquote(parts.path)
        if text in ("", ":memory:"):
            return
        path = _settled(text, follow=True)
        if not any(_under(path, r) for r in self._skip):
            self._keep(path, database=True)

    def _target(self, raw: Any, dir_fd: Any) -> str | None:
        text = os.fsdecode(raw)
        if not os.path.isabs(text) and isinstance(dir_fd, int) and dir_fd >= 0:
            try:
                text = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), text)
            except OSError as exc:
                if _raised_by_a_signal_handler(exc):
                    raise
                self.capped = True
                return None
        return _settled(text, follow=False)

    def _ignored(self, path: str) -> bool:
        return scope_rule(path) is not None or any(_under(path, r) for r in self._skip)

    def _renaming(self, args: tuple[Any, ...]) -> None:
        source, target = self._target(args[0], args[2]), self._target(args[1], args[3])
        if source is None or target is None or source == target:
            return
        moved = _stat(source, follow=False)
        if moved is None or (self._ignored(source) and self._ignored(target)):
            return
        folder = _stat(os.path.dirname(target), follow=True)
        if folder is None or folder.st_dev != moved.st_dev:
            return  # no such target directory, or the call fails (EXDEV): nothing moves
        move = (source, target, stat.S_ISDIR(moved.st_mode))
        with self._lock:
            if len(self._renames) >= self._cap or max(len(source), len(target)) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._renames.add(move)
            self._moved_away(*move)

    def _moved_away(self, source: str, target: str, is_dir: bool) -> None:
        """*source* no longer holds what was written there; a later write makes
        it hold again, and then this rename does not explain its absence. Called
        with the lock held."""
        def inside(path: str) -> bool:
            return path == source or (is_dir and path.startswith(source + "/"))

        now = time.monotonic_ns()
        self._left[source] = (now, is_dir)
        if is_dir:
            for p in [p for p in self._writes if inside(p)]:
                self._writes[target + p[len(source):]] = now
        else:
            self._writes[target] = now

    def _removing(self, args: tuple[Any, ...]) -> None:
        path = self._target(args[0], args[1])
        if path is None or self._ignored(path) or len(path) > MAX_PATH_CHARS:
            return
        there = _stat(path, follow=False) is not None
        with self._lock:
            kept = self._removed if there else self._remove_attempted
            if len(kept) >= self._cap:
                self.capped = self.capped or there
                return
            kept.add(path)

    def _opened(self, args: tuple[Any, ...]) -> None:
        path, flags = args[0], args[2]
        if isinstance(path, int):
            return
        decoded = os.fsdecode(path)
        text = _settled(decoded, follow=True)
        if _unnamed(flags):
            # No name, so nothing to compare: written and discarded.
            unnamed = os.path.join(text, UNNAMED_FILE)
            self._keep(unnamed)
            with self._lock:
                self._removed.add(unnamed)
            return
        there = _stat(text, follow=True)
        if there is not None and stat.S_ISDIR(there.st_mode):
            return  # no directory opens as a file: tempfile.TemporaryFile's opener
        if (
            isinstance(flags, int) and flags & os.O_TRUNC and not flags & os.O_EXCL
            and (os.access(text, os.W_OK) or _stat(text, follow=False) is None)
        ):
            with self._lock:  # empties what is there, or makes it: not left as found
                self._truncated.add(text)
        if not any(_under(text, r) for r in self._skip):
            self._keep(text)


def _report_writes_at_exit(observer: WriteObserver, events: Any, pid: int) -> None:
    if os.getpid() != pid:
        return  # a fork child inherited the handler; its parent reports
    observer.stop()
    events.emit(
        REPLAY_WRITES_EVENT, paths=observer.paths, capped=observer.capped,
        renamed=observer.renamed, removed=observer.removed,
        remove_attempted=observer.remove_attempted, forked=observer.forked,
        truncated=observer.truncated, unobserved_child=observer.unobserved_child,
    )


def install_write_observer(events: Any, events_path: str | None) -> WriteObserver | None:
    """Observe this process's writes; ``file_observer_installed`` now,
    ``files_written`` at interpreter exit. The event log's directory is skipped."""
    observer = WriteObserver([os.path.dirname(events_path)] if events_path else [])
    if not observer.install():
        return None
    events.emit(REPLAY_OBSERVER_EVENT)
    atexit.register(_report_writes_at_exit, observer, events, os.getpid())
    return observer


# ── environment propagation ──────────────────────────────────────────────────


def child_env(env: Any) -> dict[str, str] | None:
    """The environment a child should be started with so that it reports in.

    ``None`` means "leave the call as it is": not in a replay, the mapping is not
    plain ``str -> str`` (``bytes`` keys are left alone), or it already carries
    everything. Otherwise a **new** dict -- the caller's mapping is never
    modified: the replay's event log, site dir and ``role: child`` set, and the
    site dir prepended to ``PYTHONPATH`` (the child's own entries keep their
    order after it).
    """
    events = os.environ.get(OBSERVE_ENV)
    site = os.environ.get(SITE_ENV)
    if not events or not site:
        return None
    base = os.environ if env is None else env
    try:
        items = list(base.items())
    except Exception as exc:  # noqa: BLE001 -- not a mapping: leave it to Popen
        if _raised_by_a_signal_handler(exc):
            raise
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in items):
        return None
    new = dict(items)
    new[OBSERVE_ENV] = events
    new[SITE_ENV] = site
    new[ROLE_ENV] = "child"
    entries = [p for p in new.get("PYTHONPATH", "").split(os.pathsep) if p]
    if site not in entries:
        new["PYTHONPATH"] = os.pathsep.join([site, *entries])
    if new == dict(items):
        return None
    return new


#: Position of ``env`` in ``subprocess.Popen.__init__``'s parameters after
#: ``self`` (stable since Python 3.0: args, bufsize, executable, stdin, stdout,
#: stderr, preexec_fn, close_fds, shell, cwd, env).
_POPEN_ENV_POSITION = 10


#: Environment transforms applied, in order, to every child ``Popen`` starts:
#: :func:`child_env` (replay) and :func:`capture_child_env` (capture). Each takes
#: the child's env (``None`` = inherited) and returns a new dict or ``None``.
_PROPAGATORS: list[Any] = []


def _propagated_env(env: Any) -> Any:
    current, changed = env, False
    for propagate in list(_PROPAGATORS):
        new = propagate(current)
        if new is not None:
            current, changed = new, True
    return current if changed else None


def install_env_propagation(propagator: Any = None) -> bool:
    """Wrap ``subprocess.Popen.__init__`` once, so children get each registered
    propagator's environment (:func:`child_env` unless another is given)."""
    propagator = child_env if propagator is None else propagator
    if propagator not in _PROPAGATORS:
        _PROPAGATORS.append(propagator)
    try:
        import subprocess

        original = subprocess.Popen.__init__
        if getattr(original, "_nf_propagates_env", False):
            return True

        @functools.wraps(original)
        def __init__(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: N807
            try:
                if len(args) > _POPEN_ENV_POSITION:
                    new = _propagated_env(args[_POPEN_ENV_POSITION])
                    if new is not None:
                        args = (
                            *args[:_POPEN_ENV_POSITION], new, *args[_POPEN_ENV_POSITION + 1:]
                        )
                else:
                    new = _propagated_env(kwargs.get("env"))
                    if new is not None:
                        kwargs["env"] = new
            except Exception as exc:  # noqa: BLE001 -- never break the workload's spawn
                if _raised_by_a_signal_handler(exc):
                    raise
            _IN_POPEN.depth = getattr(_IN_POPEN, "depth", 0) + 1
            try:
                original(self, *args, **kwargs)
            finally:
                _IN_POPEN.depth -= 1

        __init__._nf_propagates_env = True  # type: ignore[attr-defined]
        subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]
    except Exception:  # noqa: BLE001 -- observation must never break the workload
        return False
    return True


# ── capture side (``nova capture``, local runner) ────────────────────────────

#: Set by the capture main process for a child whose environment lost
#: ``NOVAFABRIC_CAPSULE_DIR``: the capsule its observe-only bootstrap hands off to.
CAPTURE_OBSERVE_ENV = "NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR"
#: The capture site directory (the hook loader + this module's copy).
CAPTURE_SITE_ENV = "NOVAFABRIC_CAPTURE_SITE_DIR"
#: What makes the full capture hooks activate (``runners/_sitecustomize.py``).
CAPSULE_ENV = "NOVAFABRIC_CAPSULE_DIR"
#: The workload-side hand-off ``collect_file_effects`` merges (duplicated from
#: ``capture/file_effects.py``: ``HANDOFF_PREFIX``, ``_STARTED_SUFFIX``, ``_DONE_SUFFIX``).
HANDOFF_PREFIX = ".file-effects.workload."
_STARTED_SUFFIX = ".started"
_DONE_SUFFIX = ".json"

#: The capture targets of this process: ``(capsule dir, site dir)``.
_CAPTURE: dict[str, str] = {}


def capture_child_env(env: Any) -> dict[str, str] | None:
    """As :func:`child_env`, for ``nova capture``: a child whose environment lacks
    ``NOVAFABRIC_CAPSULE_DIR`` (the full hooks would not load) gets the capsule to
    hand its writes off to and the capture site dir first on ``PYTHONPATH``. A
    child that inherits the capture environment is left alone (``None``)."""
    capsule, site = _CAPTURE.get("capsule"), _CAPTURE.get("site")
    if not capsule or not site:
        return None
    base = os.environ if env is None else env
    try:
        items = list(base.items())
    except Exception as exc:  # noqa: BLE001 -- not a mapping: leave it to Popen
        if _raised_by_a_signal_handler(exc):
            raise
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in items):
        return None
    new = dict(items)
    if new.get(CAPSULE_ENV):
        return None
    new[CAPTURE_OBSERVE_ENV] = capsule
    new[CAPTURE_SITE_ENV] = site
    entries = [p for p in new.get("PYTHONPATH", "").split(os.pathsep) if p]
    if site not in entries:
        new["PYTHONPATH"] = os.pathsep.join([site, *entries])
    if new == dict(items):
        return None
    return new


def start_capture_propagation(capsule_dir: str, site_dir: str) -> bool:
    """In the captured main process: make stripped-environment Python children
    load the observe-only bootstrap (:func:`bootstrap_capture_child`)."""
    _CAPTURE["capsule"], _CAPTURE["site"] = capsule_dir, site_dir
    return install_env_propagation(capture_child_env)


def _dir_identity(path: str) -> tuple[int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None


def _write_handoff(capsule_dir: str, identity: tuple[int, int], name: str, data: bytes) -> bool:
    """Create *name* in the capsule dir, following no link: the directory is
    opened ``O_NOFOLLOW`` and must still be the one first seen; the file is
    created exclusively (``O_EXCL | O_NOFOLLOW``). Fail-open: ``False``."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    try:
        dfd = os.open(capsule_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow | cloexec)
    except OSError:
        return False
    try:
        st = os.fstat(dfd)
        if (st.st_dev, st.st_ino) != identity:
            return False
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow | cloexec, 0o666, dir_fd=dfd
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        return True
    except OSError:
        return False
    finally:
        os.close(dfd)


def _hand_off_at_exit(
    observer: WriteObserver, capsule_dir: str, identity: tuple[int, int], pid: int
) -> None:
    if os.getpid() != pid:
        return  # a fork child inherited the handler; its parent hands off
    observer.stop()
    payload = json.dumps({
        "pid": pid, "paths": observer.paths, "capped": observer.capped,
        "renamed": observer.renamed, "removed": observer.removed,
        "ruled": observer.ruled, "databases": observer.databases,
        "writes": observer.writes, "left": observer.left, "forked": observer.forked,
        "unobserved_child": observer.unobserved_child,
    })
    _write_handoff(
        capsule_dir, identity, f"{HANDOFF_PREFIX}{pid}{_DONE_SUFFIX}",
        payload.encode("utf-8") + b"\n",
    )


def bootstrap_capture_child(site_file: str) -> None:
    """Entry point of a captured child whose environment lost the capture hooks.

    Records only its opens-for-write, through the same hand-off files the full
    hooks write (``.started`` now, ``.json`` with the paths at interpreter exit),
    so ``collect_file_effects`` merges them like any other process's -- and a
    child that dies without handing off makes the record incomplete. No model,
    tool or network records: those need the full hooks. Writes nothing to stdout;
    the loader runs the shadowed ``sitecustomize`` afterwards.
    """
    capsule_dir = os.environ.get(CAPTURE_OBSERVE_ENV, "")
    identity = _dir_identity(capsule_dir) if capsule_dir else None
    if identity is None:
        return  # a link or not a directory: write nothing through it
    pid = os.getpid()
    if not _write_handoff(capsule_dir, identity, f"{HANDOFF_PREFIX}{pid}{_STARTED_SUFFIX}", b""):
        return
    observer = WriteObserver([])  # a workload write in the capsule dir is a write too
    if not observer.install():
        return
    atexit.register(_hand_off_at_exit, observer, capsule_dir, identity, pid)
    _CAPTURE["capsule"] = capsule_dir
    _CAPTURE["site"] = os.environ.get(CAPTURE_SITE_ENV) or os.path.dirname(
        os.path.abspath(site_file)
    )
    install_env_propagation(capture_child_env)


#: What ``multiprocessing`` (spawn, forkserver, resource tracker) and loky run in the
#: processes they start through ``_posixsubprocess.fork_exec``. That call raises no audit
#: event, so their parent counted no ``child_process``: such a child must not be set off
#: against another program that was counted and did not report in.
_UNANNOUNCED_CODE = (
    "from multiprocessing.spawn import spawn_main",
    "from multiprocessing.forkserver import main",
    "import sys; from multiprocessing.forkserver import main",
    "from multiprocessing.resource_tracker import main",
    "from joblib.externals.loky.backend.resource_tracker import main",
    "from loky.backend.resource_tracker import main",
)
_UNANNOUNCED_MODULE_SUFFIX = "loky.backend.popen_loky_posix"


def _started_unannounced(argv: Any) -> bool:
    """Whether *argv* (``sys.orig_argv``) is one of the launchers above."""
    return any(
        str(a).startswith(_UNANNOUNCED_CODE) or str(a).endswith(_UNANNOUNCED_MODULE_SUFFIX)
        for a in list(argv)[1:]
    )


def start_tree_observation(events: Any, *, observer: str) -> None:
    """Record this process as observed and make its children report in too.

    Emits ``observer_started`` (``role`` from the environment: ``root`` for the
    process the engine started, else ``child``), then marks the environment so
    every descendant is a ``child``, wraps ``Popen`` (:func:`child_env`) and
    registers a fork hook: a fork child that stays Python is observed by the
    observers it inherited and says so (``role: fork``); one that then execs is
    revoked by its ``child_process_exec`` event.
    """
    role = "root" if os.environ.get(ROLE_ENV) == "root" else "child"
    unannounced = role == "child" and _started_unannounced(getattr(sys, "orig_argv", []))
    events.emit(
        "observer_started", role=role, ppid=os.getppid(), observer=observer,
        **({"unannounced": True} if unannounced else {}),
    )
    os.environ[ROLE_ENV] = "child"
    install_env_propagation(child_env)

    def _after_fork_in_child() -> None:
        if getattr(_IN_POPEN, "depth", 0):
            return  # Popen's own fork (preexec_fn): it execs at once, counted already
        events.emit("observer_started", role="fork", ppid=os.getppid(), observer=observer)

    try:
        os.register_at_fork(after_in_child=_after_fork_in_child)
    except Exception:  # noqa: BLE001 -- e.g. a platform without fork
        pass


def _chain_shadowed_sitecustomize(own_dir: str) -> None:
    """Run the ``sitecustomize`` this replay's site dir shadows (e.g. a tracer's
    bootstrap on the child's own ``PYTHONPATH``), as Python would have."""
    import importlib.machinery
    import importlib.util

    own = os.path.realpath(own_dir)
    paths = [p for p in sys.path if os.path.realpath(p or os.curdir) != own]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", paths)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


def bootstrap_child(site_file: str) -> None:
    """Entry point of a child whose environment lost the replay dispatcher.

    Observes only -- file writes, sockets and child processes -- and serves nothing: the
    capsule's recorded answers belong to the processes that recorded them.
    Writes nothing to stdout (an MCP stdio server speaks its protocol there).
    """
    events_path = os.environ.get(EVENTS_ENV) or os.environ.get(OBSERVE_ENV)
    events = EventLog(events_path)
    # First, so every write the workload makes is seen (ADR-0321 amendment).
    install_write_observer(events, events_path)
    if SocketObserver(events).install():
        events.emit("network_observer_installed")
    NativeTransportObserver(events).install()
    NativeLibraryObserver(events).install()
    if ProcessObserver(events).install():
        events.emit("process_observer_installed")
    start_tree_observation(events, observer="child-bootstrap")
    try:
        _chain_shadowed_sitecustomize(os.path.dirname(os.path.abspath(site_file)))
    except Exception as exc:  # noqa: BLE001 -- the shadowed one failed, as it would have
        print(f"[novafabric] sitecustomize shadowed by the replay failed: {exc}", file=sys.stderr)
