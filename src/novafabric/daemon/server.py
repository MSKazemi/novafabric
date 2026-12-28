"""Prefork AF_UNIX capture daemon.

The parent imports ``novafabric`` once (warm) and reads each request frame, then
``os.fork()``s one isolated worker per *capture* request. Bare connects (liveness
probes) and non-capture ops are answered without forking. Linux only (``os.fork``,
``SO_PEERCRED``).

The daemon holds a lock beside its socket for as long as it lives, so two daemons
never share a path.
"""

from __future__ import annotations

import errno
import os
import signal
import socket
import stat
import struct
import sys
from pathlib import Path
from types import FrameType

from novafabric.daemon import CAPTURE_OP
from novafabric.daemon.protocol import read_frame, write_frame
from novafabric.daemon.worker import run_worker

_SO_PEERCRED = getattr(socket, "SO_PEERCRED", 17)
_UCRED = struct.Struct("iII")  # pid, uid, gid

#: The accept loop reads each request itself, so a client that connects and sends
#: nothing would stall every other capture. A real client sends at once.
REQUEST_TIMEOUT_S = 10.0

#: Longest path of a unix socket on Linux: ``sun_path`` holds 108 bytes with the NUL.
_MAX_SOCKET_PATH_BYTES = 107

#: ``flock`` errors of a filesystem that has no locks (some network filesystems).
_NO_LOCKS = frozenset((errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOLCK, errno.EINVAL))


class DaemonSocketError(RuntimeError):
    """The daemon will not use this socket path; nothing there was changed."""


def _ensure_private_dir(path: Path) -> None:
    """Create *path* with mode 0700, or accept it if it is already private to us.

    An existing directory is never chmodded: with a socket path override it can
    be the home directory or a shared one.
    """
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        problem = "it is not a real directory"
    elif info.st_uid != os.geteuid():
        problem = f"it is owned by uid {info.st_uid}, not by you"
    elif info.st_mode & 0o077:
        problem = f"mode {stat.S_IMODE(info.st_mode):04o} gives group or others access"
    else:
        return
    raise DaemonSocketError(
        f"refusing to put the capture daemon socket in {path}: {problem}. If the "
        f"directory is only for the daemon, run `chmod 700 {path}`; otherwise point "
        "NOVAFABRIC_CAPTURE_SOCKET into a directory that is."
    )


