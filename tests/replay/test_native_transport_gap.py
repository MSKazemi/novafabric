"""A native transport (grpcio, uvloop) an observed process used is reported as a gap.

The replay's network observer wraps ``socket.socket.connect`` / ``connect_ex``. grpcio and
uvloop open their TCP connections in native code, so a model client built on either reaches a
live service while ``network_connections_live`` reads 0 and ``network_observation_coverage``
reads ``complete`` (measured with a loopback server as the oracle). The report now names such a
transport (``network_observation_gaps``) and its coverage is ``partial``: the connection count
is a lower bound, and "zero live calls" is not evidence that none were made. The fidelity
verdict of such a run is never ``faithful``.

``grpc`` and ``uvloop`` are often imported and never used (``google.api_core`` imports
``grpc``), so for them the gap is the use: a channel, or a connection, name lookup or child
process asked of the event loop. When that cannot be watched, loading is the gap, as for the
other transports. A gap does not turn a socket exchange into a model call
(``model_calls_live`` is untouched).

Real ``nova capture`` + ``nova replay`` runs; the oracle is a listener on 127.0.0.1 in the
test process that counts accepted connections, independent of the replay's own counters.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import socket
import struct
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._child_observer import (
    NATIVE_LIBRARIES_UNEXAMINED_EVENT,
    NATIVE_LIBRARY_CAP,
    NATIVE_LIBRARY_EVENT,
    NATIVE_TRANSPORT_EVENT,
    NATIVE_TRANSPORTS,
    UNOBSERVED_PATHS,
    EventLog,
    NativeLibraryObserver,
    NativeTransportObserver,
    library_name,
    opens_connections,
)
from novafabric.replay._contract import summarize
from novafabric.replay._fidelity import _coverage_check
from novafabric.replay._hermetic import HermeticUnavailableError, select_sandbox

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")

REPO = Path(__file__).resolve().parents[2]
_SCHEMAS = [
    json.loads((REPO / d / "replay-result.schema.json").read_text())
    for d in ("schemas", "src/novafabric/schemas")
]
runner = CliRunner()

AGENT = r'''
import json, os, socket, sys
PORT = int(os.environ["LISTENER_PORT"])
STEP = os.environ["STEP"]
out = {"step": STEP}
if STEP == "socket":
    socket.create_connection(("127.0.0.1", PORT), timeout=5).close()
elif STEP == "asyncio":
    import asyncio

    async def main():
        _, writer = await asyncio.open_connection("127.0.0.1", PORT)
        writer.close()
    asyncio.run(main())
elif STEP == "grpc":
    import grpc
    channel = grpc.insecure_channel(f"127.0.0.1:{PORT}")
    try:
        grpc.channel_ready_future(channel).result(timeout=3)
    except grpc.FutureTimeoutError:
        pass  # the listener does not speak HTTP/2: the connection attempt is the point
    channel.close()
elif STEP == "uvloop":
    import asyncio, uvloop
    loop = uvloop.new_event_loop()

    async def main():
        _, writer = await asyncio.open_connection("127.0.0.1", PORT)
        writer.close()
    try:
        loop.run_until_complete(main())
    except OSError:
        pass  # refused, as inside a sandbox: the attempt is the point
    loop.close()
elif STEP == "grpc-aio":
    import asyncio, grpc.aio

    async def main():
        async with grpc.aio.insecure_channel(f"127.0.0.1:{PORT}") as channel:
            try:
                await asyncio.wait_for(channel.channel_ready(), 3)
            except asyncio.TimeoutError:
                pass
    asyncio.run(main())
elif STEP == "uvloop-child":
    import asyncio, uvloop

    async def main():
        await (await asyncio.create_subprocess_exec("true")).wait()
    uvloop.run(main())
elif STEP == "grpc-unused":
    import grpc
    from concurrent.futures import ThreadPoolExecutor
    server = grpc.server(ThreadPoolExecutor(1))  # listens; it dials nowhere
    server.add_insecure_port("127.0.0.1:0")
    server.start()
    server.stop(0).wait()
elif STEP == "uvloop-unused":
    import asyncio, uvloop
    uvloop.run(asyncio.sleep(0))
elif STEP == "grpc-and-socket":
    import grpc
    grpc.insecure_channel(f"127.0.0.1:{PORT}").close()
    socket.create_connection(("127.0.0.1", PORT), timeout=5).close()
elif STEP == "novafabric":
    # what an instrumented workload loads from NovaFabric: capture, OTel exporter, client
    import importlib, pkgutil
    for pkg in ("novafabric.capture", "novafabric.otel", "novafabric.client"):
        mod = importlib.import_module(pkg)
        for info in pkgutil.walk_packages(getattr(mod, "__path__", []), pkg + "."):
            try:
                importlib.import_module(info.name)
            except Exception:  # an optional extra that is not installed
                pass
    out["transports_loaded"] = [n for n in ("grpc", "uvloop") if n in sys.modules]
elif STEP.startswith("native:"):
    import importlib
    importlib.import_module(STEP.partition(":")[2]).request(PORT)
elif STEP == "libpq":
    # A compiled client that is in no list: libpq dials from C.
    import psycopg
    try:
        psycopg.connect(host="127.0.0.1", port=PORT, user="u", dbname="d", connect_timeout=3)
    except psycopg.OperationalError:
        pass  # the listener does not speak the protocol: the connection is the point
elif STEP == "unlisted-child":
    import subprocess
    subprocess.run([sys.executable, "-c", f"import acme_http; acme_http.request({PORT})"],
                   check=True, cwd=os.getcwd())
elif STEP == "compiled-only":
    import pydantic_core
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    AESGCM(AESGCM.generate_key(128)).encrypt(b"0" * 12, b"x", None)
elif STEP == "nothing":
    pass
with open(os.environ["AGENT_OUT"], "w") as f:
    json.dump(out, f)
'''


#: Native HTTP and model client bindings (libcurl, Rust, Go, AWS CRT): they open sockets
#: outside Python.
HTTP_CLIENTS = (
    "curl_cffi", "primp", "pycurl", "pyreqwest", "rnet", "smithy_http.aio.crt",
    "wreq", "impit", "httpr", "tls_client", "baml_py", "tensorzero",
)

#: A stand-in for such a client: it connects through libc, so no Python observer sees it.
NATIVE_CLIENT = r'''
import ctypes, socket, struct

def request(port):
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.socket(2, 1, 0)  # AF_INET, SOCK_STREAM
    addr = struct.pack("=H", 2) + struct.pack("!H", port) + socket.inet_aton("127.0.0.1")
    addr += bytes(8)
    done = libc.connect(fd, addr, len(addr))
    libc.close(fd)
    if done != 0:
        raise OSError(ctypes.get_errno(), "native connect failed")
'''


class Listener:
    """Counts connections accepted on 127.0.0.1 -- the oracle."""

    def __init__(self) -> None:
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self.port = self._sock.getsockname()[1]
        self._lock = threading.Lock()
        self._accepted = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with self._lock:
                self._accepted += 1
            conn.close()

    def take(self) -> int:
        with self._lock:
            n, self._accepted = self._accepted, 0
        return n

    def close(self) -> None:
        self._sock.close()


class Workload:
    def __init__(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, listener: Listener
    ) -> None:
        self.root = root
        (root / "agent.py").write_text(AGENT)
        self.runs = root / "runs"
        self.replays = root / "replays"
        self.listener = listener
        self._mp = monkeypatch
        monkeypatch.setenv("AGENT_OUT", str(root / "out.json"))
        monkeypatch.setenv("LISTENER_PORT", str(listener.port))
        monkeypatch.setenv("COLUMNS", "400")
        monkeypatch.chdir(root)  # the work dir: visible inside a hermetic sandbox
        for var in ("FORCE_COLOR", "COLORTERM"):
            monkeypatch.delenv(var, raising=False)

    def capture(self, step: str) -> Path:
        self._mp.setenv("STEP", step)
        captured = runner.invoke(
            app, ["capture", "--output-dir", str(self.runs), sys.executable,
                  str(self.root / "agent.py")],
        )
        assert captured.exit_code == 0, captured.output
        (capsule,) = [p for p in self.runs.iterdir() if (p / "capsule.yaml").exists()]
        self.listener.take()  # what the recording did does not count
        return capsule

    def replay(self, capsule: Path, *flags: str) -> tuple[Any, dict[str, Any]]:
        result = runner.invoke(app, ["replay", str(capsule), "-o", str(self.replays), *flags])
        doc = yaml.safe_load((sorted(self.replays.iterdir())[-1] / "replay_result.yaml").read_text())
        for schema in _SCHEMAS:
            jsonschema.validate(doc, schema)
        return result, doc

    def run(self, step: str, *flags: str) -> tuple[Any, dict[str, Any]]:
        return self.replay(self.capture(step), *flags)


@pytest.fixture
def listener() -> Iterator[Listener]:
    srv = Listener()
    yield srv
    srv.close()


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listener: Listener) -> Workload:
    return Workload(tmp_path, monkeypatch, listener)


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── end to end, with a loopback server as the oracle ─────────────────────────


@pytest.mark.parametrize("transport", ["grpc", "uvloop"])
def test_a_native_transport_connection_is_a_reported_gap_not_a_zero_count(
    work: Workload, transport: str
) -> None:
    pytest.importorskip(transport)
    result, doc = work.run(transport)
    assert result.exit_code == 0, result.output
    # The oracle: the replayed process did reach the server.
    assert work.listener.take() >= 1
    contract = doc["replay_contract"]
    # ... and the socket observer, as before, did not see it: that is the gap.
    assert contract["network_connections_live"] == 0
    assert contract["network_observation_gaps"] == [transport]
    assert contract["network_observation_coverage"] == "partial"
    flat = _flat(result.output)
    assert f"native transport {transport}" in flat
    assert "lower bound" in flat
    # Everything compared was equal, and a live call may still have been made: cannot tell.
    fidelity = doc["fidelity"]
    assert fidelity["verdict"] == "not_compared", fidelity
    (coverage,) = [c for c in fidelity["checks"] if c["name"] == "network_coverage"]
    assert coverage["equal"] is None
    assert transport in fidelity["reason"]
    assert contract["model_calls_live"] == 0


@pytest.mark.parametrize(
    ("step", "transport"), [("grpc-aio", "grpc"), ("uvloop-child", "uvloop")]
)
def test_the_other_routes_out_of_a_watched_transport_are_a_gap_too(
    work: Workload, step: str, transport: str
) -> None:
    pytest.importorskip(transport)
    _, doc = work.run(step)
    assert doc["replay_contract"]["network_observation_gaps"] == [transport]
    assert doc["fidelity"]["verdict"] == "not_compared"


@pytest.mark.parametrize("transport", ["grpc", "uvloop"])
def test_a_transport_that_is_loaded_and_not_used_costs_no_verdict(
    work: Workload, transport: str
) -> None:
    pytest.importorskip(transport)
    result, doc = work.run(f"{transport}-unused", "--require-faithful")
    contract = doc["replay_contract"]
    assert "network_observation_gaps" not in contract, contract
    assert contract["network_observation_coverage"] == "complete"
    assert doc["fidelity"]["verdict"] == "faithful", doc["fidelity"]
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("step", ["socket", "asyncio", "nothing"])
def test_a_replay_that_loads_neither_is_unchanged(work: Workload, step: str) -> None:
    """Negative control: plain sockets and asyncio are seen by the observer."""
    result, doc = work.run(step)
    assert result.exit_code == 0, result.output
    contract = doc["replay_contract"]
    assert "network_observation_gaps" not in contract
    assert contract["network_observation_coverage"] == "complete"
    assert contract["network_connections_live"] == (0 if step == "nothing" else 1)
    if step != "nothing":  # documented: the process exits 0, the verdict reports the live call
        assert doc["status"] == "success"
        assert doc["fidelity"]["verdict"] == "diverged", doc["fidelity"]
    assert "native transport" not in _flat(result.output)


def test_a_replayed_workload_importing_novafabric_exporters_has_no_gap(work: Workload) -> None:
    """Our own capture, OTel exporter and client modules, loaded by a replayed workload that has
    no grpc of its own, create no gap and leave the coverage complete. If one of them ever loads
    grpc or uvloop, this fails: document it in replay-modes.md, do not hide it."""
    result, doc = work.run("novafabric")
    assert result.exit_code == 0, result.output
    assert json.loads((work.root / "out.json").read_text())["transports_loaded"] == []
    contract = doc["replay_contract"]
    assert "network_observation_gaps" not in contract
    assert contract["network_observation_coverage"] == "complete"
    assert contract["network_connections_live"] == 0
    assert "native transport" not in _flat(result.output)


def test_a_gap_and_a_counted_connection_are_both_reported(work: Workload) -> None:
    pytest.importorskip("grpc")
    result, doc = work.run("grpc-and-socket")
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 1
    assert contract["network_observation_gaps"] == ["grpc"]
    assert contract["network_observation_coverage"] == "partial"
    assert doc["fidelity"]["verdict"] == "diverged"  # the counted connection still decides


@pytest.mark.skipif(sys.platform != "linux", reason="Linux sockaddr_in layout")
@pytest.mark.parametrize("client", HTTP_CLIENTS)
def test_a_request_through_a_native_http_client_leaves_coverage_partial(
    work: Workload, client: str
) -> None:
    """A request that leaves the process and is not counted must not read as fully observed."""
    module = work.root.joinpath(*client.split(".")).with_suffix(".py")  # by sys.path[0]
    module.parent.mkdir(parents=True, exist_ok=True)
    for package in list(module.relative_to(work.root).parents)[:-1]:
        (work.root / package / "__init__.py").touch()
    module.write_text(NATIVE_CLIENT)
    result, doc = work.run(f"native:{client}")
    assert result.exit_code == 0, result.output
    assert work.listener.take() >= 1  # the oracle: the request left the process
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 0  # ... and was not counted
    assert contract["network_observation_coverage"] == "partial"
    assert contract["network_observation_gaps"] == [client]
    assert f"native transport {client}" in _flat(result.output)
    assert doc["fidelity"]["verdict"] == "not_compared", doc["fidelity"]
    strict, _ = work.replay(next(work.runs.iterdir()), "--require-faithful")
    assert strict.exit_code == 4, strict.output


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/self/maps")
@pytest.mark.parametrize(
    ("step", "library"),
    [("native:acme_http", "ctypes"), ("unlisted-child", "ctypes"), ("libpq", "psycopg_binary")],
)
def test_a_request_through_native_code_in_no_list_leaves_coverage_partial(
    work: Workload, step: str, library: str
) -> None:
    """The list of transports is closed; what a run may claim must not depend on it."""
    if step == "libpq":
        pytest.importorskip("psycopg")  # first: psycopg_binary refuses to be
        pytest.importorskip("psycopg_binary")
    (work.root / "acme_http.py").write_text(NATIVE_CLIENT)
    result, doc = work.run(step)
    assert result.exit_code == 0, result.output
    assert work.listener.take() >= 1  # the oracle: the request left the process
    contract = doc["replay_contract"]
    assert contract["network_connections_live"] == 0  # ... and was not counted
    assert contract["network_observation_coverage"] == "partial"
    # The published list of gaps is closed, so the name is in the verdict's reason.
    assert "network_observation_gaps" not in contract
    fidelity = doc["fidelity"]
    assert fidelity["verdict"] == "not_compared", fidelity
    assert library in fidelity["reason"]
    flat = _flat(result.output)
    assert library in flat and "lower bound" in flat
    strict, _ = work.replay(next(work.runs.iterdir()), "--require-faithful")
    assert strict.exit_code == 4, strict.output
    assert library in _flat(strict.output)


def test_compiled_code_that_opens_no_connection_costs_no_verdict(work: Workload) -> None:
    """Most compiled extensions cannot dial. `cryptography` holds OpenSSL's code to, and offers
    no way to call it."""
    pytest.importorskip("cryptography")
    result, doc = work.run("compiled-only", "--require-faithful")
    assert doc["replay_contract"]["network_observation_coverage"] == "complete", doc
    assert doc["fidelity"]["verdict"] == "faithful", doc["fidelity"]
    assert result.exit_code == 0, result.output


# ── --hermetic stops a native transport at the kernel ───────────────────────


def _hermetic_unavailable(backend: str) -> str | None:
    try:
        select_sandbox(backend)
    except HermeticUnavailableError as exc:
        return str(exc)
    return None


@pytest.mark.parametrize(
    "backend", [pytest.param("bwrap", marks=pytest.mark.bwrap_e2e), "landlock"]
)
@pytest.mark.parametrize("transport", ["grpc", "uvloop"])
def test_hermetic_stops_a_native_transport_the_observer_cannot_see(
    work: Workload, transport: str, backend: str
) -> None:
    """The sandbox blocks the network below the process (a network namespace, or Landlock
    TCP rules and seccomp), so a connection opened in native code is stopped as well as one
    on a Python socket. The control proves the oracle can see this workload reach the host
    listener when the replay is not hermetic, and the workload's exit status 0 (its last act
    is to write its output file) proves it ran inside the sandbox rather than not at all."""
    pytest.importorskip(transport)
    why = _hermetic_unavailable(backend)
    if why is not None:
        pytest.skip(f"hermetic backend {backend} unavailable here: {why}")
    capsule = work.capture(transport)
    control, _ = work.replay(capsule)
    assert control.exit_code == 0, control.output
    assert work.listener.take() >= 1, "the control must reach the host listener"
    out = work.root / "out.json"
    out.unlink()
    # --hermetic runs on a private copy of the working directory: a relative name is
    # written there, and the copy is discarded.
    work._mp.setenv("AGENT_OUT", out.name)
    result, doc = work.replay(capsule, "--hermetic", "--hermetic-backend", backend)
    assert doc["exit_code"] == 0, "the workload ran to the end in the sandbox"
    assert not out.exists(), "the directory the replay was run from is not written"
    assert work.listener.take() == 0, "nothing reached the host listener under --hermetic"
    assert doc["hermetic"]["enabled"] is True
    assert doc["hermetic"]["mechanism"] == backend
    assert result.exit_code == 0, result.output
    assert doc["replay_contract"]["network_observation_gaps"] == [transport]


# ── folding the event log ────────────────────────────────────────────────────


def _fold(events: list[dict[str, Any]]) -> dict[str, Any]:
    base = [{"event": "network_observer_installed", "pid": 10}]
    return summarize(
        [], [], base + events, divergence_policy="fail", substitute_tools=True
    ).as_dict()


def test_the_gap_is_folded_from_any_process_sorted_and_deduplicated() -> None:
    out = _fold([
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 10, "transport": "uvloop"},
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 11, "transport": "grpc"},
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 11, "transport": "grpc"},
    ])
    assert out["network_observation_gaps"] == ["grpc", "uvloop"]
    assert out["network_observation_coverage"] == "partial"


@pytest.mark.parametrize(
    "event",
    [
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 10, "transport": "libfoo"},
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 10, "transport": 7},
        {"event": NATIVE_TRANSPORT_EVENT, "pid": 10},
    ],
)
def test_an_unknown_transport_is_ignored_never_a_crash_or_a_gap(event: dict[str, Any]) -> None:
    out = _fold([event])
    assert "network_observation_gaps" not in out
    assert out["network_observation_coverage"] == _fold([])["network_observation_coverage"]


def test_an_unlisted_library_makes_coverage_partial_and_is_no_listed_gap() -> None:
    out = _fold([{"event": NATIVE_LIBRARY_EVENT, "pid": 11, "library": "acme"}])
    assert out["network_observation_coverage"] == "partial"
    assert "network_observation_gaps" not in out
    assert out.keys() == _fold([]).keys()  # the published shape is the same


@pytest.mark.parametrize("library", [None, 7, "", "x" * 5000, "a\x1b[31m\nb"])
def test_a_library_event_with_a_damaged_name_still_makes_coverage_partial(library: Any) -> None:
    """The event says that a library was loaded; a bad name must not read as none."""
    report = summarize(
        [], [],
        [{"event": "network_observer_installed", "pid": 10},
         {"event": NATIVE_LIBRARY_EVENT, "pid": 10, "library": library}],
        divergence_policy="fail", substitute_tools=True,
    )
    assert report.network_observation_coverage == "partial"
    (name,) = report.unlisted_native_libraries
    assert name and len(name) <= 80 and name.isprintable()


def test_without_a_network_observer_there_is_no_coverage_to_make_partial() -> None:
    out = summarize(
        [], [],
        [{"event": NATIVE_TRANSPORT_EVENT, "pid": 10, "transport": "grpc"}],
        divergence_policy="fail", substitute_tools=True,
    ).as_dict()
    assert out["network_observation_coverage"] == "none"
    assert out["network_observation_gaps"] == ["grpc"]


def test_the_closed_set_of_transports() -> None:
    assert NATIVE_TRANSPORTS == ("grpc", "uvloop", *HTTP_CLIENTS)


def test_the_schema_names_every_gap_a_report_can_carry() -> None:
    for schema in _SCHEMAS:
        gaps = schema["properties"]["replay_contract"]["properties"]["network_observation_gaps"]
        assert set(gaps["items"]["enum"]) == {*NATIVE_TRANSPORTS, *UNOBSERVED_PATHS}


# ── the observer ─────────────────────────────────────────────────────────────


class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event: str, **fields: Any) -> None:
        self.events.append((event, fields))

    @property
    def transports(self) -> list[str]:
        return [f["transport"] for e, f in self.events if e == NATIVE_TRANSPORT_EVENT]


@pytest.fixture
def observer(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[NativeTransportObserver, _Sink]]:
    for name in NATIVE_TRANSPORTS:
        monkeypatch.delitem(sys.modules, name, raising=False)
    sink = _Sink()
    obs = NativeTransportObserver(sink)
    yield obs, sink
    obs.uninstall()
    for name in NATIVE_TRANSPORTS:
        sys.modules.pop(name, None)


def _fake_package(root: Path, name: str) -> None:
    (root / f"{name}.py").write_text("LOADED = True\n")


def test_a_transport_imported_after_install_is_reported_once(
    observer: tuple[NativeTransportObserver, _Sink], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obs, sink = observer
    _fake_package(tmp_path, "uvloop")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    assert obs.install() is True
    assert sink.transports == []
    module = importlib.import_module("uvloop")
    assert module.LOADED is True  # the import itself is untouched
    assert sink.transports == ["uvloop"]
    importlib.import_module("uvloop")  # cached: nothing more
    assert sink.transports == ["uvloop"]


def test_a_transport_already_loaded_at_install_is_reported(
    observer: tuple[NativeTransportObserver, _Sink], monkeypatch: pytest.MonkeyPatch
) -> None:
    obs, sink = observer
    monkeypatch.setitem(sys.modules, "grpc", type(sys)("grpc"))
    obs.install()
    assert sink.transports == ["grpc"]


_USE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])  # -I ignores PYTHONPATH
from novafabric.replay._child_observer import NativeTransportObserver
seen = []
class Sink:
    def emit(self, event, **fields): seen.append(fields["transport"])
if sys.argv[2] == "loaded-before":
    import uvloop
obs = NativeTransportObserver(Sink())
assert obs.install() is True
import uvloop, uvloop.loop
from grpc._cython import cygrpc
import grpc
original = cygrpc.Channel.__mro__[1]
before = list(seen)
if sys.argv[2] == "base-loop":
    uvloop.loop.Loop().close()  # the C class uvloop.Loop derives from, used directly
elif sys.argv[2] == "channel":
    channel = grpc.insecure_channel("127.0.0.1:1")
    assert isinstance(channel._channel, cygrpc.Channel)
    grpc.insecure_channel("127.0.0.1:1")
obs.sweep()
after = list(seen)
obs.uninstall()
print(json.dumps({"before": before, "after": after, "restored": cygrpc.Channel is original}))
"""


