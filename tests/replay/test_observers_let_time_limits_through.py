"""A signal handler of the replayed program may raise while an observer runs.

A time limit set with ``signal.setitimer`` does that. The observers swallow their own
errors, and must not take the program's for one: the limit has to end the operation, as
it does without a replay.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from novafabric.replay._contract import read_events
from novafabric.replay._event_log_integrity import missing_events, read_ledgers

_CHILD = textwrap.dedent("""
    import json, os, pathlib, signal, socket, subprocess, sys
    from novafabric.replay import _child_observer as module

    work, form, where = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    log = module.EventLog(work / "events.jsonl")
    log.emit("first")

    class Limit(Exception):
        pass

    def own(number, frame):
        raise Limit

    def os_error(number, frame):
        raise TimeoutError

    signal.signal(signal.SIGALRM, {"own": own, "os_error": os_error}.get(form, own))
    datagram = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer = socket.create_server(("127.0.0.1", 0))
    done = []

    def run_program():
        subprocess.run(["touch", str(work / "ran")])
        done.append(1)

    def connect():
        with socket.socket() as client:
            client.connect(peer.getsockname())
            done.append(1)

    def send():
        datagram.sendto(b"x", ("127.0.0.1", 9))
        done.append(1)

    def look_up():
        socket.getaddrinfo("192.0.2.1.invalid", 9, flags=socket.AI_NUMERICHOST)

    def import_transport():
        import pycurl
        done.append(1)

    processes, sockets = module.ProcessObserver(log), module.SocketObserver(log)
    native = module.NativeTransportObserver(log)
    (work / "pycurl.py").write_text("")
    sys.path.insert(0, str(work))

    # what is observed, what is done, and the call of the observer the signal arrives in
    observer, operation, owner, name = {
        "process": (processes, run_program, module, "program_name"),
        "popen_env": (None, run_program, module, "_propagated_env"),
        "child_env": (None, run_program, module.os, "fspath"),
        "connect": (sockets, connect, module, "is_loopback_host"),
        "datagram": (sockets, send, sockets._counter, "seen"),
        "lookup": (sockets, look_up, module, "is_loopback_host"),
        "transport": (native, import_transport, log, "emit"),
        "line": (processes, run_program, module, "_append_event_line"),
        "ledger": (processes, run_program, module.os, "pwrite"),
    }[where]
    if where == "connect":
        sockets._counter._cap = 0  # past the cap each host is looked at
    if where == "popen_env":
        module.install_env_propagation(lambda env: None)
    if where == "child_env":
        def propagate(env):  # as child_env reads the mapping the program gave
            return module.child_env(env)
        os.environ[module.OBSERVE_ENV] = str(work / "events.jsonl")
        os.environ[module.SITE_ENV] = str(work)
        module.install_env_propagation(propagate)

        class Env(dict):
            asked = 0

            def items(self):
                self.asked += 1
                if self.asked == 1:  # Popen itself asks too, after the observer
                    interrupted()
                return super().items()

        def operation():
            subprocess.run(["touch", str(work / "ran")], env=Env(os.environ))
            done.append(1)
    if observer is not None:
        assert observer.install()
    real = getattr(owner, name)

    def interrupted(*args, **kwargs):
        if where != "child_env":
            setattr(owner, name, real)
        if form == "defect":
            raise ValueError("a defect of the observer")
        signal.raise_signal(signal.SIGALRM)
        return real(*args, **kwargs)

    if where != "child_env":
        setattr(owner, name, interrupted)
    try:
        operation()
    except (Limit, TimeoutError):
        seen = "limit"
    except socket.gaierror:
        seen = "done"
    else:
        seen = "done"
    print(json.dumps([seen, bool(done), (work / "ran").exists()]))
""")

_PLACES = [
    "process", "popen_env", "child_env", "connect", "datagram", "lookup", "transport",
    "line", "ledger",
]


def _replayed(work: Path, form: str, where: str) -> list[object]:
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(work), form, where],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return list(json.loads(proc.stdout))


@pytest.mark.parametrize("form", ["own", "os_error"])
@pytest.mark.parametrize("where", _PLACES)
def test_a_time_limit_that_ends_in_an_observer_stops_the_operation(
    tmp_path: Path, form: str, where: str
) -> None:
    assert _replayed(tmp_path, form, where) == ["limit", False, False]


@pytest.mark.parametrize("where", ["process", "popen_env", "datagram", "lookup"])
def test_a_defect_of_an_observer_does_not_stop_the_operation(tmp_path: Path, where: str) -> None:
    seen, _done, _ran = _replayed(tmp_path, "defect", where)
    assert seen == "done"


@pytest.mark.parametrize("form", ["own", "os_error"])
def test_a_line_a_time_limit_kept_from_the_log_is_known_to_be_missing(
    tmp_path: Path, form: str
) -> None:
    """Also when it was the last one: the log would else read complete without it."""
    _replayed(tmp_path, form, "line")
    log = tmp_path / "events.jsonl"
    events = read_events(log)
    assert [e["event"] for e in events if "event" in e][:1] == ["first"]
    assert "child_process" not in {e.get("event") for e in events}
    assert missing_events([*events, *read_ledgers(log)]) == 1
