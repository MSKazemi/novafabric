"""Capture and check one task attempt through the ``nova`` command line.

No Airflow import and no NovaFabric import.

Capture is fail-open: without ``nova`` or a usable capsule root the command
still runs, uncaptured, and a capsule directory that cannot be read afterwards
leaves the command's exit status as it is, with no capsule claimed. The check is
fail-closed: only ``VALID`` is a pass.
The task identity in a reference is what the scheduler reported; nothing signs it.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

CAPTURED = "CAPTURED"
UNAVAILABLE = "UNAVAILABLE"
MISSING = "MISSING"
MISMATCH = "MISMATCH"
UNKNOWN = "UNKNOWN"
INVALID = "INVALID"
VALID = "VALID"

#: In place of a loop position: the task may be in a loop, but where cannot be read.
UNREADABLE = "unreadable"

_CHECK_TIMEOUT_S = 120
#: How long an interrupted command may take to end before SIGKILL. ``nova capture`` gives the
#: workload 10 s, then writes the capsule; Airflow gives a killed task 60 s by default.
_STOP_GRACE_S = 45.0
_KILL_WAIT_S = 5.0
_POLL_S = 0.05
#: A database integer. Airflow sets no limit on the iterations of a loop.
_MAX_LOOP_NUMBER = 2**31 - 1


@dataclass(frozen=True)
class Loop:
    """Where in an Airflow task loop an attempt ran, as Airflow's ``ti.loop`` says.

    Every iteration has the same task id and map index, and its tries count from 1.
    """

    region_id: str
    """The UUID of the loop execution (trajectory) that holds the iteration."""
    trajectory: int
    """1, and one more each time a rerun replaces later iterations."""
    iteration: int
    """``loop.index``: counts from 1."""

    def is_valid(self) -> bool:
        numbers = (self.trajectory, self.iteration)
        if not isinstance(self.region_id, str) or not all(
            type(n) is int and 1 <= n <= _MAX_LOOP_NUMBER for n in numbers
        ):
            return False
        try:
            return str(uuid.UUID(self.region_id)) == self.region_id
        except ValueError:
            return False


def loop_of(task_instance: object) -> Loop | str | None:
    """The loop position of an Airflow task instance, or None outside a loop.

    Never raises: a position that cannot be read is :data:`UNREADABLE`, with a warning.
    Airflow before 3.4 has no ``ti.loop``, which is None.
    """
    try:
        try:
            position = task_instance.loop  # type: ignore[attr-defined]
        except AttributeError:
            # The property itself can raise this too, and then there may be a loop.
            if inspect.getattr_static(task_instance, "loop", None) is None:
                return None
            raise
        if position is None:
            return None
        loop = Loop(str(position.region_id), position.trajectory, position.index)
        if loop.is_valid():
            return loop
        reason = "ValueError"
    except Exception as exc:  # noqa: BLE001 — evidence must not fail the task
        reason = type(exc).__name__
    log.warning("the loop position of this task cannot be read: %s", reason)
    return UNREADABLE


@dataclass(frozen=True)
class Attempt:
    """One task attempt, as the scheduler describes it."""

    dag_id: str
    dag_run_id: str
    task_id: str
    map_index: int
    try_number: int
    deployment: str | None = None
    """A name the DAG author gives this Airflow deployment; None means unknown."""
    loop: Loop | None = None
    """None means outside a loop, or that the position is not known."""

    def identity(self) -> dict[str, object]:
        """The fields. An unknown deployment or loop is left out, as before it existed."""
        return without_unknown(asdict(self))

    def directory_name(self) -> str:
        """A fixed-length path component. No scheduler string reaches the path."""
        encoded = json.dumps(self.identity(), sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:32]


def without_unknown(fields: dict[str, object]) -> dict[str, object]:
    """*fields* without the optional parts of an identity that are None."""
    return {
        k: v for k, v in fields.items() if k not in ("deployment", "loop") or v is not None
    }


@dataclass(frozen=True)
class Outcome:
    """The command's own exit code, and the evidence state."""

    exit_code: int
    evidence: str
    capsule_dir: str | None
    detail: str

    def reference(self, attempt: Attempt) -> dict[str, object]:
        """Small enough for XCom: identity, locator, statuses. No capsule content."""
        return {**attempt.identity(), **asdict(self)}


