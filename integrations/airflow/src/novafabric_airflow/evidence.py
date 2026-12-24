"""Capture and check one task attempt through the ``nova`` command line.

No Airflow import and no NovaFabric import.

Capture is fail-open: without ``nova`` or a usable capsule root the command
still runs, uncaptured. The check is fail-closed: only ``VALID`` is a pass.
The task identity in a reference is what the scheduler reported; nothing signs it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

CAPTURED = "CAPTURED"
UNAVAILABLE = "UNAVAILABLE"
MISSING = "MISSING"
MISMATCH = "MISMATCH"
INVALID = "INVALID"
VALID = "VALID"

_CHECK_TIMEOUT_S = 120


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
    """The command's own exit code, and the evidence state."""

    exit_code: int
    evidence: str
    capsule_dir: str | None
    detail: str

    def reference(self, attempt: Attempt) -> dict[str, object]:
        """Small enough for XCom: identity, locator, statuses. No capsule content."""
        return {**asdict(attempt), **asdict(self)}


def _run_quiet(argv: list[str]) -> int:
    # Output is discarded so nothing the workload prints reaches the task log.
    # A captured run keeps a redacted copy in the capsule.
    return subprocess.run(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False,
    ).returncode


def _uncaptured(command: list[str], reason: str) -> Outcome:
    log.warning("capture unavailable, running uncaptured: %s", reason)
    return Outcome(_run_quiet(command), UNAVAILABLE, None, reason)


def capture(
    command: list[str],
    capsule_root: str,
    attempt: Attempt,
    *,
    nova: str | None = None,
) -> Outcome:
    """Run *command* (argv, never a shell string) once, under ``nova capture``.

    *capsule_root* must already exist: creating it could silently put evidence on
    a disk that disappears with the worker. Each call gets a new directory, so a
    retry never overwrites an earlier capsule.
    """
    if not command:
        raise ValueError("command must not be empty")
    executable = shutil.which(nova or "nova")
    if executable is None:
        return _uncaptured(command, "the nova command was not found")
    if not capsule_root or not Path(capsule_root).is_dir():
        return _uncaptured(command, "the capsule root is not a directory")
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
    reference: Mapping[str, object] | None,
    capsule_root: str,
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    nova: str | None = None,
    require_seal: bool = False,
    ca_bundle: str | None = None,
) -> str:
    """State of the capsule a capture task referred to.

    ``MISMATCH`` means the reference belongs to another DAG run, task or map
    index. ``INVALID`` also covers a capsule directory other than one made for
    the referenced attempt under *capsule_root*. ``VALID`` means ``nova validate`` accepted the
    structure; it is not a tamper check. With *require_seal*, ``nova verify`` must pass too; without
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
    capsule_dir = reference.get("capsule_dir")
    if not isinstance(capsule_dir, str) or not capsule_dir:
        return MISSING
    if not capsule_root:
        return UNAVAILABLE
    path = Path(capsule_dir).resolve()
    # capture() writes <root>/<attempt>/<unique>/<capsule>. Holding the locator
    # to that layout stops a reference from borrowing another run's capsule.
    try_number = reference.get("try_number")
    if not isinstance(try_number, int):
        return INVALID
    attempt = Attempt(dag_id, dag_run_id, task_id, map_index, try_number)
    own = Path(capsule_root).resolve() / attempt.directory_name()
    if path.parent.parent != own:
        return INVALID
    if not path.is_dir():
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
