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
#: Seconds all checks of one pass over a capsule may take together.
PASS_BUDGET_SECONDS = 60.0
#: Seconds the child may take to start.
STARTUP_TIMEOUT_SECONDS = 30.0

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
    """One child process for the checks of one pass; started on first use."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str] = queue.Queue()
        self._spent = 0.0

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

    def _start(self) -> subprocess.Popen[str]:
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
            self._receive(STARTUP_TIMEOUT_SECONDS)  # the ready line
        return self._proc

    def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        """Run one check in the child and return its reply.

        Raises:
            SchemaCheckNotRun: out of time, or the child could not do the work.
        """
        remaining = PASS_BUDGET_SECONDS - self._spent
        if remaining <= 0:
            raise SchemaCheckNotRun("the time budget for this capsule is used up")
        timeout = min(CHECK_TIMEOUT_SECONDS, remaining)
        try:
            line = json.dumps({**request, "limit_seconds": timeout}) + "\n"
            proc = self._start()
            started = time.monotonic()
            try:
                assert proc.stdin is not None
                proc.stdin.write(line)
                proc.stdin.flush()
                reply = json.loads(self._receive(timeout))
            finally:
                self._spent += time.monotonic() - started
        except (OSError, ValueError, RecursionError) as exc:
            self.close()
            raise SchemaCheckNotRun(f"{type(exc).__name__}: {exc}") from exc
        if not isinstance(reply, dict):
            raise SchemaCheckNotRun("the validation process sent no verdict")
        return reply


def main() -> None:
    """Child process: answer one JSON request per input line."""
    from novafabric.capture.schema_validation import _evaluate

    replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # nothing else may write into the reply stream
    print("ready", file=replies, flush=True)
    for line in sys.stdin.buffer:
        request = json.loads(line)
        limit = request.pop("limit_seconds")
        if hasattr(signal, "alarm"):
            # If the parent dies it cannot kill us: the default SIGALRM action does.
            signal.alarm(int(limit) + 5)
        print(json.dumps(_evaluate(**request)), file=replies, flush=True)
        if hasattr(signal, "alarm"):
            signal.alarm(0)
