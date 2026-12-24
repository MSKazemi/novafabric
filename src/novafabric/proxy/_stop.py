"""Stop signals, shared by ``nova mcp-proxy`` and ``nova api-proxy``: a proxy that is told
to stop first records the calls still open.
"""
from __future__ import annotations

import signal
import subprocess
import threading
from types import FrameType
from typing import Any

#: After a signal, how long the upstream has to exit before it is killed, and how long
#: its output is still read; also how long an HTTP proxy waits for the pieces it is
#: passing on, all requests together. Short: an MCP client that stops a server follows SIGTERM
#: with SIGKILL after about two seconds, and the records must be written before that.
STOP_GRACE_SECONDS = 1.0
STOP_DRAIN_SECONDS = 0.5


class _Stopped(BaseException):
    """A stop signal arrived while the proxy was running."""


class StopSignals:
    """SIGINT, SIGTERM and SIGHUP end the session instead of the process.

    The default action killed the proxy where it stood: the calls still open left no
    record and the upstream server was left running. Only the main thread can set
    handlers; elsewhere this does nothing. A signal the parent ignores stays ignored.
    """

    def __init__(self) -> None:
        self.received = 0
        self._waiting = False
        self._previous: dict[int, Any] = {}

    def __enter__(self) -> "StopSignals":
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                number = getattr(signal, name, None)
                if number is None or signal.getsignal(number) in (signal.SIG_IGN, None):
                    continue
                self._previous[number] = signal.signal(number, self._on_signal)
        return self

    def __exit__(self, *_: object) -> None:
        for number, handler in self._previous.items():
            signal.signal(number, handler)

    def _on_signal(self, number: int, _frame: FrameType | None) -> None:
        self.received = number
        if self._waiting:
            # Raised once only: a second signal must not cut off the recording.
            self._waiting = False
            raise _Stopped

    def wait(self, proc: "subprocess.Popen[bytes]") -> int:
        """The upstream's exit code, or ``128 + signal`` after stopping it."""
        try:
            self._waiting = True
            try:
                if not self.received:
                    return proc.wait()
            finally:
                self._waiting = False
        except _Stopped:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        return 128 + self.received

    def serve(self, server: Any) -> int:
        """Run *server* until it is shut down or a signal arrives; the exit code."""
        try:
            self._waiting = True
            try:
                if not self.received:
                    server.serve_forever()
            finally:
                self._waiting = False
        except _Stopped:
            pass
        return 128 + self.received if self.received else 0
