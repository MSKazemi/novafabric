import os
import socket
import stat

import pytest

from novafabric.daemon.server import CaptureDaemon, peer_uid_ok


def test_peer_uid_ok_accepts_same_uid():
    a, b = socket.socketpair()
    assert peer_uid_ok(a, allowed_uid=os.getuid()) is True
    a.close()
    b.close()


def test_peer_uid_ok_rejects_other_uid():
    a, b = socket.socketpair()
    assert peer_uid_ok(a, allowed_uid=os.getuid() + 12345) is False
    a.close()
    b.close()


def test_daemon_binds_socket_with_0600(tmp_path):
    sock_path = tmp_path / "run" / "capture.sock"
    d = CaptureDaemon(socket_path=sock_path, max_concurrency=4)
    d.bind()
    try:
        assert sock_path.exists()
        assert (sock_path.parent.stat().st_mode & 0o777) == 0o700
        assert (sock_path.stat().st_mode & 0o777) == 0o600
    finally:
        d.close()
    assert not sock_path.exists()  # close() unlinks


def test_bind_replaces_stale_socket(tmp_path):
    sock_path = tmp_path / "run" / "capture.sock"
    sock_path.parent.mkdir(mode=0o700)
    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(sock_path))  # a previous daemon that did not clean up
    leftover.close()
    d = CaptureDaemon(socket_path=sock_path)
    d.bind()
    try:
        assert stat.S_ISSOCK(sock_path.lstat().st_mode)
        assert (sock_path.stat().st_mode & 0o777) == 0o600
    finally:
        d.close()


def _mode(path):
    return stat.S_IMODE(path.lstat().st_mode)


def test_bind_leaves_a_shared_directory_alone(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    d = CaptureDaemon(socket_path=shared / "capture.sock")
    with pytest.raises(Exception, match="group or others"):
        d.bind()
    assert _mode(shared) == 0o755
    assert not (shared / "capture.sock").exists()


def test_bind_refuses_a_symlinked_directory(tmp_path):
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    (tmp_path / "run").symlink_to(target)
    d = CaptureDaemon(socket_path=tmp_path / "run" / "capture.sock")
    with pytest.raises(Exception, match="not a real directory"):
        d.bind()
    assert list(target.iterdir()) == []


def test_bind_refuses_a_directory_of_another_user(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setattr(os, "geteuid", lambda: run.stat().st_uid + 1)
    d = CaptureDaemon(socket_path=run / "capture.sock")
    with pytest.raises(Exception, match="owned by uid"):
        d.bind()
    assert not (run / "capture.sock").exists()


def test_bind_keeps_a_file_that_is_not_a_socket(tmp_path):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    path = run / "capture.sock"
    path.write_text("not ours to delete")
    d = CaptureDaemon(socket_path=path)
    with pytest.raises(Exception, match="not a socket of yours"):
        d.bind()
    d.close()
    assert path.read_text() == "not ours to delete"


def test_close_keeps_the_socket_of_a_later_daemon(tmp_path):
    sock_path = tmp_path / "run" / "capture.sock"
    first = CaptureDaemon(socket_path=sock_path)
    first.bind()
    second = CaptureDaemon(socket_path=sock_path)
    second.bind()
    try:
        first.close()
        assert sock_path.exists()
    finally:
        second.close()
    assert not sock_path.exists()
