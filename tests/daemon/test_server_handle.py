import os
import socket
import struct
import threading

import pytest

from novafabric.daemon import server as server_mod
from novafabric.daemon.protocol import read_frame, write_frame
from novafabric.daemon.server import CaptureDaemon


def _daemon(tmp_path, **kw):
    return CaptureDaemon(socket_path=tmp_path / "run" / "capture.sock", **kw)


def test_handle_rejects_other_uid(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: False)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    d._handle(a)
    msg = read_frame(b)
    assert msg["event"] == "error"
    assert msg["reason"] == "uid-denied"
    b.close()


def test_handle_bad_op(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    write_frame(b, {"op": "nonsense"})
    d._handle(a)
    msg = read_frame(b)
    assert msg["event"] == "error"
    assert msg["reason"] == "bad-op"
    b.close()


def test_handle_busy_when_at_capacity(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    d = _daemon(tmp_path, max_concurrency=0)  # always "busy" before any fork
    a, b = socket.socketpair()
    write_frame(b, {"op": "capture-2", "argv": ["x"]})
    d._handle(a)
    msg = read_frame(b)
    assert msg["event"] == "error"
    assert msg["reason"] == "busy"
    b.close()


def test_handle_probe_disconnect_no_fork(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    forked = {"count": 0}
    monkeypatch.setattr(server_mod.os, "fork", lambda: forked.__setitem__("count", 1))
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    b.close()  # bare probe: client closes without sending a frame
    d._handle(a)
    assert forked["count"] == 0  # read_frame None → no fork


def test_handle_forks_for_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    # Pretend to be the parent side of fork (returns a pid, child branch skipped).
    monkeypatch.setattr(server_mod.os, "fork", lambda: 4242)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    write_frame(b, {"op": "capture-2", "argv": ["echo"]})
    d._handle(a)
    assert 4242 in d._active
    b.close()


def test_on_term_sets_stop(tmp_path):
    d = _daemon(tmp_path)
    d.bind()
    d._on_term(15, None)
    assert d._stop is True
    assert d._sock is None
    d.close()


def test_reap_discards_exited_child(tmp_path):
    import time

    d = _daemon(tmp_path)
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    d._active.add(pid)
    # Poll _reap until the child is collected (avoids a WNOHANG timing race).
    for _ in range(100):
        d._reap(17, None)
        if pid not in d._active:
            break
        time.sleep(0.02)
    assert pid not in d._active


@pytest.mark.parametrize(
    "body",
    [b"not json", b"\xff\xfe", b"[1]", b"[" * 100_000],
    ids=["not-json", "not-utf8", "not-an-object", "too-deeply-nested"],
)
def test_handle_survives_a_malformed_frame(tmp_path, monkeypatch, body):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    b.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    b.sendall(struct.pack(">I", len(body)) + body)
    d._handle(a)  # an exception here would end serve_forever
    assert a.fileno() == -1
    b.close()


def test_handle_drops_a_client_that_sends_no_request(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(server_mod, "REQUEST_TIMEOUT_S", 0.1, raising=False)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    handler = threading.Thread(target=d._handle, args=(a,), daemon=True)
    handler.start()
    handler.join(timeout=5.0)
    stalled = handler.is_alive()
    b.close()
    assert not stalled, "one silent client blocks the accept loop for everyone"


def test_handle_hands_the_worker_a_blocking_socket(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    seen = {}

    def _fork():
        seen["timeout"] = a.gettimeout()
        return 4242

    monkeypatch.setattr(server_mod.os, "fork", _fork)
    write_frame(b, {"op": "capture-2", "argv": ["echo"]})
    d._handle(a)
    assert seen["timeout"] is None
    b.close()


def test_handle_answers_a_ping_without_forking(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(server_mod.os, "fork", lambda: pytest.fail("a ping must not fork"))
    d = _daemon(tmp_path, max_concurrency=0)  # busy or not, it answers
    a, b = socket.socketpair()
    write_frame(b, {"op": "ping"})
    d._handle(a)
    assert read_frame(b) == {"event": "pong"}
    b.close()


def test_handle_refuses_the_request_of_an_older_client(tmp_path, monkeypatch):
    """It would not say which signals it ignores, and would not wait for `ready`."""
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(server_mod.os, "fork", lambda: pytest.fail("must not fork"))
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    write_frame(b, {"op": "capture", "argv": ["echo"]})
    d._handle(a)
    assert read_frame(b) == {"event": "error", "reason": "bad-op"}
    b.close()


def test_handle_forks_when_the_daemon_has_no_stdout(tmp_path, monkeypatch):
    """Python has no `sys.stdout` for a process started with descriptor 1 closed."""
    monkeypatch.setattr(server_mod, "peer_uid_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(server_mod.os, "fork", lambda: 4242)
    monkeypatch.setattr(server_mod.sys, "stdout", None)
    d = _daemon(tmp_path)
    a, b = socket.socketpair()
    write_frame(b, {"op": "capture-2", "argv": ["echo"]})
    d._handle(a)
    assert 4242 in d._active
    b.close()
