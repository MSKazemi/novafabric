"""``nova mcp-proxy`` (stdio) when the client stops it or stops reading it.

A signal from the client killed the proxy at once: the calls still open left no
record and the upstream server kept running. A client that stopped taking output
left the server blocked on a full pipe, so neither process exited. A reset
client socket recorded an answered call as unanswered.
"""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.mcp_proxy import MCPProxy

RUN_ID = "01HXTEST000000000000000000"
CALL = (
    b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call",'
    b' "params": {"name": "echo", "arguments": {}}}\n'
)

_SERVER = """
import os, pathlib, signal, sys, time
if sys.argv[2] == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdin.readline()
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(30)
"""

_PROXY = """
import pathlib, sys
from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.mcp_proxy import MCPProxy
writer = CapsuleWriter(run_id=sys.argv[2], base_dir=pathlib.Path(sys.argv[1]))
writer.open()
sys.exit(MCPProxy(
    upstream_cmd=[sys.executable, "-c", sys.argv[3], sys.argv[4], sys.argv[5]],
    writer=writer, parent_span_id="0" * 16,
    client_in=sys.stdin.buffer, client_out=sys.stdout.buffer,
).run())
"""


def _records(base: Path) -> list[dict[str, Any]]:
    path = base / RUN_ID / "tool-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize(
    ("signum", "server_kind"),
    [(signal.SIGTERM, "plain"), (signal.SIGTERM, "stubborn"), (signal.SIGINT, "stubborn"),
     (signal.SIGHUP, "plain")],
)
def test_a_signal_stops_the_server_and_records_the_open_call(
    tmp_path: Path, signum: signal.Signals, server_kind: str
) -> None:
    pid_file = tmp_path / "server.pid"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    proxy = subprocess.Popen(
        [sys.executable, "-c", _PROXY, str(tmp_path), RUN_ID, _SERVER,
         str(pid_file), server_kind],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
    )
    server_pid = 0
    try:
        assert proxy.stdin is not None
        proxy.stdin.write(CALL)
        proxy.stdin.flush()
        deadline = time.monotonic() + 20
        while not (pid_file.exists() and pid_file.read_text()):
            assert time.monotonic() < deadline, "the server never got the call"
            time.sleep(0.05)
        server_pid = int(pid_file.read_text())

        proxy.send_signal(signum)

        assert proxy.wait(timeout=8) == 128 + signum
        assert not _alive(server_pid)
        [record] = _records(tmp_path)
        assert record["status"] == "error"
        assert record["error"]["type"] == "NoResponse"
    finally:
        proxy.kill()
        proxy.wait()
        if server_pid and _alive(server_pid):
            os.kill(server_pid, signal.SIGKILL)


def test_the_signal_handlers_are_restored(tmp_path: Path) -> None:
    before = signal.getsignal(signal.SIGTERM)
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", "pass"], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(), client_out=io.BytesIO(),
    ).run()
    assert signal.getsignal(signal.SIGTERM) is before


class _Refusing(io.BytesIO):
    def __init__(self, error: OSError) -> None:
        super().__init__()
        self._error = error

    def write(self, data: Any) -> int:
        raise self._error


@pytest.mark.parametrize("error", [BrokenPipeError(), ConnectionResetError()])
def test_a_client_that_takes_no_output_does_not_hang_the_session(
    tmp_path: Path, error: OSError
) -> None:
    # More output than a pipe holds, then the answer: the server can only finish
    # if the proxy keeps reading after the client has gone.
    server = (
        "import json, sys\n"
        "call = json.loads(sys.stdin.readline())\n"
        "for _ in range(3000):\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'method': 'n', 'params': 'x' * 100}))\n"
        "print(json.dumps({'jsonrpc': '2.0', 'id': call['id'], 'result': {}}))\n"
    )
    proxy = MCPProxy(
        upstream_cmd=[sys.executable, "-c", server], writer=_writer(tmp_path),
        parent_span_id="0" * 16, client_in=io.BytesIO(CALL), client_out=_Refusing(error),
    )
    codes: list[int] = []
    session = threading.Thread(target=lambda: codes.append(proxy.run()), daemon=True)
    session.start()
    session.join(timeout=20)
    assert codes == [0]
    [record] = _records(tmp_path)
    assert record["status"] == "success"


def test_a_server_that_exits_first_does_not_abort_the_proxy(tmp_path: Path) -> None:
    """The client's stdin is still open, so a thread is still reading it at exit."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    proxy = subprocess.Popen(
        [sys.executable, "-c", _PROXY, str(tmp_path), RUN_ID, "pass", "", ""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
    )
    try:
        assert proxy.wait(timeout=20) == 0
    finally:
        proxy.kill()
        proxy.wait()
