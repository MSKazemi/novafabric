"""Run knowledge-graph operations outside the calling process.

A damaged Kuzu store, or two ``Database`` objects on one store in one process,
ends the process with a segmentation fault that Python cannot catch. A long-lived
server therefore never opens the store: :class:`IsolatedKG` starts one
:mod:`novafabric.kg.worker` process per operation and runs them one at a time.

A worker that cannot be started, dies, hangs, uses more memory than
:mod:`novafabric.kg.worker_memory` allows, or cannot open the store pauses the
graph: calls are refused for a time that doubles with each failure in a row, up to
a cap, and the first call after the pause tries again. After
:data:`CRASH_LOOP_LIMIT` failures in a row the graph stays off until the server
restarts. A call that returns a result ends the streak. A store locked by another
process is only busy, and an operation that raises inside the worker fails only
that call; neither counts as a failure.

A worker that dies, hangs or takes too much memory while it ingests one capsule says
something about that capsule, not about the graph, if a new worker can still write to the
store. The capsule is then left out and nothing is counted, so no capsule can turn the
graph off for the others. If the new worker cannot write, it is a failure like any other.

One death is not a failure: a write that had finished when closing the store
crashed, or took too much memory. A store damaged by two ``Database`` objects in
one process (as before 0.115.0) can do that on every write, in the checkpoint Kuzu
runs on close, with every commit already synced to its log. New workers, at most
:data:`CLOSE_CHECK_ATTEMPTS`, then read the store; if one can, the write's result
stands and the graph stays on. The crash is logged and counted for ``nova doctor``.

:class:`IsolatedGraphQuery` runs the same workers on temporary graphs, where a
failure fails only its own call.
"""
from __future__ import annotations

import json
import logging
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from novafabric._command_line import nova_command
from novafabric.kg.close_crashes import record_close_crash
from novafabric.kg.worker_memory import (
    BATCH_SHARE,
    MAX_MEMORY_ENV,
    resident_mb,
    resolve_max_memory_mb,
)

logger = logging.getLogger(__name__)

#: ``-P``: the current directory is not an import location for the worker.
#: ``faulthandler``: a segmentation fault writes the Python stack to stderr, which
#: the worker shares with the server, so a crash says which call it was in.
WORKER_COMMAND: tuple[str, ...] = (
    sys.executable, "-P", "-X", "faulthandler", "-m", "novafabric.kg.worker",
)

#: A worker silent for this long (no capsule finished, no reply) is stopped.
IDLE_TIMEOUT_S = 300.0
#: The wait between two looks at a worker's memory. A runaway close took over 400 MB
#: a second, so this lets it pass the limit by some tens of MB.
MEMORY_CHECK_S = 0.1
#: How long a caller waits for the operation ahead of it.
WAIT_TIMEOUT_S = 30.0
#: How long :meth:`IsolatedKG.stop` lets a worker finish before killing it.
STOP_GRACE_S = 10.0
#: The pause after a failed worker; doubled by each failure in a row.
CLOSE_CRASH_RETRY_S = 60.0
#: The longest that pause grows to.
CLOSE_CRASH_RETRY_MAX_S = 3600.0
#: Failures in a row before the graph stays off until the server restarts.
CRASH_LOOP_LIMIT = 5
#: Workers started, one after the other, to read a store whose close crashed.
CLOSE_CHECK_ATTEMPTS = 3
#: The wait between two of them.
CLOSE_CHECK_PAUSE_S = 0.5

#: Logged with the store's path four times: never part of a caller-safe text.
_RECOVERY = (
    "If this keeps happening, stop the server, move (do not delete) %s, %s.wal, "
    "%s.shadow and ingest_tracker.db* from the same folder somewhere safe, then run "
    "`%s` and start the server again to rebuild the graph from your capsules."
)


def _recovery_args(db_path: Path) -> tuple[Path, Path, Path, str]:
    """What :data:`_RECOVERY` is filled with; the command is quoted for a shell."""
    command = nova_command("nova kg init", options=[("--path", db_path)])
    return db_path, db_path, db_path, command


class KGWorkerError(RuntimeError):
    """A knowledge-graph operation did not produce a result."""


class KGBusyError(KGWorkerError):
    """The store or the worker slot is in use; try again. The text is caller-safe."""


class KGUnavailableError(KGWorkerError):
    """The knowledge graph is disabled. The text is caller-safe."""


class KGOpError(KGWorkerError):
    """The operation raised inside the worker. The text may quote the exception."""


class KGCapsuleError(KGWorkerError):
    """Ingesting :attr:`capsule` ended the worker; the graph is fine. Caller-safe text."""

    def __init__(self, capsule: str, why: str) -> None:
        super().__init__(why)
        self.capsule = capsule


