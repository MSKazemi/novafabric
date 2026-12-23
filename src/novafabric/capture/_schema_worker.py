"""Time-bounded evaluation of a schema read from a stored capsule.

Some schemas take practically forever to evaluate, and evaluation cannot be
interrupted from a thread of the same process (signal alarms reach only the main
thread). So a capsule's schema is evaluated in a child process that is killed at
the deadline. A check that does not finish raises :class:`SchemaCheckNotRun`; it
never yields a verdict.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from types import TracebackType
from typing import IO, Any

#: Seconds one payload may take against one schema.
CHECK_TIMEOUT_SECONDS = 5.0
#: Seconds all checks of one pass over a capsule may take together, counting
#: every start and restart of the child.
PASS_BUDGET_SECONDS = 60.0
#: Seconds the child may take to start.
STARTUP_TIMEOUT_SECONDS = 30.0
#: Bytes of schema files whose parsed form one pass keeps.
MAX_KEPT_SCHEMA_BYTES = 8 * 1_048_576
BUDGET_USED_UP = "the time budget for this capsule is used up"

# ``sys`` is built in, so nothing is imported before the parent's path replaces
# the child's (which would otherwise start with the working directory).
_BOOTSTRAP = (
    "import sys; sys.path[:] = sys.argv[1:]; "
    "from novafabric.capture._schema_worker import main; main()"
)


class SchemaCheckNotRun(Exception):
    """The check did not finish, so the payload has no verdict."""


def _pump(stream: IO[str], lines: queue.Queue[str]) -> None:
    for line in stream:
        lines.put(line)
    lines.put("")  # end of stream: the child is gone


class SchemaSandbox:
    """One child process for the checks of one pass; started on first use.

    It also carries the pass's time budget and the schemas the pass has loaded.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str] = queue.Queue()
        self._spent = 0.0
        self._kept: dict[str, Any] = {}
        self._kept_bytes = 0

    @property
    def out_of_time(self) -> bool:
        return self._spent >= PASS_BUDGET_SECONDS

    def charge(self, seconds: float) -> None:
        """Count work done for this pass outside the child against its budget."""
        self._spent += seconds

    def kept(self, ref: str) -> Any:
        """What :meth:`keep` stored for *ref*, or None."""
        return self._kept.get(ref)

    def keep(self, ref: str, loaded: Any, size: int) -> None:
        """Remember *loaded* for *ref*; *size* is what it holds of the schema file."""
        if self._kept_bytes + size <= MAX_KEPT_SCHEMA_BYTES:
            self._kept[ref] = loaded
            self._kept_bytes += size

    def __enter__(self) -> SchemaSandbox:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.kill()
        proc.wait()
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass  # unflushed input to a child that is already gone

    def _receive(self, timeout: float) -> str:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise SchemaCheckNotRun(f"it did not finish within {timeout:.1f}s") from None
        if not line:
            self.close()
            raise SchemaCheckNotRun("the validation process stopped unexpectedly")
        return line

    def _start(self, timeout: float) -> subprocess.Popen[str]:
        if self._proc is None:
            self._lines = queue.Queue()
            self._proc = subprocess.Popen(
                [sys.executable, "-c", _BOOTSTRAP, *(p for p in sys.path if p)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
            )
            assert self._proc.stdout is not None
            threading.Thread(
                target=_pump, args=(self._proc.stdout, self._lines), daemon=True
            ).start()
            self._receive(timeout)  # the ready line
        return self._proc

    def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        """Run one check in the child and return its reply.

        Raises:
            SchemaCheckNotRun: out of time, or the child could not do the work.
        """
        if self.out_of_time:
            raise SchemaCheckNotRun(BUDGET_USED_UP)
        started = time.monotonic()
        try:
            # Before the child is touched: a schema too deep to send must not
            # cost a healthy child, and with it another start.
            body = json.dumps(request)
            proc = self._start(
                min(STARTUP_TIMEOUT_SECONDS, PASS_BUDGET_SECONDS - self._spent)
            )
            remaining = PASS_BUDGET_SECONDS - self._spent - (time.monotonic() - started)
            if remaining <= 0:
                raise SchemaCheckNotRun(BUDGET_USED_UP)
            timeout = min(CHECK_TIMEOUT_SECONDS, remaining)
            assert proc.stdin is not None
            proc.stdin.write(f'{{"limit_seconds": {timeout}, "request": {body}}}\n')
            proc.stdin.flush()
            reply = json.loads(self._receive(timeout))
        except RecursionError as exc:
            # From the serialisation (the child is untouched) or from a reply.
            raise SchemaCheckNotRun(f"{type(exc).__name__}: {exc}") from exc
        except (OSError, ValueError) as exc:
            self.close()
            raise SchemaCheckNotRun(f"{type(exc).__name__}: {exc}") from exc
        finally:
            self._spent += time.monotonic() - started
        if not isinstance(reply, dict):
            raise SchemaCheckNotRun("the validation process sent no verdict")
        return reply


def _answer(line: str | bytes) -> dict[str, Any]:
    """The reply to one request line; a line too deep to parse is not fatal."""
    from novafabric.capture.schema_validation import _evaluate

    try:
        message = json.loads(line)
    except (ValueError, RecursionError) as exc:
        return {"aborted": f"({type(exc).__name__}): the request cannot be read"}
    if hasattr(signal, "alarm"):
        # If the parent dies it cannot kill us: the default SIGALRM action does.
        signal.alarm(int(message["limit_seconds"]) + 5)
    try:
        return _evaluate(**message["request"])
    finally:
        if hasattr(signal, "alarm"):
            signal.alarm(0)


def main() -> None:
    """Child process: answer one JSON request per input line."""
    import novafabric.capture.schema_validation  # noqa: F401 — part of start-up

    replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # nothing else may write into the reply stream
    print("ready", file=replies, flush=True)
    for line in sys.stdin.buffer:
        print(json.dumps(_answer(line)), file=replies, flush=True)