@pytest.mark.parametrize(
    ("how", "before", "after"),
    [
        ("nothing", [], []),
        ("channel", [], ["grpc"]),
        ("base-loop", [], ["uvloop"]),
        ("loaded-before", ["uvloop"], ["uvloop"]),  # it may have been used already
    ],
)
def test_the_real_transports_report_their_use(
    how: str, before: list[str], after: list[str]
) -> None:
    """On the installed grpcio and uvloop, in an interpreter of its own. If a release moves
    what is watched, ``nothing`` fails here (the transport is then reported when loaded)."""
    pytest.importorskip("grpc")
    pytest.importorskip("uvloop")
    ran = subprocess.run(
        [sys.executable, "-I", "-c", _USE, str(REPO / "src"), how],
        capture_output=True, text=True, timeout=120,
    )
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == {"before": before, "after": after, "restored": True}


def test_a_transport_whose_routes_cannot_all_be_watched_is_reported_when_loaded(
    observer: tuple[NativeTransportObserver, _Sink], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release with another layout fails closed, and nothing of it is replaced."""
    obs, sink = observer
    (tmp_path / "uvloop.py").write_text(
        "class Loop:\n    def create_connection(self): return 'untouched'\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    obs.install()
    module = importlib.import_module("uvloop")
    assert sink.transports == ["uvloop"]
    assert not hasattr(module.Loop.create_connection, "__wrapped__")


def test_a_probe_for_a_module_that_is_never_imported_reports_nothing(
    observer: tuple[NativeTransportObserver, _Sink], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obs, sink = observer
    _fake_package(tmp_path, "grpc")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    obs.install()
    assert importlib.util.find_spec("grpc") is not None  # an optional-dependency probe
    assert sink.transports == []


def test_a_failing_import_reports_nothing_and_still_fails(
    observer: tuple[NativeTransportObserver, _Sink], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obs, sink = observer
    (tmp_path / "uvloop.py").write_text("raise RuntimeError('broken install')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    obs.install()
    with pytest.raises(RuntimeError, match="broken install"):
        importlib.import_module("uvloop")
    assert sink.transports == []


def test_other_imports_and_a_missing_transport_are_untouched(
    observer: tuple[NativeTransportObserver, _Sink]
) -> None:
    obs, sink = observer
    obs.install()
    import json as _json  # noqa: F401 -- already loaded; and a not-installed name:

    with pytest.raises(ImportError):
        importlib.import_module("grpc_definitely_not_installed_xyz")
    assert sink.events == []


def test_the_sweep_at_exit_catches_a_transport_loaded_behind_the_hook(
    observer: tuple[NativeTransportObserver, _Sink], monkeypatch: pytest.MonkeyPatch
) -> None:
    obs, sink = observer
    obs.install()
    monkeypatch.setitem(sys.modules, "uvloop", type(sys)("uvloop"))  # no import statement
    obs.sweep()
    obs.sweep()
    assert sink.transports == ["uvloop"]


def test_a_broken_observer_never_breaks_the_workload(
    observer: tuple[NativeTransportObserver, _Sink], monkeypatch: pytest.MonkeyPatch
) -> None:
    obs, _ = observer
    monkeypatch.setattr(sys, "meta_path", None)
    assert obs.install() is False  # reported as "not installed", never raised


def test_the_event_goes_to_the_replay_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "events.jsonl"
    for name in NATIVE_TRANSPORTS:  # whatever other tests in this process imported
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setitem(sys.modules, "grpc", type(sys)("grpc"))
    obs = NativeTransportObserver(EventLog(log))
    try:
        obs.install()
    finally:
        obs.uninstall()
    (line,) = [json.loads(x) for x in log.read_text().splitlines()]
    assert line["event"] == NATIVE_TRANSPORT_EVENT == "native_transport_loaded"
    assert line["transport"] == "grpc"


_LOAD_NOVAFABRIC = r"""
import importlib, json, pkgutil, sys
sys.path.insert(0, sys.argv[2])  # -I ignores PYTHONPATH
from novafabric.replay._child_observer import EventLog, NativeTransportObserver
obs = NativeTransportObserver(EventLog(sys.argv[1]))
assert obs.install() is True
skipped = []
for pkg in ("novafabric.capture", "novafabric.otel", "novafabric.client", "novafabric.cli.main"):
    mod = importlib.import_module(pkg)
    for info in pkgutil.walk_packages(getattr(mod, "__path__", []), pkg + "."):
        try:
            importlib.import_module(info.name)
        except Exception as exc:  # an optional extra that is not installed
            skipped.append(info.name + ": " + type(exc).__name__)
sys.modules["novafabric.cli.main"].app.registered_commands  # loads every command
obs.sweep()
from novafabric.replay._child_observer import NATIVE_TRANSPORTS
print(json.dumps({"loaded": [n for n in NATIVE_TRANSPORTS if n in sys.modules],
                  "imported": len(sys.modules), "skipped": skipped}))
"""


def test_novafabrics_own_capture_and_exporter_modules_do_not_create_a_gap(tmp_path: Path) -> None:
    """A workload that imports NovaFabric's capture, OTel exporter and client modules is not
    flagged by that alone: none of them loads grpcio or uvloop, so a gap names the workload's
    own transport, never ours. If one of them started to load one, this fails and the loaded
    transport has to be documented in docs/architecture/replay-modes.md."""
    log = tmp_path / "events.jsonl"
    done = subprocess.run(
        [sys.executable, "-I", "-c", _LOAD_NOVAFABRIC, str(log), str(REPO / "src")],
        capture_output=True, text=True, timeout=120,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.splitlines()[-1])
    assert result["imported"] > 200, result  # it really imported NovaFabric, not nothing
    assert result["loaded"] == [], result
    assert not log.exists() or log.read_text() == ""


# ── native code in no list ───────────────────────────────────────────────────


def _elf(
    symbols: list[tuple[str, bool]], *, bits: int = 64, order: str = "<", sections: str = "",
    dynsym: bool = True,
) -> bytes:
    """A shared object with only a symbol table: ``[(name, imported)]``."""
    names, table = b"\0", bytes(24 if bits == 64 else 16)
    for name, imported in symbols:
        at, names = len(names), names + name.encode() + b"\0"
        index = 0 if imported else 1
        table += (
            struct.pack(order + "IBBHQQ", at, 0x12, 0, index, 0, 0) if bits == 64
            else struct.pack(order + "IIIBBH", at, 0, 0, 0x12, 0, index)
        )
    titles = b"\0.dynsym\0" + sections.encode() + b"\0"
    head = 64 if bits == 64 else 52
    at_table, at_names = head, head + len(table)
    at_titles = at_names + len(names)
    form = order + ("IIQQQQIIQQ" if bits == 64 else "IIIIIIIIII")
    rows = [(0,) * 10, (1, 11 if dynsym else 1, 0, 0, at_table, len(table), 2, 0, 0, 0),
            (0, 3, 0, 0, at_names, len(names), 0, 0, 0, 0),
            (0, 3, 0, 0, at_titles, len(titles), 0, 0, 0, 0),
            (9, 1, 0, 0, 0, 0, 0, 0, 0, 0)]  # named by *sections*
    at_rows = at_titles + len(titles)
    ident = b"\x7fELF" + bytes([2 if bits == 64 else 1, 1 if order == "<" else 2, 1]) + bytes(9)
    size = struct.calcsize(form)
    header = ident + (
        struct.pack(order + "HHIQQQIHHHHHH", 3, 62, 1, 0, 0, at_rows, 0, 64, 0, 0, size, 5, 3)
        if bits == 64
        else struct.pack(order + "HHIIIIIHHHHHH", 3, 3, 1, 0, 0, at_rows, 0, 52, 0, 0, size, 5, 3)
    )
    return header + table + names + titles + b"".join(struct.pack(form, *row) for row in rows)


@pytest.mark.parametrize("bits", [64, 32])
@pytest.mark.parametrize("order", ["<", ">"])
def test_a_library_that_imports_a_socket_call_can_open_connections(
    tmp_path: Path, bits: int, order: str
) -> None:
    def says(symbols: list[tuple[str, bool]], **more: Any) -> bool:
        (tmp_path / "lib.so").write_bytes(_elf(symbols, bits=bits, order=order, **more))
        return opens_connections(str(tmp_path / "lib.so"))

    for call in ("connect", "sendto", "sendmsg", "sendmmsg"):
        assert says([("malloc", True), (call, True)])
    assert not says([("malloc", True), ("SSL_connect", True), ("getaddrinfo", True)])
    assert not says([("malloc", True), ("connect", False)])  # its own function of that name
    # The Go runtime makes its system calls itself, so its imports show nothing.
    assert says([("malloc", True)], sections=".go.buildinfo")


@pytest.mark.parametrize(
    "data",
    [_elf([], dynsym=False), _elf([("malloc", True)])[:200], b"\x7fELF", b"\x7fELF" + b"\xff" * 300],
)
def test_a_library_that_cannot_be_read_may_open_connections(tmp_path: Path, data: bytes) -> None:
    (tmp_path / "lib.so").write_bytes(data)
    assert opens_connections(str(tmp_path / "lib.so"))
    assert opens_connections(str(tmp_path / "gone.so (deleted)"))


def test_a_mapped_file_that_is_no_library_opens_none(tmp_path: Path) -> None:
    (tmp_path / "cache.bin").write_bytes(b"\0" * 100)
    assert not opens_connections(str(tmp_path / "cache.bin"))
    assert not opens_connections(str(tmp_path / "ffi1234 (deleted)"))


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("/v/lib/python3.12/site-packages/hf_xet/hf_xet.abi3.so", "hf_xet"),
        ("/v/lib/python3.12/site-packages/psycopg_binary.libs/libpq-e9.so.5", "psycopg_binary"),
        ("/v/lib/python3.12/site-packages/_duckdb.abi3.so", "_duckdb"),
        ("/usr/lib/python3/dist-packages/acme/x.so", "acme"),
        ("/home/someone/secret-project/libcurl.so.4.8.0", "libcurl"),
    ],
)
def test_the_name_of_a_library_is_its_package_never_its_path(path: str, name: str) -> None:
    assert library_name(path) == name


class _Libraries(_Sink):
    @property
    def names(self) -> list[str]:
        return [f["library"] for e, f in self.events if e == NATIVE_LIBRARY_EVENT]


def _maps(tmp_path: Path, *paths: str, access: str = "r-xp") -> Path:
    file = tmp_path / "maps"
    file.write_text("".join(f"7f00-7f01 {access} 0000 08:01 42   {p}\n" for p in paths))
    return file


def test_a_library_is_reported_once_and_known_ones_never(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    dials = _elf([("connect", True)])
    paths = []
    for name in ("acme/a.so", "acme.libs/liba-1.so.2", "grpc/_cython/cygrpc.so", "uvloop/loop.so",
                 "cryptography/hazmat/bindings/_rust.abi3.so", "pillow.libs/libxcb-90.so.1.1.0",
                 "libc.so.6", "libcrypto.so.3", "libdb-5.3.so", "libnss_resolve.so.2", "libnss3.so", "plain.so"):
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_bytes(_elf([("malloc", True)]) if name == "plain.so" else dials)
        paths.append(str(site / name))
    sink = _Libraries()
    obs = NativeLibraryObserver(sink, maps=str(_maps(tmp_path, *paths, "[vdso]")))
    obs.sweep()
    obs.sweep()
    # grpc and uvloop report themselves, by use.
    assert sink.names == ["acme", "libnss3"]


def test_a_library_mapped_only_as_data_is_not_loaded(tmp_path: Path) -> None:
    (tmp_path / "a.so").write_bytes(_elf([("connect", True)]))
    sink = _Libraries()
    maps = _maps(tmp_path, str(tmp_path / "a.so"), access="r--p")
    NativeLibraryObserver(sink, maps=str(maps)).sweep()
    assert sink.names == []


def test_the_library_events_of_a_process_are_bounded(tmp_path: Path) -> None:
    paths = []
    for i in range(NATIVE_LIBRARY_CAP + 30):
        (tmp_path / f"lib{i}.so").write_bytes(_elf([("connect", True)]))
        paths.append(str(tmp_path / f"lib{i}.so"))
    sink = _Libraries()
    NativeLibraryObserver(sink, maps=str(_maps(tmp_path, *paths))).sweep()
    assert len(sink.names) == NATIVE_LIBRARY_CAP


def test_a_process_whose_libraries_cannot_be_listed_goes_on(tmp_path: Path) -> None:
    obs = NativeLibraryObserver(_Libraries(), maps=str(tmp_path / "none"))
    assert obs.install() is False
    obs.sweep()  # never raises
    obs.uninstall()


_KILLED = r"""
import os, sys
from novafabric.replay._child_observer import EventLog, NativeLibraryObserver
assert NativeLibraryObserver(EventLog(sys.argv[1])).install()
import {module}
os._exit(0)  # no atexit: as a server that is killed
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/self/maps")
@pytest.mark.parametrize(
    ("module", "names"), [("psycopg", ["psycopg_binary"]), ("pydantic_core", [])]
)
def test_a_library_is_reported_when_it_is_loaded(
    tmp_path: Path, module: str, names: list[str]
) -> None:
    if importlib.util.find_spec(module.partition(".")[0]) is None:
        pytest.skip(f"{module} is not installed")
    log = tmp_path / "events.jsonl"
    done = subprocess.run(
        [sys.executable, "-c", _KILLED.replace("{module}", module), str(log)],
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(REPO / "src")},
    )
    assert done.returncode == 0, done.stderr
    lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    assert [x["library"] for x in lines] == names