def _describe_exit(code: int) -> str:
    if code < 0:
        try:
            return f"was killed by {signal.Signals(-code).name}"
        except ValueError:
            return f"was killed by signal {-code}"
    return f"exited with status {code} without a result"


def _describe_store(db_path: Path) -> str:
    """The sizes of the store's files, to record the conditions of a failure."""
    sizes = []
    for suffix in ("", ".wal", ".shadow"):
        path = db_path.with_name(db_path.name + suffix)
        try:
            sizes.append(f"{path.name} {path.stat().st_size} bytes")
        except OSError:
            continue  # absent, or not readable: leave it out, never fail the report
    return ", ".join(sizes) or "none"


@dataclass(frozen=True)
class _Exchange:
    """What one worker process said, and how it ended."""

    reply: dict[str, Any] | None  # its ``result`` or ``error``
    closing: dict[str, Any] | None  # its ``closing`` message
    during: str
    capsule: str | None  # the directory it was ingesting when it ended
    items: list[dict[str, Any]]  # the outcomes of the capsules before that one
    code: int
    timed_out: bool
    idle_timeout: float
    over_memory_mb: int | None  # the limit it was stopped for, if it was

    @property
    def died(self) -> str:
        return self.end(self.during)

    def end(self, during: str = "") -> str:
        """How it ended, in caller-safe words."""
        if self.over_memory_mb is not None:
            return (
                f"the worker used more than {self.over_memory_mb} MiB of memory "
                f"({MAX_MEMORY_ENV}){during} and was stopped"
            )
        if self.timed_out:
            return (
                f"the worker did not respond for {self.idle_timeout:g}s{during} "
                "and was stopped"
            )
        return f"the worker {_describe_exit(self.code)}{during}"


