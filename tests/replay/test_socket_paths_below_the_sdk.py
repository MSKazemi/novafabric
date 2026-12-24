"""A model request that leaves the process below the SDK is counted, or the run says it is partial.

The network observer wraps ``socket.socket.connect`` / ``connect_ex`` on AF_INET / AF_INET6.
These paths reach a server without passing through that wrapper (measured with a loopback
server as the oracle, before this change: server hit, ``network_connections_live`` 0,
coverage ``complete``, verdict ``faithful``):

* UDP ``sendto`` / ``sendmsg`` to an address, with no ``connect``;
* ``_socket.socket`` used directly (the wrapper patches the ``socket.socket`` subclass only);
* an AF_UNIX connection (a local proxy that forwards to a provider).

A UDP datagram or a direct ``_socket`` connect to an IPv4/IPv6 address is now counted like any
other connection attempt. An AF_UNIX connection is not an IP destination, so it is not counted
as a live connection; it is named in ``network_observation_gaps`` (``unix_socket``) and the
coverage reads ``partial``: the fidelity verdict is then ``not_compared``, and ``nova replay
--require-faithful`` refuses the run (exit 4).

A name lookup may ask a name server. It is reported (``network_name_lookups``, never the
name); it is not a connection, not a gap, and does not change the verdict.

Real ``nova capture`` + ``nova replay`` runs; the oracle is a listener in the test process that
counts what it receives, independent of the replay's own counters.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")

REPO = Path(__file__).resolve().parents[2]
_SCHEMAS = [
    json.loads((REPO / d / "replay-result.schema.json").read_text())
    for d in ("schemas", "src/novafabric/schemas")
]
runner = CliRunner()

AGENT = r'''
import json, os, socket, sys
TCP = int(os.environ["TCP_PORT"])
UDP = int(os.environ["UDP_PORT"])
UNIX = os.environ["UNIX_PATH"]
STEP = os.environ["STEP"]
if STEP == "udp-sendto":
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(b"model request", ("127.0.0.1", UDP))
    s.close()
elif STEP == "udp-sendmsg":
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendmsg([b"model request"], [], 0, ("127.0.0.1", UDP))
    s.close()
elif STEP == "udp-connect-send":  # control: connect() is wrapped already
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("127.0.0.1", UDP))
    s.send(b"model request")
    s.close()
elif STEP == "raw-tcp":
    import _socket
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    s.connect(("127.0.0.1", TCP))
    s.close()
elif STEP == "raw-udp":
    import _socket
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    s.sendto(b"model request", ("127.0.0.1", UDP))
    s.close()
elif STEP == "unix":
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(UNIX)
    s.close()
elif STEP == "tcp":  # control: the wrapped path
    socket.create_connection(("127.0.0.1", TCP), timeout=5).close()
elif STEP == "udp-bind-only":  # control: a socket that sends nothing
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.close()
elif STEP == "child-udp":  # a Python child, observed through the child bootstrap
    import subprocess
    subprocess.run([sys.executable, "-c",
        "import socket,os;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);"
        "s.sendto(b'x',('127.0.0.1',int(os.environ['UDP_PORT'])))"], check=True)
elif STEP == "child-unix":
    import subprocess
    subprocess.run([sys.executable, "-c",
        "import socket,os;s=socket.socket(socket.AF_UNIX);s.connect(os.environ['UNIX_PATH'])"],
        check=True)
elif STEP == "lookup":  # reserved names (RFC 2606): asked for, never found
    for look in (socket.gethostbyname, lambda name: socket.getaddrinfo(name, 443)):
        try:
            look("model-host.invalid")
        except OSError:
            pass
elif STEP == "lookup-local":  # an address, and the local host: nothing is asked
    socket.getaddrinfo("127.0.0.1", 443)
    socket.getaddrinfo("192.0.2.1", 443)
    socket.getaddrinfo("localhost", 443)
    socket.getaddrinfo(None, 443)
elif STEP == "nothing":
    pass
with open(os.environ["AGENT_OUT"], "w") as f:
    json.dump({"step": STEP}, f)
'''


class Oracle:
    """TCP and unix listeners that count connections, and a UDP socket that counts datagrams."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counts = {"tcp": 0, "udp": 0, "unix": 0}
        self._dir = tempfile.mkdtemp(prefix="nf-o-", dir="/tmp")
        self.unix_path = os.path.join(self._dir, "s")
        self._tcp = socket.socket()
        self._tcp.bind(("127.0.0.1", 0))
        self._tcp.listen(16)
        self.tcp_port = self._tcp.getsockname()[1]
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.bind(("127.0.0.1", 0))
        self.udp_port = self._udp.getsockname()[1]
        self._unix = socket.socket(socket.AF_UNIX)
        self._unix.bind(self.unix_path)
        self._unix.listen(16)
        for kind, sock in (("tcp", self._tcp), ("udp", self._udp), ("unix", self._unix)):
            threading.Thread(target=self._serve, args=(kind, sock), daemon=True).start()

    def _serve(self, kind: str, sock: socket.socket) -> None:
        while True:
            try:
                if kind == "udp":
                    sock.recvfrom(65535)
                else:
                    sock.accept()[0].close()
            except OSError:
                return
            with self._lock:
                self.counts[kind] += 1

    def take(self, kind: str) -> int:
        with self._lock:
            n, self.counts[kind] = self.counts[kind], 0
        return n

    def reset(self) -> None:
        with self._lock:
            for kind in self.counts:
                self.counts[kind] = 0

    def close(self) -> None:
        for sock in (self._tcp, self._udp, self._unix):
            sock.close()
        shutil.rmtree(self._dir, ignore_errors=True)