def test_libraries_that_cannot_be_examined_leave_coverage_partial(tmp_path: Path) -> None:
    """A Linux process that cannot read its list of mapped libraries: a compiled client in
    no listed transport would connect unseen, so the coverage is not complete."""
    sink = _Sink()
    obs = NativeLibraryObserver(sink, maps=str(tmp_path / "none"))
    assert obs.install() is False
    assert [event for event, _ in sink.events] == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]

    report = summarize(
        [], [],
        [{"event": "network_observer_installed", "pid": 10},
         {"event": NATIVE_LIBRARIES_UNEXAMINED_EVENT, "pid": 10}],
        divergence_policy="fail", substitute_tools=True,
    )

    assert report.network_observation_coverage == "partial"
    assert report.unlisted_native_libraries == set()  # none is named: none was read
    assert report.as_dict().keys() == _fold([]).keys()
    check = _coverage_check(report)
    assert check is not None and check.equal is None
    assert "compiled libraries could not be examined" in str(check.note)


_MAPPED_LATE = r"""
import os, sys
from novafabric.replay._child_observer import EventLog, NativeLibraryObserver
assert NativeLibraryObserver(EventLog(sys.argv[1]), maps=sys.argv[2]).install()
# Mapped after the last look, as a library that another library loads is.
with open(sys.argv[2], "a") as maps:
    maps.write("7f00-7f01 r-xp 0000 08:01 42   " + sys.argv[3] + "\n")
os._exit(7)
"""


