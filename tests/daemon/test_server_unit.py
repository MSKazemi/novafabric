import errno
import fcntl
import os
import socket
import stat

import pytest

from novafabric.daemon.server import CaptureDaemon, DaemonSocketError, peer_uid_ok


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
    # Someone removed the lock file: only then can a later daemon take the path.
    sock_path.with_name("capture.sock.lock").unlink()
    second = CaptureDaemon(socket_path=sock_path)
    second.bind()
    try:
        first.close()
        assert sock_path.exists()
    finally:
        second.close()
    assert not sock_path.exists()


def test_a_second_daemon_cannot_take_the_socket_of_the_first(tmp_path):
    sock_path = tmp_path / "run" / "capture.sock"
    first = CaptureDaemon(socket_path=sock_path)
    first.bind()
    try:
        before = sock_path.lstat().st_ino
        second = CaptureDaemon(socket_path=sock_path)
        with pytest.raises(DaemonSocketError, match="starting or running"):
            second.bind()
        second.close()
        assert sock_path.lstat().st_ino == before
    finally:
        first.close()
    third = CaptureDaemon(socket_path=sock_path)
    third.bind()  # the lock went with the first daemon
    third.close()


def test_a_bind_that_fails_lets_go_of_the_lock(tmp_path):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    path = run / "capture.sock"
    path.write_text("not a socket")
    with pytest.raises(DaemonSocketError):
        CaptureDaemon(socket_path=path).bind()
    path.unlink()
    d = CaptureDaemon(socket_path=path)
    d.bind()
    d.close()


def test_a_socket_path_that_is_too_long_is_refused_before_anything_is_made(tmp_path):
    path = tmp_path / ("h" * 120) / "run" / "capture.sock"
    with pytest.raises(DaemonSocketError, match="NOVAFABRIC_CAPTURE_SOCKET"):
        CaptureDaemon(socket_path=path).bind()
    assert not (tmp_path / ("h" * 120)).exists()


@pytest.mark.parametrize("code", [errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOLCK])
def test_a_filesystem_without_locks_does_not_stop_the_daemon(tmp_path, monkeypatch, code):
    def unsupported(*_args):
        raise OSError(code, "no locks here")

    monkeypatch.setattr(fcntl, "flock", unsupported)
    d = CaptureDaemon(socket_path=tmp_path / "run" / "capture.sock")
    d.bind()
    d.close()
