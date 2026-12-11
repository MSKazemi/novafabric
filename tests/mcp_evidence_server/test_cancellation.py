"""``notifications/cancelled`` over stdio.

The 2026-07-28 stdio transport: a server should stop work on a cancelled request
and must not send any further message for it. The server therefore has to read
the notification while the request is still queued or running.

The client side is a stream the test feeds one line at a time, and a tool held
by an event, so nothing here depends on timing.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.mcp.evidence_server import (
    CALL_TIMEOUT,
    REQUEST_QUEUE_SIZE,
    SERVER_BUSY,
    serve,
)
from novafabric.mcp.evidence_tools import EvidenceScope

from .conftest import write_capsule
from .test_stdio_transport import _isolated_env

PROMPTLY = 10.0

_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _rpc(method: str, req_id: object, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _verify(req_id: object, **extra: Any) -> dict[str, Any]:
    params = {"name": "verify_capsule", "arguments": {"capsule": "r1"}, **extra}
    return _rpc("tools/call", req_id, params)


def _cancel(request_id: object) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": request_id, "reason": "no longer needed"},
    }


_INIT = _rpc("initialize", 0, {"protocolVersion": "2025-11-25"})


class _Client:
    """The server's stdin, fed line by line, with ``serve`` on its own thread."""

    def __init__(self, runs: Path, call_timeout: float = 60.0) -> None:
        self._lines: queue.Queue[bytes] = queue.Queue()
        self._reads = threading.Condition()
        self._sent = 0
        self._asked = 0
        self._out = bytearray()
        self.status: int | None = None
        scope = EvidenceScope.from_paths([runs])

        def run() -> None:
            self.status = serve(scope, self, self, call_timeout=call_timeout)  # type: ignore[arg-type]

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def readline(self, _limit: int = -1) -> bytes:
        with self._reads:
            self._asked += 1
            self._reads.notify_all()
        return self._lines.get()

    def write(self, data: bytes) -> int:
        self._out += data
        return len(data)

    def flush(self) -> None:
        pass

    def send(self, *messages: object) -> None:
        for message in messages:
            self._sent += 1
            self._lines.put(json.dumps(message).encode() + b"\n")

    def reads(self, count: int, timeout: float = PROMPTLY) -> bool:
        """Whether ``readline`` was called at least *count* times within *timeout*."""
        with self._reads:
            return self._reads.wait_for(lambda: self._asked >= count, timeout)

    def wait_read(self) -> None:
        """Until the server has dealt with every line sent and asks for the next."""
        assert self.reads(self._sent + 1), "the server stopped reading its input"

    def close(self) -> list[dict[str, Any]]:
        self._lines.put(b"")
        self._thread.join(PROMPTLY * 2)
        assert not self._thread.is_alive() and self.status == 0
        return [json.loads(line) for line in bytes(self._out).splitlines()]


class _Gate:
    def __init__(self) -> None:
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def verify(self, *_: object, **__: object) -> dict[str, Any]:
        self.calls += 1
        self.started.set()
        self.release.wait(PROMPTLY * 6)
        return {"capsule": "r1", "valid": True}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch, runs: Path) -> Iterator[_Gate]:
    write_capsule(runs, "r1")
    blocked = _Gate()
    monkeypatch.setattr(EvidenceScope, "verify_capsule", blocked.verify)
    try:
        yield blocked
    finally:
        blocked.release.set()


@pytest.mark.parametrize("modern", [False, True])
def test_a_cancelled_running_call_is_never_answered(runs: Path, gate: _Gate, modern: bool) -> None:
    client = _Client(runs)
    extra = {"_meta": _META} if modern else {}
    if not modern:
        client.send(_INIT)
    client.send(_verify("running", **extra))
    assert gate.started.wait(PROMPTLY)
    client.send(_cancel("running"))
    client.wait_read()
    gate.release.set()
    client.send(_rpc("tools/list", 2, {"_meta": _META} if modern else None))

    responses = client.close()
    assert [r["id"] for r in responses] == ([2] if modern else [0, 2])
    assert "valid" not in json.dumps(responses[-1].get("result", {}).get("content", []))