@pytest.fixture
def oracle() -> Iterator[Oracle]:
    o = Oracle()
    yield o
    o.close()


class Workload:
    def __init__(self, root: Path, mp: pytest.MonkeyPatch, oracle: Oracle) -> None:
        self.root = root
        (root / "agent.py").write_text(AGENT)
        self.runs = root / "runs"
        self.replays = root / "replays"
        self.oracle = oracle
        self._mp = mp
        mp.setenv("AGENT_OUT", str(root / "out.json"))
        mp.setenv("TCP_PORT", str(oracle.tcp_port))
        mp.setenv("UDP_PORT", str(oracle.udp_port))
        mp.setenv("UNIX_PATH", oracle.unix_path)
        mp.setenv("COLUMNS", "400")
        mp.chdir(root)
        for var in ("FORCE_COLOR", "COLORTERM"):
            mp.delenv(var, raising=False)

    def capture(self, step: str) -> Path:
        self._mp.setenv("STEP", step)
        captured = runner.invoke(
            app, ["capture", "--output-dir", str(self.runs), sys.executable,
                  str(self.root / "agent.py")],
        )
        assert captured.exit_code == 0, captured.output
        (capsule,) = [p for p in self.runs.iterdir() if (p / "capsule.yaml").exists()]
        # Let the recording's own datagrams arrive, then forget them.
        threading.Event().wait(0.2)
        self.oracle.reset()
        return capsule

    def replay(self, capsule: Path, *flags: str) -> tuple[Any, dict[str, Any]]:
        result = runner.invoke(app, ["replay", str(capsule), "-o", str(self.replays), *flags])
        doc = yaml.safe_load(
            (sorted(self.replays.iterdir())[-1] / "replay_result.yaml").read_text()
        )
        for schema in _SCHEMAS:
            jsonschema.validate(doc, schema)
        return result, doc

    def run(self, step: str, *flags: str) -> tuple[Any, dict[str, Any]]:
        return self.replay(self.capture(step), *flags)

    def arrived(self, kind: str) -> int:
        threading.Event().wait(0.3)  # a datagram is asynchronous to its sender
        return self.oracle.take(kind)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oracle: Oracle) -> Workload:
    return Workload(tmp_path, monkeypatch, oracle)


# ── counted: a request to an IP destination, however the socket was driven ───


