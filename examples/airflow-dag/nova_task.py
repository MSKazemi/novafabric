"""Run a task's command under ``nova capture`` and check the capsule afterwards.

No Airflow import and no NovaFabric import: it drives the installed ``nova``
command line, so the DAG's environment and NovaFabric's can be separate.

Two rules:

* Capture is fail-open. If ``nova`` or the capsule directory is not there, the
  command still runs, uncaptured, and the result says ``UNAVAILABLE``.
* The check is fail-closed, and only where you put it: anything but ``VALID``
  is for the caller to refuse.

The task identity used here is what the scheduler reported. Nothing signs it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

CAPTURED = "CAPTURED"
UNAVAILABLE = "UNAVAILABLE"
MISSING = "MISSING"
INVALID = "INVALID"
VALID = "VALID"

_CHECK_TIMEOUT_S = 120
#: `nova capture` gives the agent 10 s to stop, then writes the capsule.
_STOP_GRACE_S = 45


@dataclass(frozen=True)
class Attempt:
    """One task attempt, as the scheduler describes it."""

    dag_id: str
    dag_run_id: str
    task_id: str
    map_index: int
    try_number: int

    def directory_name(self) -> str:
        """A fixed-length path component. No scheduler string reaches the path."""
        encoded = json.dumps(asdict(self), sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:32]


@dataclass(frozen=True)
class Outcome:
    """What happened: the command's own exit code, and the evidence state."""

    exit_code: int
    evidence: str
    capsule_dir: str | None
    detail: str

    def reference(self, attempt: Attempt) -> dict[str, object]:
        """Small enough for XCom: try number, locator, statuses. No capsule content.

        The checking task knows the rest of the identity itself, but not the try.
        """
        return {"try_number": attempt.try_number, **asdict(self)}


def find_nova(nova: str | None = None) -> str | None:
    return shutil.which(nova or os.environ.get("NOVA_DEMO_NOVA") or "nova")


def _run_quiet(argv: list[str]) -> int:
    # Output is discarded so nothing the workload prints reaches the task log.
    # A captured run keeps a redacted copy in the capsule.
    process = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        return process.wait()
    except BaseException:
        # Airflow's execution timeout raises here. SIGTERM, not SIGKILL: `nova capture`
        # then stops the agent and still writes the capsule.
        process.terminate()
        try:
            process.wait(timeout=_STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            process.kill()
        raise


def _uncaptured(command: list[str], reason: str) -> Outcome:
    print(f"nova-airflow-demo: capture unavailable: {reason}", file=sys.stderr)
    return Outcome(_run_quiet(command), UNAVAILABLE, None, reason)


def capture(
    command: list[str],
    capsule_root: str | os.PathLike[str] | None,
    attempt: Attempt,
    *,
    nova: str | None = None,
) -> Outcome:
    """Run *command* (an argv list, never a shell string) under ``nova capture``.

    *capsule_root* must already exist: creating it here could silently put the
    evidence on a disk that disappears with the worker. Every call gets a new
    directory, so a retry or a cleared task never overwrites an earlier capsule.
    The command runs exactly once.
    """
    if not command:
        raise ValueError("command must not be empty")
    executable = find_nova(nova)
    if executable is None:
        return _uncaptured(command, "the nova command was not found")
    # Even looking at the root can raise (no permission, a stale mount).
    try:
        if not capsule_root or not Path(capsule_root).is_dir():
            problem = "the capsule root is unset or not a directory"
        else:
            out = Path(capsule_root).resolve() / attempt.directory_name() / uuid.uuid4().hex
            out.mkdir(parents=True)
            problem = ""
    except OSError as exc:
        problem = f"cannot create the capsule directory: {exc.strerror}"
    if problem:  # outside the try: an error of the command itself must not run it again
        return _uncaptured(command, problem)

    try:
        exit_code = _run_quiet([executable, "capture", "--output-dir", str(out), "--", *command])
    except OSError as exc:
        # Only starting nova raises this, so neither it nor the command has run.
        return _uncaptured(command, f"the nova command cannot be started: {exc.strerror}")
    try:
        capsules = [d for d in out.iterdir() if (d / "capsule.yaml").is_file()]
    except OSError as exc:
        # The command has run: raising here would fail it, and a retry would run it again.
        reason = f"cannot read the capsule directory: {exc.strerror}"
        print(f"nova-airflow-demo: capture evidence not collected: {reason}", file=sys.stderr)
        return Outcome(exit_code, UNAVAILABLE, None, reason)
    if len(capsules) != 1:
        return Outcome(exit_code, UNAVAILABLE, None, "nova capture wrote no capsule")
    return Outcome(exit_code, CAPTURED, str(capsules[0]), "")


def check(
    reference: object,
    capsule_root: str | os.PathLike[str] | None,
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    nova: str | None = None,
    require_seal: bool = False,
    ca_bundle: str | None = None,
) -> str:
    """Return ``VALID``, ``INVALID``, ``MISSING`` or ``UNAVAILABLE``.

    *reference* is what :meth:`Outcome.reference` returned; the other arguments name
    the capture task it must come from. ``INVALID`` also covers a capsule directory
    that was not made for the referenced try of that task.

    ``VALID`` means ``nova validate`` accepted the capsule's structure; it is not
    a tamper check. With *require_seal*, ``nova verify`` must pass too; without
    *ca_bundle* that accepts any signer, including a self-made key. An empty
    *ca_bundle* is ``UNAVAILABLE``: a lost setting, not a request for any signer.
    """
    if not isinstance(reference, Mapping):
        return MISSING
    capsule_dir = reference.get("capsule_dir")
    if not isinstance(capsule_dir, str) or not capsule_dir:
        return MISSING
    if not capsule_root or ca_bundle == "":
        return UNAVAILABLE
    try_number = reference.get("try_number")
    if not isinstance(try_number, int):
        return INVALID
    # capture() writes <root>/<attempt>/<unique>/<capsule>. Building <attempt> again
    # from the checking task's own values keeps a reference from borrowing the capsule
    # of another run, task or try. It also keeps it inside the root.
    attempt = Attempt(dag_id, dag_run_id, task_id, map_index, try_number)
    own = Path(capsule_root).resolve() / attempt.directory_name()
    try:
        path = Path(capsule_dir).resolve()
    except (OSError, ValueError, RuntimeError):
        return INVALID  # a NUL, or a loop of links: no path that capture() returns
    if path.parent.parent != own:
        return INVALID
    if not path.is_dir():
        return MISSING
    executable = find_nova(nova)
    if executable is None:
        return UNAVAILABLE
    commands = [[executable, "validate", str(path)]]
    if require_seal:
        anchor = ["--ca-bundle", ca_bundle] if ca_bundle else []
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


def agent_python(nova: str | None = None) -> str:
    """The interpreter for the workload: NovaFabric's own when it is separate.

    Capture hooks are loaded in the workload process, so it should run where
    NovaFabric is installed.
    """
    configured = os.environ.get("NOVA_DEMO_PYTHON")
    if configured:
        return configured
    executable = find_nova(nova)
    if executable is not None:
        sibling = Path(executable).with_name("python")
        if sibling.is_file():
            return str(sibling)
    return sys.executable
