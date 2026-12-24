"""The lock a live capture holds, so recovery can tell a killed run from a running one.

A capsule is raw until finalize redacts it. A run that was killed leaves it raw, and
``nova doctor --recover`` redacts it. Recovery must never touch a run that is still writing,
and a pid is not proof of that: ``nova capture`` can be killed while its workload goes on
appending, and a pid can be reused.

So each capsule has a lock file beside it, ``.<run_id>.capture.lock``, with an exclusive
``flock`` held on it. The lock belongs to the open file description, not to a process: the
local runner hands the descriptor to the workload (``pass_fds``), so the lock lasts until
the last holder, the orchestrator or any workload process, is gone, however each of them
ended. The kernel drops it on a kill, so a killed run is never left looking alive.

A child the workload starts with ``close_fds=True`` (the Python default) does not inherit
the descriptor, so the lock also records the workload's process group, and a run whose group
is still alive is not recovered. A child that leaves the group (``setsid``) is not seen.

On shared storage a ``flock`` may be local to a node, so the lock records the host of its
run, and a run of another host is treated like a detached one.

Limit: a runner that does not start the workload as a child of ``nova capture`` (a container,
a pod, a batch job) cannot pass the descriptor on. For those the lock covers
``nova capture`` itself; a workload that outlives it is not seen by this lock. Their lock
file says so, and recovery leaves such a capsule unless told ``--legacy``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no flock; a capsule there has no lock
    fcntl = None  # type: ignore[assignment]

_log = logging.getLogger(__name__)

#: A run's lock is ``<store>/.<run_id>.capture.lock``.
LOCK_SUFFIX = ".capture.lock"

#: ``<store>/.<run_id>.capture.masked``: the run was captured with maskers or
#: ``--pii-subject``. Its own file, so that it exists where there is no flock too.
MASKED_SUFFIX = ".capture.masked"

#: Written into the lock of a run whose workload is not a child that holds it.
_DETACHED = b"detached\n"

#: Written into the lock of a run whose maskers were resolved and are none.
_NO_MASKERS = "maskers none"

#: An :func:`is_held` probe holds a shared lock for an instant; retry past it.
_ATTEMPTS = 50
_RETRY_S = 0.01


def lock_path(store: Path, run_id: str) -> Path:
    """Where the lock of capsule *run_id* in *store* lives (beside it, never inside)."""
    return store / f".{run_id}{LOCK_SUFFIX}"


def _masked_path(store: Path, run_id: str) -> Path:
    return store / f".{run_id}{MASKED_SUFFIX}"


def mark_masked(store: Path, run_id: str) -> None:
    """Record, before the workload runs, that only the built-in rules are not enough."""
    with contextlib.suppress(FileExistsError):
        os.close(os.open(_masked_path(store, run_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def unmark_masked(store: Path, run_id: str) -> None:
    """The capsule is finished: forget the record. Never raises."""
    with contextlib.suppress(OSError):
        _masked_path(store, run_id).unlink()


def is_masked(store: Path, run_id: str) -> bool:
    """Whether :func:`mark_masked` was called for this unfinished run."""
    return os.path.lexists(_masked_path(store, run_id))


def record_no_maskers(fd: int) -> None:
    """Record, before the workload runs, that no masker applies to it. Never raises.

    Its absence means "not known", so a failed write only makes recovery cautious.
    """
    try:
        os.write(fd, f"{_NO_MASKERS}\n".encode())
    except OSError:
        _log.warning("capture: could not record in the run lock that no masker applies")


def had_no_maskers(store: Path, run_id: str) -> bool:
    """Whether :func:`record_no_maskers` was called for this unfinished run."""
    return _NO_MASKERS in _lines(lock_path(store, run_id))


def run_id_of(lock_file: Path) -> str:
    """The run id a lock file name carries."""
    return lock_file.name[1 : -len(LOCK_SUFFIX)]


def supported() -> bool:
    """Whether this platform can lock at all."""
    return fcntl is not None


def take(store: Path, run_id: str, *, detached: bool = False) -> int | None:
    """Create and lock the run's lock file; return the open descriptor.

    ``None`` when it could not be taken (a read-only store, a name already locked): the
    capture goes on without one, and recovery then treats the capsule as "no lock" and
    leaves it unless told ``--legacy``. A file this call created and could not lock is
    removed: an unlocked lock file reads as a dead run. *detached* records that the
    workload runs where it cannot hold this lock (a container, a pod, a batch job).
    Recovery takes the same lock while it rewrites a capsule.
    """
    if fcntl is None:
        return None
    path = lock_path(store, run_id)
    flags = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
    created = True
    try:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            created = False
            fd = os.open(path, flags)
    except OSError:
        return None
    try:
        _lock_exclusive(fd)
        if created:
            record = f"host {socket.gethostname()}\n".encode()
            os.write(fd, record + (_DETACHED if detached else b""))
    except OSError:
        if created:
            with contextlib.suppress(OSError):
                path.unlink()
        os.close(fd)
        return None
    return fd


def _lock_exclusive(fd: int) -> None:
    for _ in range(_ATTEMPTS - 1):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            time.sleep(_RETRY_S)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def release(store: Path, run_id: str, fd: int | None) -> None:
    """Remove the run's lock file while still holding it, then let go. Never raises."""
    with contextlib.suppress(OSError):
        lock_path(store, run_id).unlink()
    if fd is not None:
        with contextlib.suppress(OSError):
            os.close(fd)


def record_group(fd: int, pgid: int) -> None:
    """Add the workload's process group to the run's lock. Never raises."""
    try:
        os.write(fd, f"pgid {pgid}\n".encode())
    except OSError:
        _log.warning("capture: could not record the workload's process group in the run lock")


def group_alive(path: Path) -> bool:
    """Whether the process group recorded in *path* still has a process."""
    lines = _lines(path)
    if not hasattr(os, "killpg") or _other_host(lines):
        return False  # a group id means nothing on another host
    for line in lines:
        key, _, value = line.partition(" ")
        if key == "pgid" and value.isdigit() and int(value) > 1:
            try:
                os.killpg(int(value), 0)
            except (ProcessLookupError, OverflowError):
                return False
            except OSError:
                return True  # it exists and belongs to another user
            return True
    return False


def _lines(path: Path) -> list[str]:
    """The complete lines of a lock file; empty when it cannot be read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return []
    try:
        return os.read(fd, 4096).decode("utf-8", "replace").split("\n")[:-1]
    except OSError:
        return []
    finally:
        os.close(fd)


def is_detached(path: Path) -> bool:
    """Whether the lock at *path* cannot show that its run is dead.

    True when the workload could not hold it, or the run started on another host.
    """
    lines = _lines(path)
    return "detached" in lines or _other_host(lines)


def _other_host(lines: list[str]) -> bool:
    here = f"host {socket.gethostname()}"
    return any(line.startswith("host ") and line != here for line in lines)


def is_held(path: Path) -> bool:
    """Whether some process still holds *path* (a probe takes nothing and changes nothing)."""
    if fcntl is None:
        return True  # cannot tell: treat as alive, never rewrite
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return True  # cannot tell: treat as alive, never rewrite
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)