def test_the_libraries_are_looked_at_again_before_os_exit(tmp_path: Path) -> None:
    library = tmp_path / "site-packages" / "acme" / "a.so"
    library.parent.mkdir(parents=True)
    library.write_bytes(_elf([("connect", True)]))
    log = tmp_path / "events.jsonl"

    done = subprocess.run(
        [sys.executable, "-c", _MAPPED_LATE, str(log), str(_maps(tmp_path)), str(library)],
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(REPO / "src")},
    )

    assert done.returncode == 7, done.stderr
    assert [json.loads(x)["library"] for x in log.read_text().splitlines()] == ["acme"]


# Off Linux there is no list of mapped libraries (``maps=None``): the compiled Python
# modules are looked at instead (ADR-0319 amendment 7). Each case runs in its own process,
# whose compiled modules are its own.

_OFF_LINUX = r"""
import importlib.machinery, os, sys, types
from novafabric.replay._child_observer import EventLog, NativeLibraryObserver
observer = NativeLibraryObserver(EventLog(sys.argv[1]), maps=None)
assert observer.install()
SUFFIX = importlib.machinery.EXTENSION_SUFFIXES[0]
def compiled(name, file):
    module = types.ModuleType(name)
    module.__file__ = file + SUFFIX
    sys.modules[name] = module
"""