@pytest.mark.parametrize(
    ("step", "kind"),
    [
        ("udp-sendto", "udp"),
        ("udp-sendmsg", "udp"),
        ("raw-udp", "udp"),
        ("raw-tcp", "tcp"),
        # the controls: already seen before this change
        ("udp-connect-send", "udp"),
        ("tcp", "tcp"),
    ],
)
def test_a_request_to_an_ip_destination_is_counted_whatever_drove_the_socket(
    work: Workload, step: str, kind: str
) -> None:
    result, doc = work.run(step)
    assert work.arrived(kind) >= 1, "the oracle saw nothing: the probe did not run"
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 1, contract
    assert contract["network_observation_coverage"] == "complete"
    assert "network_observation_gaps" not in contract
    assert doc["fidelity"]["verdict"] == "diverged"
    assert result.exit_code in (0, 1), result.output


@pytest.mark.parametrize("step", ["udp-bind-only", "nothing"])
def test_a_socket_that_sends_nothing_is_not_counted(work: Workload, step: str) -> None:
    result, doc = work.run(step)
    assert result.exit_code == 0, result.output
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 0
    assert contract["network_observation_coverage"] == "complete"
    assert doc["fidelity"]["verdict"] == "faithful"


# ── reported: a unix socket is not an IP destination, so it is a named gap ──


def test_a_unix_socket_connection_is_a_reported_gap_not_a_zero_count(work: Workload) -> None:
    result, doc = work.run("unix")
    assert work.arrived("unix") >= 1, "the oracle saw nothing: the probe did not run"
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 0  # not an IP connection
    assert contract["network_observation_gaps"] == ["unix_socket"]
    assert contract["network_observation_coverage"] == "partial"
    assert "unix_socket" in " ".join(result.output.split())
    assert doc["fidelity"]["verdict"] == "not_compared", doc["fidelity"]
    # the exit code still says how the replayed process ended
    assert result.exit_code == 0, result.output


def test_require_faithful_refuses_a_run_that_used_a_unix_socket(work: Workload) -> None:
    result, doc = work.run("unix", "--require-faithful")
    assert doc["replay_contract"]["network_observation_coverage"] == "partial"
    assert result.exit_code == 4, result.output
    assert "unix_socket" in " ".join(result.output.split())


def test_a_run_without_a_unix_socket_has_no_such_gap(work: Workload) -> None:
    _, doc = work.run("tcp")
    assert "network_observation_gaps" not in doc["replay_contract"]


# ── reported: a name lookup, which is neither ──────────────────────────────


def test_a_name_lookup_is_reported_without_the_name(work: Workload) -> None:
    result, doc = work.run("lookup", "--require-faithful")
    contract = doc["replay_contract"]
    assert contract["network_name_lookups"] == 2, contract
    assert "model-host" not in json.dumps(doc)
    assert "name lookups: 2" in " ".join(result.output.split())
    assert contract["network_connections_live"] == 0
    assert contract["network_observation_coverage"] == "complete"
    assert doc["fidelity"]["verdict"] == "faithful", doc["fidelity"]
    assert result.exit_code == 0, result.output


def test_an_address_or_the_local_host_is_not_a_name_lookup(work: Workload) -> None:
    result, doc = work.run("lookup-local")
    assert "network_name_lookups" not in doc["replay_contract"]
    assert "name lookups" not in result.output


# ── the same, in a Python child the replay observes through its bootstrap ───


def test_a_datagram_sent_by_a_python_child_is_counted(work: Workload) -> None:
    _, doc = work.run("child-udp")
    assert work.arrived("udp") >= 1, "the oracle saw nothing: the probe did not run"
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 1, contract
    assert contract["child_processes_unobserved"] == 0
    assert doc["fidelity"]["verdict"] == "diverged"


def test_a_unix_socket_connection_by_a_python_child_is_a_reported_gap(work: Workload) -> None:
    _, doc = work.run("child-unix")
    assert work.arrived("unix") >= 1, "the oracle saw nothing: the probe did not run"
    contract = doc["replay_contract"]
    assert contract["network_observation_gaps"] == ["unix_socket"]
    assert contract["network_observation_coverage"] == "partial"
