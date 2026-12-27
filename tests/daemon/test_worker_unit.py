import os
import signal
import socket
import threading
import time

import pytest

from novafabric.daemon import worker as worker_mod
from novafabric.daemon.protocol import send_fds, write_frame

_JOIN_S = 30.0
"""Generous on purpose: `join` returns the moment the thread ends, so a large
budget costs nothing when passing. Under `make test-par`'s 20 workers the old
3s budget expired before the watcher was scheduled, and because
`Thread.join(timeout=...)` does NOT raise, the assertion then ran against an
empty list and reported `assert 2 in []` — which reads as a wrong signal rather
than a thread that never finished."""


def _join_finished(t: threading.Thread) -> None:
    """Join *t*, and fail saying so if it is still running."""
    t.join(timeout=_JOIN_S)
    assert not t.is_alive(), (
        f"cancel watcher still running after {_JOIN_S}s — the assertions below "
        "would otherwise test an empty result and blame the signal"
    )



def test_apply_env_replaces_environ(monkeypatch):
    saved = dict(os.environ)
    try:
        worker_mod._apply_env({"FOO": "bar"})
        assert os.environ.get("FOO") == "bar"
        assert "PATH" not in os.environ or os.environ.get("PATH") is not None
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_cancel_watcher_clean_exit_no_killpg(monkeypatch):
    killed = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda pg, sig: killed.append(sig))
    a, b = socket.socketpair()
    done = threading.Event()
    t = worker_mod._start_cancel_watcher(b, done)
    time.sleep(0.1)
    done.set()  # run finished cleanly
    _join_finished(t)
    assert killed == []  # never signalled the group on a clean finish
    a.close()
    b.close()


def test_cancel_watcher_signals_group_on_signal_frame(monkeypatch):
    killed = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda pg, sig: killed.append(sig))
    monkeypatch.setattr(worker_mod, "_GRACE_KILL_S", 0.0)
    a, b = socket.socketpair()
    done = threading.Event()
    t = worker_mod._start_cancel_watcher(b, done)
    write_frame(a, {"op": "signal", "signum": int(signal.SIGINT)})
    _join_finished(t)
    assert int(signal.SIGINT) in killed
    assert int(signal.SIGKILL) in killed  # escalation after grace
    a.close()
    b.close()


def test_cancel_watcher_signals_group_on_client_disconnect(monkeypatch):
    killed = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda pg, sig: killed.append(sig))
    monkeypatch.setattr(worker_mod, "_GRACE_KILL_S", 0.0)
    a, b = socket.socketpair()
    done = threading.Event()
    t = worker_mod._start_cancel_watcher(b, done)
    a.close()  # client vanished → EOF → cancel
    _join_finished(t)
    assert int(signal.SIGTERM) in killed
    b.close()


def test_the_worker_outlives_the_runners_own_escalation():
    """Review capture-runners-03: on cancel the watcher SIGTERMs the worker's group;
    the local runner forwards it to the workload's own session and SIGKILLs that
    after ``INTERRUPT_GRACE_S``. The watcher's SIGKILL of the worker must come
    later, or a workload that ignores SIGTERM outlives a dead worker, orphaned."""
    from novafabric.runners._local import INTERRUPT_GRACE_S

    assert worker_mod._GRACE_KILL_S > INTERRUPT_GRACE_S + 1.0


def _run_worker_in_process(monkeypatch, request):
    """`run_worker` with its process-wide effects stubbed; returns the env it applied."""
    applied = {}

    request = {
        "umask": 0o022, "gid": os.getegid(), "groups": sorted(os.getgroups()), **request
    }
    monkeypatch.setattr(worker_mod, "_adopt_stdio", lambda fds: None)
    monkeypatch.setattr(worker_mod.os, "umask", lambda mask: 0)
    monkeypatch.setattr(worker_mod, "_apply_env", lambda env: applied.update(env=env))
    monkeypatch.setattr(worker_mod, "_adopt_signals", lambda ignored: None)
    monkeypatch.setattr(worker_mod, "_await_start", lambda conn: [0, 1, 2])
    monkeypatch.setattr(worker_mod, "_start_cancel_watcher", lambda *a: None)
    monkeypatch.setattr(worker_mod, "_run_capture", lambda command: 0)
    monkeypatch.setattr(worker_mod, "write_frame", lambda *a: None)
    monkeypatch.setattr(worker_mod.os, "chdir", lambda path: None)
    monkeypatch.setattr(worker_mod.os, "setpgrp", lambda: None)
    worker_mod.run_worker(object(), request)  # type: ignore[arg-type]
    return applied["env"]


def test_an_empty_environment_stays_empty(monkeypatch):
    assert _run_worker_in_process(monkeypatch, {"argv": ["true"], "env": {}}) == {}


def test_a_missing_environment_is_the_daemons(monkeypatch):
    assert _run_worker_in_process(monkeypatch, {"argv": ["true"]}) == dict(os.environ)