def _off_linux(tmp_path: Path, body: str) -> list[str]:
    log = tmp_path / "events.jsonl"
    done = subprocess.run(
        [sys.executable, "-c", _OFF_LINUX + body, str(log)],
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(REPO / "src")},
    )
    assert done.returncode == 0, done.stderr
    lines = log.read_text().splitlines() if log.exists() else []
    return [json.loads(x)["event"] for x in lines]


@pytest.mark.parametrize(
    "body",
    [
        "",
        # what the replay itself loads, and the standard library's compiled modules
        "import novafabric.replay._dispatcher, _json, _sqlite3, _ssl, decimal, ctypes",
        "compiled('cryptography.hazmat.bindings._rust',"
        " '/v/site-packages/cryptography/hazmat/bindings/_rust')",
        "import ctypes; ctypes.CDLL(None)",
    ],
    ids=["nothing", "the-replay-and-stdlib", "a-quiet-package", "ctypes-on-the-c-library"],
)
def test_off_linux_a_replay_with_no_other_compiled_code_is_not_partial(
    tmp_path: Path, body: str
) -> None:
    assert _off_linux(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        "compiled('acme._a', '/v/site-packages/acme/_a'); observer.sweep()",
        "compiled('acme', '/srv/build/acme'); observer.sweep()",
        # seen at exit, and before os._exit, which runs no exit handler
        "compiled('acme', '/v/site-packages/acme')",
        "compiled('acme', '/v/site-packages/acme'); os._exit(0)",
        # a library a package opens through ctypes is compiled code too
        "import ctypes\n"
        "try: ctypes.CDLL('/v/site-packages/acme.libs/liba.dylib')\n"
        "except OSError: pass",
        # the list of modules cannot be read: fail closed
        "sys.modules = None; observer.sweep(); os._exit(0)",
    ],
    ids=["installed", "elsewhere", "at-exit", "os-exit", "ctypes-dlopen", "unreadable"],
)
def test_off_linux_other_compiled_code_leaves_coverage_partial(
    tmp_path: Path, body: str
) -> None:
    assert _off_linux(tmp_path, body) == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]