def _remove_stale_socket(path: Path) -> None:
    """Unlink the socket a previous daemon of ours left at *path*, nothing else."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise DaemonSocketError(
            f"refusing to replace {path}: it is not a socket of yours. Remove it, or "
            "set NOVAFABRIC_CAPTURE_SOCKET to another path."
        )
    path.unlink()


def _check_socket_path_length(path: Path) -> None:
    size = len(os.fsencode(path))
    if size > _MAX_SOCKET_PATH_BYTES:
        raise DaemonSocketError(
            f"the socket path {path} is {size} bytes long and a unix socket path can be "
            f"{_MAX_SOCKET_PATH_BYTES} at most. Set NOVAFABRIC_CAPTURE_SOCKET to a shorter "
            "path in a directory of its own, or use a shorter NOVAFABRIC_HOME."
        )


def _take_lock(socket_path: Path) -> int | None:
    """Lock ``<socket>.lock`` for the life of the daemon, so two never share a socket.

    The check for a running daemon and the bind are a warm-up apart, so two starts at
    once both passed it and the second unlinked the first's socket. The kernel drops
    the lock with the process, so a killed daemon leaves nothing to clean up.

    Returns:
        The descriptor that holds the lock, or ``None`` on a filesystem without locks,
        where the daemon starts unguarded.
    """
    import fcntl  # noqa: PLC0415 - this module is imported where there is no fcntl

    path = socket_path.with_name(socket_path.name + ".lock")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise DaemonSocketError(f"cannot open the lock file {path}: {exc.strerror}") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise DaemonSocketError(
            f"another capture daemon is starting or running on {socket_path}"
        ) from None
    except OSError as exc:
        os.close(fd)
        if exc.errno not in _NO_LOCKS:
            raise DaemonSocketError(f"cannot lock {path}: {exc.strerror}") from None
        return None
    return fd


def peer_uid_ok(conn: socket.socket, allowed_uid: int) -> bool:
    raw = conn.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, _UCRED.size)
    _pid, uid, _gid = _UCRED.unpack(raw)
    return bool(uid == allowed_uid)


class CaptureDaemon:
    def __init__(
        self,
        socket_path: Path,
        max_concurrency: int = 64,
        allowed_uid: int | None = None,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.max_concurrency = max_concurrency
        self.allowed_uid = os.getuid() if allowed_uid is None else allowed_uid
        self._sock: socket.socket | None = None
        self._lock_fd: int | None = None
        self._bound: tuple[int, int] | None = None  # (st_dev, st_ino) we created
        self._active: set[int] = set()
        self._stop = False

    def bind(self) -> None:
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        _check_socket_path_length(self.socket_path)
        check_export_directory(self.socket_path.parent)
        _ensure_private_dir(self.socket_path.parent)
        self._lock_fd = _take_lock(self.socket_path)
        try:
            _remove_stale_socket(self.socket_path)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            sock.listen(128)
            self._sock = sock
            info = self.socket_path.lstat()
            self._bound = (info.st_dev, info.st_ino)
        except BaseException:
            self._unlock()
            raise

    def _unlock(self) -> None:
        fd, self._lock_fd = self._lock_fd, None
        if fd is not None:
            os.close(fd)

    def _reap(self, _signum: int, _frame: FrameType | None) -> None:
        while True:
            try:
                pid, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            self._active.discard(pid)

    def _on_term(self, _signum: int, _frame: FrameType | None) -> None:
        self._stop = True
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def serve_forever(self) -> None:  # pragma: no cover
        # Blocking accept loop; exercised end-to-end via a real daemon subprocess
        # in tests/daemon/test_fidelity_e2e.py (not coverage-instrumented).
        assert self._sock is not None
        signal.signal(signal.SIGCHLD, self._reap)
        signal.signal(signal.SIGTERM, self._on_term)
        try:
            while not self._stop:
                try:
                    conn, _ = self._sock.accept()
                except InterruptedError:
                    continue
                except OSError:
                    break
                self._handle(conn)
        finally:
            self.close()

    def _handle(self, conn: socket.socket) -> None:
        try:
            if not peer_uid_ok(conn, self.allowed_uid):
                write_frame(conn, {"event": "error", "reason": "uid-denied"})
                conn.close()
                return
            conn.settimeout(REQUEST_TIMEOUT_S)
            request = read_frame(conn)
            if request is None:  # bare probe / disconnect → no fork
                conn.close()
                return
            conn.settimeout(None)  # the worker reads the fds and signals
            if isinstance(request, dict) and request.get("op") == "ping":
                write_frame(conn, {"event": "pong"})
                conn.close()
                return
            if not isinstance(request, dict) or request.get("op") != CAPTURE_OP:
                write_frame(conn, {"event": "error", "reason": "bad-op"})
                conn.close()
                return
            if len(self._active) >= self.max_concurrency:
                write_frame(conn, {"event": "error", "reason": "busy"})
                conn.close()
                return
        except (OSError, ValueError, RecursionError):
            # Timed out, disconnected, or not a JSON frame: drop this client only.
            try:
                conn.close()
            except OSError:
                pass
            return

        for stream in (sys.stdout, sys.stderr):
            # Text still buffered here would be written again by the worker, to its caller.
            try:
                if stream is not None:  # the daemon was started with it closed
                    stream.flush()
            except (OSError, ValueError):
                pass
        pid = os.fork()
        if pid == 0:  # pragma: no cover  ---- worker child (separate process) ----
            code = 1
            try:
                if self._sock is not None:
                    self._sock.close()
                self._unlock()  # the daemon's lock, not to be held by a run or its workload
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                # Not the daemon's stop handler: a worker takes SIGTERM as a direct
                # ``nova capture`` does (deferred while its capsule is written).
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                code = run_worker(conn, request)
            except BaseException:
                code = 1
            os._exit(code)
        # ---- parent ----
        self._active.add(pid)
        conn.close()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        bound, self._bound = self._bound, None
        try:
            info = self.socket_path.lstat()
            if bound == (info.st_dev, info.st_ino):  # not a later daemon's socket
                self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._unlock()  # last: until here no other daemon may take the path