@pytest.mark.parametrize(
    "frame",
    [
        {"op": "signal", "signum": "abc"},
        {"op": "signal", "signum": None},
        {"op": "signal", "signum": int(signal.SIGKILL)},
        {"op": "signal", "signum": 10**9},
        [1],
    ],
    ids=["text", "null", "other-signal", "out-of-range", "not-an-object"],
)
def test_cancel_watcher_sends_only_sigint_or_sigterm(monkeypatch, frame):
    killed = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda pg, sig: killed.append(sig))
    monkeypatch.setattr(worker_mod, "_GRACE_KILL_S", 0.0)
    a, b = socket.socketpair()
    done = threading.Event()
    t = worker_mod._start_cancel_watcher(b, done)
    write_frame(a, frame)
    _join_finished(t)
    assert killed == [signal.SIGTERM, signal.SIGKILL]
    a.close()
    b.close()


def test_only_a_second_signal_frame_kills_during_finalisation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[int] = []
    monkeypatch.setattr(worker_mod.os, "killpg", lambda _pgrp, signum: sent.append(signum))
    monkeypatch.setattr(worker_mod, "_GRACE_KILL_S", 0.0)
    finalising, done = threading.Event(), threading.Event()
    finalising.set()
    a, b = socket.socketpair()
    try:
        watcher = worker_mod._start_cancel_watcher(b, done, finalising)
        write_frame(a, {"op": "signal", "signum": int(signal.SIGTERM)})
        watcher.join(timeout=1)
        assert sent == [signal.SIGTERM]
        write_frame(a, {"op": "signal", "signum": int(signal.SIGTERM)})
        watcher.join(timeout=5)
        assert sent == [signal.SIGTERM, signal.SIGKILL]
    finally:
        done.set()
        a.close()
        b.close()


@pytest.mark.parametrize("reply", [{"op": "start"}, None, {"op": "signal", "signum": 2}])
def test_only_start_lets_the_run_begin(reply):
    ours, theirs = socket.socketpair()
    devnull = os.open(os.devnull, os.O_RDWR)
    with ours, theirs:
        send_fds(ours, [devnull, devnull, devnull])
        if reply is None:
            ours.shutdown(socket.SHUT_WR)  # the client stopped waiting
        else:
            write_frame(ours, reply)
        fds = worker_mod._await_start(theirs)
    os.close(devnull)
    if reply == {"op": "start"}:
        assert fds is not None and len(fds) == 3
        for fd in fds:
            os.close(fd)
    else:
        assert fds is None


def test_a_client_that_has_gone_starts_nothing():
    ours, theirs = socket.socketpair()
    ours.close()
    with theirs:
        assert worker_mod._await_start(theirs) is None


@pytest.fixture
def _restored_signals():
    names = (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM)
    previous = {sig: signal.getsignal(sig) for sig in names}
    yield
    for sig, handler in previous.items():
        signal.signal(sig, handler)


def test_the_run_takes_the_callers_signals_not_the_daemons(_restored_signals):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a daemon started in the background
    worker_mod._adopt_signals([])
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
    worker_mod._adopt_signals([int(signal.SIGINT), int(signal.SIGHUP)])
    assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    assert signal.getsignal(signal.SIGQUIT) is signal.SIG_DFL


def test_a_cancel_uses_a_signal_the_run_does_not_ignore(_restored_signals):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    assert worker_mod._deliverable(int(signal.SIGTERM)) == int(signal.SIGHUP)
    assert worker_mod._deliverable(int(signal.SIGINT)) == int(signal.SIGINT)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, None),
        ({"umask": None}, "bad-request"),
        ({"umask": True}, "bad-request"),
        ({"umask": 0o1000}, "bad-request"),
        ({"gid": -1}, "different-groups"),
        ({"groups": [-1]}, "different-groups"),
    ],
    ids=["same", "no-umask", "not-a-number", "out-of-range", "other-gid", "other-groups"],
)
def test_a_run_that_would_not_match_a_direct_capture_is_refused(
    tmp_path, monkeypatch, change, reason
):
    monkeypatch.chdir(tmp_path)
    request = {
        "umask": 0o077, "gid": os.getegid(), "groups": sorted(os.getgroups()), **change
    }
    assert worker_mod._refusal(request) == reason


@pytest.mark.parametrize(
    ("exc", "status"),
    [
        (SystemExit(None), 0),
        (SystemExit(0), 0),
        (SystemExit(7), 7),
        (SystemExit("no"), 1),
        (KeyboardInterrupt(), 130),
        (RuntimeError("quoted content"), 1),
    ],
)
def test_the_exit_status_is_that_of_a_direct_capture(capsys, exc, status):
    assert worker_mod._exit_status(exc) == status
    assert "quoted content" not in capsys.readouterr().err