def test_off_linux_a_compiled_module_is_seen_when_it_is_imported(tmp_path: Path) -> None:
    pytest.importorskip("ormsgpack")
    assert _off_linux(tmp_path, "import ormsgpack; os._exit(0)") == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]


# A compiled module loaded by file is in no ``sys.modules``; ``ctypes`` and ``cffi`` open a
# library by path without any module at all.

_BY_FILE = r"""
import glob, shutil
folder = importlib.util.find_spec("ormsgpack").submodule_search_locations[0]
[found] = glob.glob(folder + "/ormsgpack*" + SUFFIX)
spec = importlib.util.spec_from_file_location("ormsgpack", shutil.copy(found, os.path.dirname(sys.argv[1])))
module = importlib.util.module_from_spec(spec)
"""


@pytest.mark.parametrize(
    "body",
    ["", "spec.loader.exec_module(module)\nassert 'ormsgpack' not in sys.modules"],
    ids=["created", "executed"],
)
def test_off_linux_a_compiled_module_loaded_by_its_file_is_seen(
    tmp_path: Path, body: str
) -> None:
    pytest.importorskip("ormsgpack")
    events = _off_linux(tmp_path, "import importlib.util\n" + _BY_FILE + body)
    assert events == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]


@pytest.mark.parametrize(
    "body",
    [
        # a known name says nothing about a file that no package installed
        "compiled('yaml', '/app/yaml'); observer.sweep()",
        "compiled('select', '/app/select'); observer.sweep()",
        "import ctypes\ntry: ctypes.CDLL('/app/libclient.so')\nexcept OSError: pass",
        "import ctypes\ntry: ctypes.CDLL('./client.so')\nexcept OSError: pass",
        "import ctypes\ntry: ctypes.CDLL('/usr/lib/../../app/libclient.so')\nexcept OSError: pass",
    ],
    ids=["quiet-name", "stdlib-name", "ctypes-path", "ctypes-relative", "ctypes-dots"],
)
def test_off_linux_a_library_outside_the_system_and_the_packages_counts(
    tmp_path: Path, body: str
) -> None:
    assert _off_linux(tmp_path, body) == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]