class IsolatedKG:
    """Serialised, crash-contained access to a knowledge-graph store."""

    def __init__(
        self,
        *,
        command: tuple[str, ...] | None = None,
        idle_timeout: float = IDLE_TIMEOUT_S,
        wait_timeout: float = WAIT_TIMEOUT_S,
        stop_grace: float | None = None,
        close_crash_retry_s: float | None = None,
        close_crash_retry_max_s: float | None = None,
        crash_loop_limit: int | None = None,
        max_memory_mb: int | None = None,
    ) -> None:
        """Raises KGWorkerMemoryConfigError for an unusable ``NOVAFABRIC_KG_WORKER_MAX_MB``."""
        self._command = command or WORKER_COMMAND
        self._crash_loop_limit = (
            CRASH_LOOP_LIMIT if crash_loop_limit is None else crash_loop_limit
        )
        self._max_memory_mb = (
            resolve_max_memory_mb() if max_memory_mb is None else max_memory_mb
        )
        self._idle_timeout = idle_timeout
        self._wait_timeout = wait_timeout
        self._stop_grace = STOP_GRACE_S if stop_grace is None else stop_grace
        self._slot = threading.Lock()  # one worker, so one open store, at a time
        self._proc: subprocess.Popen[bytes] | None = None
        self._stopping = False
        self._close_retry = (
            CLOSE_CRASH_RETRY_S if close_crash_retry_s is None else close_crash_retry_s
        )
        self._close_retry_max = (
            CLOSE_CRASH_RETRY_MAX_S
            if close_crash_retry_max_s is None
            else close_crash_retry_max_s
        )
        self._reason: str | None = None
        self._retry_at: float | None = None  # monotonic; set only for a pause, never a latch
        self._failures = 0  # failures in a row; a success resets it

    @property
    def disabled_reason(self) -> str | None:
        """Why the graph is off, or None: it works, or a pause is over and the next call retries."""
        if self._retry_at is not None and time.monotonic() >= self._retry_at:
            return None
        return self._reason

    def start(self) -> None:
        """Accept operations again after :meth:`stop`."""
        self._stopping = False

    def stop(self) -> None:
        """End the running worker, if any, and do not start another.

        Closing its stdin asks it to finish what it is writing and close the
        store; one still running after the grace period is killed. Blocks until
        the process is gone, so no worker outlives the server.
        """
        self._stopping = True
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=self._stop_grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def call(
        self,
        db_path: str | Path,
        op: str,
        args: dict[str, Any] | None = None,
        *,
        wait_timeout: float | None = None,
    ) -> Any:
        """Run *op* on the store at *db_path* in a worker and return its result.

        Blocking: call it off an event loop. An ``ingest`` can answer for only the
        first of its ``dirs``, to free its memory: ask again for the rest. If one of them
        ended the worker, the last item is about that one: it has ``left_out`` set and
        the reason as ``error``. *wait_timeout* replaces how long to wait for the
        operation ahead.

        Raises:
            KGUnavailableError: the knowledge graph is disabled, now or before.
            KGBusyError: the store is locked, or another operation is running.
            KGOpError: the operation failed; the worker and store are fine.
            KGCapsuleError: the capsule of an ``ingest_capsule`` ended the worker.
            ImportError: Kuzu is not installed.
        """
        self._check_available()
        wait = self._wait_timeout if wait_timeout is None else wait_timeout
        if not self._slot.acquire(timeout=max(wait, 0.0)):
            raise KGBusyError("another knowledge-graph operation is still running")
        try:
            self._check_available()  # the operation ahead may have disabled it
            request = {
                "op": op,
                "path": str(db_path),
                "args": args or {},
                "batch_memory_mb": self._max_memory_mb // BATCH_SHARE,
            }
            return self._run(Path(db_path), request)
        finally:
            self._proc = None
            self._slot.release()

    def _check_available(self) -> None:
        reason = self.disabled_reason
        if reason is not None:
            raise KGUnavailableError(reason)
        if self._stopping:
            raise KGBusyError("the server is shutting down")

    def _exchange(self, request: dict[str, Any]) -> _Exchange:
        """Run one worker to its end. Raises OSError if it cannot be started."""
        # Its own session, so Ctrl-C at the terminal does not interrupt a
        # write: the server stops it through stdin instead.
        proc = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        self._proc = proc
        last_output = time.monotonic()
        finished = threading.Event()
        timed_out = threading.Event()
        over_memory = threading.Event()

        def _watchdog() -> None:
            while not finished.wait(min(MEMORY_CHECK_S, self._idle_timeout)):
                if time.monotonic() - last_output > self._idle_timeout:
                    timed_out.set()
                    proc.kill()
                    return
                used = resident_mb(proc.pid)
                # poll(): the id of a process that is gone may belong to another one.
                if used is not None and used > self._max_memory_mb and proc.poll() is None:
                    over_memory.set()
                    proc.kill()
                    return

        threading.Thread(target=_watchdog, daemon=True, name="nova-kg-watchdog").start()
        reply: dict[str, Any] | None = None
        closing: dict[str, Any] | None = None
        during = ""
        capsule: str | None = None
        items: list[dict[str, Any]] = []
        try:
            try:
                proc.stdin.write(json.dumps(request).encode() + b"\n")
                proc.stdin.flush()
                if self._stopping:  # stop() ran before it could see this process
                    proc.stdin.close()
            except (OSError, ValueError):
                pass  # it already exited, or stop() closed stdin: read what it says
            for line in proc.stdout:
                last_output = time.monotonic()
                try:
                    message = json.loads(line)
                    kind = message["type"]
                except (ValueError, KeyError, TypeError):
                    continue
                if kind == "log":
                    _relay(message)
                elif kind == "progress":
                    during = f" while ingesting capsule {message['item']}"
                    capsule = message.get("dir")
                elif kind == "item":
                    items.append(message["item"])
                    during, capsule = "", None
                elif kind == "closing":
                    closing, during, capsule = message, " while closing the store", None
                else:
                    reply = message
            code = proc.wait()
        finally:
            finished.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
        return _Exchange(
            reply, closing, during, capsule, items, code, timed_out.is_set(),
            self._idle_timeout,
            self._max_memory_mb if over_memory.is_set() else None,
        )

    def _run(self, db_path: Path, request: dict[str, Any]) -> Any:
        try:
            done = self._exchange(request)
        except OSError as exc:
            self._pause(db_path, "the worker process could not be started", str(exc))
        reply = done.reply
        if reply is not None and reply["type"] == "result":
            self._reason, self._retry_at, self._failures = None, None, 0
            return reply["value"]
        if reply is not None:
            error, detail = reply["kind"], reply["message"]
            if error == "busy":
                raise KGBusyError("the store is locked by another process")
            if error == "import":
                raise ImportError(detail)
            if error == "open":
                self._pause(db_path, "the store could not be opened", detail)
            raise KGOpError(detail)
        if done.capsule is not None and not self._stopping:
            self._check_after_capsule(db_path, request, done.died)
            self._reason, self._retry_at, self._failures = None, None, 0
            if request["op"] != "ingest":
                raise KGCapsuleError(done.capsule, done.end())
            left_out = {"dir": done.capsule, "error": done.end(), "left_out": True}
            return {"items": [*done.items, left_out], "stopped": False}
        if done.timed_out:
            self._pause(db_path, done.died)
        crashed = done.code < 0 and not self._stopping  # stop() kills a slow worker itself
        if crashed and done.closing is not None and "value" in done.closing:
            self._check_after_close_crash(db_path, done.died)
            self._reason, self._retry_at, self._failures = None, None, 0
            return done.closing["value"]
        self._pause(db_path, done.died)

    def _check_after_capsule(self, db_path: Path, request: dict[str, Any], died: str) -> None:
        """Return if a new worker can write to the store; raise if not.

        A worker also dies in a capsule because of a damaged store or a machine without
        memory. Then no capsule is to blame, and leaving out one after the other would
        empty the graph.
        """
        try:
            check = self._exchange({**request, "op": "check_writable", "args": {}})
        except OSError as exc:
            self._pause(db_path, "the worker process could not be started", str(exc))
        reply = check.reply or {}
        if reply.get("type") == "result":
            return
        if reply.get("kind") == "busy":
            raise KGBusyError("the store is locked by another process")
        if self._stopping:
            raise KGBusyError("the server is shutting down")
        if not reply and check.closing is not None and "value" in check.closing:
            self._check_after_close_crash(db_path, check.died)
            return
        self._pause(
            db_path,
            f"{died}, and a new worker could not write to the store",
            str(reply.get("message") or check.died),
        )

    def _check_after_close_crash(self, db_path: Path, died: str) -> None:
        """Return if a new worker can read the store; raise if none can.

        The write had committed, but a damaged store can also crash or refuse to
        open while its log is replayed: then the graph is paused as for any failure.
        """
        count = record_close_crash(db_path)
        sizes = _describe_store(db_path)
        problem, busy = "", False
        for attempt in range(1, CLOSE_CHECK_ATTEMPTS + 1):
            if attempt > 1:
                time.sleep(CLOSE_CHECK_PAUSE_S)
            if self._stopping:
                raise KGBusyError("the server is shutting down")
            try:
                check = self._exchange({"op": "status", "path": str(db_path), "args": {}})
            except OSError as exc:
                problem, busy = str(exc), False
                continue
            reply = check.reply or {}
            value = reply.get("value")
            if isinstance(value, dict) and value.get("store_health") == "ok":
                logger.error(
                    "Knowledge graph: %s, after its work was committed. A new worker read "
                    "the store (try %d of %d), so the work is kept and the graph stays on. "
                    "Crashes while closing this store so far: %s. The store may be damaged. "
                    "Store files after the crash: %s. " + _RECOVERY,
                    died, attempt, CLOSE_CHECK_ATTEMPTS,
                    "unknown" if count is None else count, sizes,
                    *_recovery_args(db_path),
                )
                return
            busy = reply.get("kind") == "busy"
            problem = str(
                reply.get("message")
                or (isinstance(value, dict) and value.get("error"))
                or check.died
            )
        if busy:  # the answer is unknown, not bad
            raise KGBusyError("the store is locked by another process")
        self._pause(
            db_path,
            f"{died}, and {CLOSE_CHECK_ATTEMPTS} new workers could not read the store",
            problem,
        )

    def _pause(self, db_path: Path, why: str, detail: str = "") -> NoReturn:
        """A failed worker: pause the graph for a growing time, or latch it off.

        Each failure in a row doubles the pause, up to the cap. At the crash-loop
        limit the graph stays off until the server restarts, so a store that
        never opens cannot cost a worker process per request forever.
        """
        delay = min(self._close_retry * 2**self._failures, self._close_retry_max)
        self._failures += 1
        logger.error("Knowledge graph store files after the failure: %s.",
                     _describe_store(db_path))
        if self._failures >= self._crash_loop_limit:
            self._retry_at = None
            self._reason = (
                f"Knowledge graph disabled until the server restarts: {why}, "
                f"{self._failures} failures in a row."
            )
            logger.error(
                "%s%s The server keeps running. " + _RECOVERY,
                self._reason, f" Detail: {detail}." if detail else "",
                *_recovery_args(db_path),
            )
            raise KGUnavailableError(self._reason)
        self._retry_at = time.monotonic() + delay
        self._reason = (
            f"Knowledge graph paused: {why}. It is tried again in {delay:g}s "
            "without restarting the server."
        )
        logger.error(
            "%s%s Failure %d in a row; the pause grows with each one. The server keeps "
            "running. " + _RECOVERY,
            self._reason, f" Detail: {detail}." if detail else "", self._failures,
            *_recovery_args(db_path),
        )
        raise KGUnavailableError(self._reason)


class IsolatedGraphQuery(IsolatedKG):
    """The same workers, for a temporary graph that lives for one request.

    Such a store is built from the request's own input and removed after it, so a
    worker that dies says nothing about the next request: nothing is paused and no
    rebuild is advised. Calls still run one at a time.
    """

    def _pause(self, db_path: Path, why: str, detail: str = "") -> NoReturn:
        message = f"the graph query gave no result: {why}."
        logger.error("%s%s The server keeps running.", message,
                     f" Detail: {detail}." if detail else "")
        raise KGUnavailableError(message)


def _relay(message: dict[str, Any]) -> None:
    """Log a worker's record here, under the logger that wrote it."""
    log = logging.getLogger(str(message.get("logger", __name__)))
    level = int(message.get("level", logging.INFO))
    if log.isEnabledFor(level):
        log.log(level, "%s", message.get("message", ""))