class Stopper:
    """Runs one command, and ends it when the task is killed or times out.

    ``nova capture`` gets a single SIGTERM: it passes it to the workload and still
    writes the capsule, while a second one would cut that short.
    """

    def __init__(self) -> None:
        self.interruption: BaseException | None = None
        """What interrupted the wait, for the caller to raise again."""
        self._process: subprocess.Popen[bytes] | None = None
        self._status: list[int] = []
        self._requested = False
        self._signalled = False

    def stop(self) -> None:
        """Ask the command to end. Does not wait: Airflow calls it in a signal handler."""
        self._requested = True
        process = self._process
        if process is None or self._signalled or self._status:
            return
        self._signalled = True
        _signal_group(process, signal.SIGTERM)

    def run(self, argv: list[str]) -> int:
        """The exit status. After an interruption the command has ended too."""
        if self._requested:
            return -signal.SIGTERM  # killed before anything started
        # Output is discarded so nothing the workload prints reaches the task log.
        # A captured run keeps a redacted copy in the capsule. A session of its own:
        # Airflow signals the task's process group, which would be a second SIGTERM.
        process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            self._process = process
            # A handler that raises inside Popen.wait can leave its lock held, and the
            # command could then never be waited for. So the main thread only sleeps.
            threading.Thread(
                target=lambda: self._status.append(process.wait()), daemon=True
            ).start()
            if self._requested:
                self.stop()  # it arrived while the command was starting
            self._wait(None)
            return self._status[0]
        except BaseException as exc:
            self.interruption = exc
            return self._end(process)
        finally:
            self._process = None

    def _wait(self, timeout: float | None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._status:
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(_POLL_S)
        return True

    def _end(self, process: subprocess.Popen[bytes]) -> int:
        try:
            self.stop()
            if self._wait(_STOP_GRACE_S):
                return self._status[0]
        except BaseException as exc:  # interrupted again: do not wait any longer
            self.interruption = exc
        _signal_group(process, signal.SIGKILL)
        # Bounded: a process stuck in a hung file system does not end on SIGKILL.
        return self._status[0] if self._wait(_KILL_WAIT_S) else -signal.SIGKILL


def _signal_group(process: subprocess.Popen[bytes], signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def _uncaptured(command: list[str], reason: str, stopper: Stopper) -> Outcome:
    log.warning("capture unavailable, running uncaptured: %s", reason)
    return Outcome(stopper.run(command), UNAVAILABLE, None, reason)


def capture(
    command: list[str],
    capsule_root: str,
    attempt: Attempt,
    *,
    nova: str | None = None,
    stopper: Stopper | None = None,
) -> Outcome:
    """Run *command* (argv, never a shell string) once, under ``nova capture``.

    *capsule_root* must already exist: creating it could silently put evidence on
    a disk that disappears with the worker. Each call gets a new directory, so a
    retry never overwrites an earlier capsule.

    An exception during the wait, such as Airflow's execution timeout, first ends
    the command and is then raised. With *stopper* it is kept in
    ``stopper.interruption`` instead, so the caller can record the capsule first.
    """
    if not command:
        raise ValueError("command must not be empty")
    if stopper is None:
        stopper = Stopper()
        outcome = capture(command, capsule_root, attempt, nova=nova, stopper=stopper)
        if stopper.interruption is not None:
            raise stopper.interruption
        return outcome
    executable = shutil.which(nova or "nova")
    if executable is None:
        return _uncaptured(command, "the nova command was not found", stopper)
    # Even looking at the root can raise (no permission, a stale mount).
    try:
        if not capsule_root or not Path(capsule_root).is_dir():
            problem = "the capsule root is not a directory"
        else:
            out = Path(capsule_root).resolve() / attempt.directory_name() / uuid.uuid4().hex
            out.mkdir(parents=True)
            problem = ""
    except OSError as exc:
        problem = f"cannot create the capsule directory: {exc.strerror}"
    if problem:  # outside the try: an error of the command itself must not run it again
        return _uncaptured(command, problem, stopper)

    try:
        exit_code = stopper.run(
            [executable, "capture", "--output-dir", str(out), "--", *command]
        )
    except OSError as exc:
        # Only starting nova raises this, so neither it nor the command has run.
        return _uncaptured(command, f"the nova command cannot be started: {exc.strerror}", stopper)
    try:
        capsules = [d for d in out.iterdir() if (d / "capsule.yaml").is_file()]
    except OSError as exc:
        # The command has run: raising here would fail it, and a retry would run it again.
        reason = f"cannot read the capsule directory: {exc.strerror}"
        log.warning("capture evidence not collected: %s", reason)
        return Outcome(exit_code, UNAVAILABLE, None, reason)
    if len(capsules) != 1:
        return Outcome(exit_code, UNAVAILABLE, None, "nova capture wrote no capsule")
    return Outcome(exit_code, CAPTURED, str(capsules[0]), "")


def check(
    reference: Mapping[str, object] | None,
    capsule_root: str,
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    deployment: str | None = None,
    loop: Loop | str | None = None,
    nova: str | None = None,
    require_seal: bool = False,
    ca_bundle: str | None = None,
) -> str:
    """State of the capsule a capture task referred to.

    ``MISMATCH`` means the reference belongs to another deployment, DAG run, task,
    map index or loop iteration. ``UNKNOWN`` means that only one of the reference and
    the caller names a deployment, or a *loop* position, or that one of them has a
    position that is :data:`UNREADABLE`, so it cannot be told whether they are the same.
    ``INVALID`` also covers a capsule directory other than one made for the referenced attempt under
    *capsule_root*. ``VALID`` means ``nova validate`` accepted the structure; it is not
    a tamper check. With *require_seal*, ``nova verify`` must pass too; without
    *ca_bundle* that accepts any signer, including a self-made key.
    """
    if not isinstance(reference, Mapping):
        return MISSING
    expected = {
        "dag_id": dag_id, "dag_run_id": dag_run_id,
        "task_id": task_id, "map_index": map_index,
    }
    if any(reference.get(key) != value for key, value in expected.items()):
        return MISMATCH
    named = reference.get("deployment")
    if named != deployment:
        return UNKNOWN if named is None or deployment is None else MISMATCH
    if deployment == "":
        return UNKNOWN  # a lost setting, not a name
    position = reference.get("loop")
    if position == UNREADABLE or isinstance(loop, str):
        return UNKNOWN
    if position != (None if loop is None else asdict(loop)):
        return UNKNOWN if position is None or loop is None else MISMATCH
    capsule_dir = reference.get("capsule_dir")
    if not isinstance(capsule_dir, str) or not capsule_dir:
        return MISSING
    if not capsule_root:
        return UNAVAILABLE
    # capture() writes <root>/<attempt>/<unique>/<capsule>. Holding the locator
    # to that layout stops a reference from borrowing another run's capsule.
    try_number = reference.get("try_number")
    if not isinstance(try_number, int):
        return INVALID
    attempt = Attempt(dag_id, dag_run_id, task_id, map_index, try_number, deployment, loop)
    own = Path(capsule_root).resolve() / attempt.directory_name()
    try:
        path = Path(capsule_dir).resolve()
    except (OSError, ValueError, RuntimeError):
        # No path that capture() returns: it holds a NUL, or is a loop of links, for
        # which Python 3.12 raises RuntimeError.
        return INVALID
    if path.parent.parent != own:
        return INVALID
    if not os.path.isdir(path):  # unlike Path.is_dir, never raises: a name can be too long
        return MISSING
    executable = shutil.which(nova or "nova")
    if executable is None:
        return UNAVAILABLE
    commands = [[executable, "validate", str(path)]]
    if require_seal:
        # An empty string is a lost setting, not a request to accept any signer.
        if ca_bundle == "":
            return UNAVAILABLE
        anchor = [] if ca_bundle is None else ["--ca-bundle", ca_bundle]
        commands.append([executable, "verify", *anchor, str(path)])
    try:
        for argv in commands:
            done = subprocess.run(
                argv, capture_output=True, check=False, timeout=_CHECK_TIMEOUT_S
            )
            if done.returncode != 0:
                return INVALID
    except (OSError, subprocess.TimeoutExpired):
        return UNAVAILABLE
    return VALID