@pytest.mark.parametrize(
    "name", ["/usr/lib/libnovafabric-none.so", "/System/Library/none.dylib", "libz.so.1"],
    ids=["system-path", "macos-system-path", "bare-name"],
)
def test_off_linux_a_system_library_is_not_counted(tmp_path: Path, name: str) -> None:
    body = f"import ctypes\ntry: ctypes.CDLL({name!r})\nexcept OSError: pass"
    assert _off_linux(tmp_path, body) == []


# A real library to open: a copy of one that is installed, under a name of our own.
_COPY = r"""
import importlib.util, shutil
origin = importlib.util.find_spec("_cffi_backend").origin
path = shutil.copy(origin, os.path.join(os.path.dirname(sys.argv[1]), "client.so"))
"""


@pytest.mark.parametrize(
    "body",
    [
        "import cffi\ncffi.FFI().dlopen(path)",
        "import cffi\nos.chdir(os.path.dirname(path))\ncffi.FFI().dlopen('./client.so')",
        # the class that prebuilt cffi modules use
        "import _cffi_backend\n_cffi_backend.FFI().dlopen(path)",
    ],
    ids=["ffi", "ffi-relative", "prebuilt-ffi"],
)
def test_off_linux_a_library_opened_through_cffi_counts(tmp_path: Path, body: str) -> None:
    pytest.importorskip("_cffi_backend")
    assert _off_linux(tmp_path, _COPY + body) == [NATIVE_LIBRARIES_UNEXAMINED_EVENT]


