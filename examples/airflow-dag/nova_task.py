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

    def reference(self) -> dict[str, object]:
        """Small enough for XCom: a locator and statuses, never capsule content."""
        return asdict(self)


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
    if not capsule_root or not Path(capsule_root).is_dir():
        return _uncaptured(command, "the capsule root is unset or not a directory")
    out = Path(capsule_root).resolve() / attempt.directory_name() / uuid.uuid4().hex
    try:
        out.mkdir(parents=True)
    except OSError as exc:
        return _uncaptured(command, f"cannot create the capsule directory: {exc.strerror}")

    exit_code = _run_quiet([executable, "capture", "--output-dir", str(out), "--", *command])
    capsules = [d for d in out.iterdir() if (d / "capsule.yaml").is_file()]
    if len(capsules) != 1:
        return Outcome(exit_code, UNAVAILABLE, None, "nova capture wrote no capsule")
    return Outcome(exit_code, CAPTURED, str(capsules[0]), "")


def check(
    capsule_dir: str | None,
    capsule_root: str | os.PathLike[str] | None,
    *,
    nova: str | None = None,
    require_seal: bool = False,
    ca_bundle: str | None = None,
) -> str:
    """Return ``VALID``, ``INVALID``, ``MISSING`` or ``UNAVAILABLE``.

    ``VALID`` means ``nova validate`` accepted the capsule's structure; it is not
    a tamper check. With *require_seal*, ``nova verify`` must pass too; without
    *ca_bundle* that accepts any signer, including a self-made key.
    """
    if not capsule_dir:
        return MISSING
    if not capsule_root:
        return UNAVAILABLE
    path = Path(capsule_dir).resolve()
    if not path.is_relative_to(Path(capsule_root).resolve()):
        return INVALID  # the reference points outside the store this task trusts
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