def test_a_cancelled_queued_request_never_runs(runs: Path, gate: _Gate) -> None:
    client = _Client(runs)
    client.send(_INIT, _verify(1))
    assert gate.started.wait(PROMPTLY)
    client.send(_verify(2), _rpc("ping", 3), _cancel(2))
    client.wait_read()
    gate.release.set()

    responses = client.close()
    assert [r["id"] for r in responses] == [0, 1, 3]  # still in the order received
    assert gate.calls == 1


def test_a_cancelled_call_that_hits_the_limit_gets_no_timeout_answer(
    runs: Path, gate: _Gate
) -> None:
    client = _Client(runs, call_timeout=2.0)
    client.send(_INIT, _verify(1))
    assert gate.started.wait(PROMPTLY)
    client.send(_cancel(1), _verify(2))

    responses = client.close()
    assert [r["id"] for r in responses] == [0, 2]
    # The abandoned read is still running, so the one-late-worker rule holds.
    assert responses[1]["result"]["structuredContent"]["error"]["code"] == SERVER_BUSY
    assert CALL_TIMEOUT not in json.dumps(responses)


@pytest.mark.parametrize(
    "notification",
    [
        _cancel(99),  # unknown
        _cancel("1"),  # a string id is not the integer id
        _cancel(True),  # not an id, although True == 1
        _cancel([1]),
        _cancel(None),
        {"jsonrpc": "2.0", "method": "notifications/cancelled"},
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [1]},
        {"method": "notifications/cancelled", "params": {"requestId": 1}},  # not JSON-RPC 2.0
    ],
)
def test_a_cancellation_that_names_no_pending_request_changes_nothing(
    runs: Path, gate: _Gate, notification: dict[str, Any]
) -> None:
    client = _Client(runs)
    client.send(_INIT, _verify(1))
    assert gate.started.wait(PROMPTLY)
    client.send(notification)
    client.wait_read()
    gate.release.set()

    answered = [r["id"] for r in client.close() if "result" in r]
    assert answered == [0, 1]


def test_initialize_cannot_be_cancelled_and_an_early_cancel_is_forgotten(runs: Path) -> None:
    client = _Client(runs)
    client.send(_INIT, _cancel(0), _cancel(5), _rpc("ping", 5))
    assert [r["id"] for r in client.close()] == [0, 5]


def test_only_a_bounded_number_of_requests_is_read_ahead(runs: Path, gate: _Gate) -> None:
    client = _Client(runs)
    client.send(_INIT, _verify(1))
    assert gate.started.wait(PROMPTLY)
    client.send(*(_rpc("ping", n) for n in range(2, REQUEST_QUEUE_SIZE + 12)))
    # init, the running call, a full queue, and one line waiting for room.
    held = 2 + REQUEST_QUEUE_SIZE + 1
    assert client.reads(held)
    assert not client.reads(held + 1, timeout=0.5)
    gate.release.set()

    assert [r["id"] for r in client.close()] == list(range(REQUEST_QUEUE_SIZE + 12))


def test_a_failed_read_of_stdin_ends_serve_with_that_error(runs: Path) -> None:
    class _Broken:
        def readline(self, _limit: int = -1) -> bytes:
            raise OSError("stdin is gone")

    with pytest.raises(OSError, match="stdin is gone"):
        serve(EvidenceScope.from_paths([runs]), _Broken(), _Broken())  # type: ignore[arg-type]


@pytest.mark.timeout(180)
def test_a_closed_stdout_does_not_abort_the_process_while_stdin_stays_open(
    tmp_path: Path, runs: Path
) -> None:
    """The reader thread is still blocked on stdin when the process exits."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "novafabric.mcp.evidence_server", "--scope", str(runs)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_isolated_env(tmp_path / "home"),
    )
    assert proc.stdin and proc.stdout and proc.stderr
    try:
        proc.stdout.close()
        proc.stdin.write(json.dumps(_INIT).encode() + b"\n")
        proc.stdin.flush()
        proc.wait(120)
        stderr = proc.stderr.read().decode(errors="replace")
    finally:
        proc.kill()
        proc.stdin.close()
        proc.stderr.close()
    assert "Fatal Python error" not in stderr, stderr
    # Not a signal. (Python itself may exit 120 for the unflushable stdout.)
    assert proc.returncode >= 0, stderr