def test_off_linux_watching_cffi_changes_nothing_a_workload_sees(tmp_path: Path) -> None:
    pytest.importorskip("_cffi_backend")
    body = """
import _cffi_backend, ctypes
watched = _cffi_backend.FFI
base = watched.__bases__[0]
assert isinstance(base(), watched) and isinstance(watched(), watched)
watched().dlopen(None)
import cffi
cffi.FFI().dlopen(None)
observer.uninstall()
assert _cffi_backend.FFI is base and _cffi_backend.load_library.__module__ != observer.__module__
"""
    assert _off_linux(tmp_path, body) == []


def test_off_linux_the_dispatcher_of_a_replay_loads_nothing_that_counts(tmp_path: Path) -> None:
    """The replay's hooks import the libraries they serve, compiled helpers included. With
    whatever this environment has installed, none of them may make every replay partial."""
    (tmp_path / "models.json").write_text("[]")
    log = tmp_path / "events.jsonl"
    done = subprocess.run(
        [
            sys.executable, "-c",
            "from novafabric.replay._child_observer import NativeLibraryObserver\n"
            "NativeLibraryObserver.__init__.__kwdefaults__['maps'] = None\n"
            "from novafabric.replay._dispatcher import install_from_env\n"
            "install_from_env()\n",
        ],
        capture_output=True, text=True, timeout=120,
        env={
            "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(REPO / "src"),
            "NOVAFABRIC_REPLAY_QUEUE_PATH": str(tmp_path / "models.json"),
            "NOVAFABRIC_REPLAY_EVENTS_PATH": str(log),
        },
    )
    assert done.returncode == 0, done.stderr
    events = [json.loads(x)["event"] for x in log.read_text().splitlines()]
    assert "network_observer_installed" in events
    assert NATIVE_LIBRARIES_UNEXAMINED_EVENT not in events


def test_uninstalling_gives_os_exit_back(tmp_path: Path) -> None:
    original = os._exit
    obs = NativeLibraryObserver(_Sink(), maps=str(_maps(tmp_path)))
    assert obs.install()
    try:
        assert os._exit is not original
    finally:
        obs.uninstall()
    assert os._exit is original
