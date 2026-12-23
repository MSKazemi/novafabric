"""Redact the files of a capture that was killed before finalize (``nova doctor --recover``).

``nova capture`` appends raw records and redacts them when the run ends. A run killed before
that leaves them raw, in a capsule directory only its owner can enter (``capture/capsule.py``).
This module redacts such a capsule with the same scanner finalize uses.

What it promises, each pinned by ``tests/capture/test_unfinished_capsule_recovery.py``:

* **A live run is never touched.** Each capsule has a lock beside it (``_run_lock.py``); while
  anything still holds it, the capsule is skipped, and recovery holds it while it rewrites.
  Where the lock cannot prove the run is dead -- there is none (an older ``nova`` started it),
  the workload ran in a container, pod or batch job that cannot hold it, the run started on
  another host, or its workload's process group is still alive -- the capsule is skipped too,
  unless ``legacy=True`` is passed on purpose.
* **Every file is scanned**: the main pass, then the same residual pass finalize runs. As at
  finalize, a binary file that holds a secret is dropped, not rewritten. Operator maskers
  (``--masker``) are not re-applied.
* **A raw file is replaced only by a redacted one that is already on disk.** The scanner writes
  each file through ``replace_capsule_file``: a temporary file, ``fsync``, then an atomic
  rename. A failure at any step leaves the raw file as it was, and is reported.
* **The evidence is kept.** A killed capsule stays incomplete: it has no ``capsule.yaml``, which
  is written only after the main scan (so a capsule with one was already redacted).
  ``recovered.json`` beside its streams records that they were redacted, when, and why.
* **Nothing is sealed or signed.** The evidence of a killed run is kept, not vouched for.

What it does not do: close the window before recovery. Until it runs, the raw secret is on
disk, owner-only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from novafabric._capsule_incomplete import RECOVERED_NAME, holds_unredacted_streams
from novafabric._safe_path import (
    UnsafePathSegmentError,
    atomic_write_bytes,
    require_path_segment,
)
from novafabric.capture import _run_lock
from novafabric.capture.secrets import SecretScannerV0

REASON = "killed before finalize; streams redacted at recovery"
FAILED_REASON = "finalize failed; streams redacted when it did"
PROOF_NAME = "redaction-proof.json"

#: What the command is called in messages.
RECOVER_COMMAND = "nova doctor --recover"


@dataclass(frozen=True)
class Outcome:
    """What happened to one capsule."""

    run_id: str
    #: ``recovered`` | ``running`` | ``no-lock`` | ``detached`` | ``already`` | ``finished``
    #: | ``failed``
    status: str
    detail: str = ""


def _store_candidates(store: Path) -> list[tuple[str, Path | None]]:
    """``(run_id, lock file or None)`` for each unfinished capsule directory in *store*."""
    found: dict[str, Path | None] = {}
    try:
        entries = sorted(store.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") and entry.name.endswith(_run_lock.LOCK_SUFFIX):
            # A file name is input: ``....capture.lock`` would name ``..``, outside the store.
            try:
                run_id = require_path_segment(_run_lock.run_id_of(entry), "run_id")
            except UnsafePathSegmentError:
                continue
            found.setdefault(run_id, entry)
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or entry.name.startswith("."):
            continue
        if not holds_unredacted_streams(entry):
            continue
        found.setdefault(entry.name, None)
    return [(run_id, lock) for run_id, lock in sorted(found.items())]


def unrecovered_capsules(store: Path) -> list[str]:
    """Run ids in *store* that a killed capture left unredacted. Reads nothing but names."""
    out: list[str] = []
    for run_id, lock in _store_candidates(store):
        capsule = store / run_id
        if not capsule.is_dir() or capsule.is_symlink():
            continue
        if not holds_unredacted_streams(capsule):
            continue
        if lock is not None and (_run_lock.is_held(lock) or _run_lock.group_alive(lock)):
            continue
        out.append(run_id)
    return out


def recover_capsules(
    store: Path, *, legacy: bool = False, only: str | None = None
) -> list[Outcome]:
    """Recover every killed capsule in *store* that is safe to; one :class:`Outcome` each."""
    outcomes: list[Outcome] = []
    for run_id, lock in _store_candidates(store):
        if only is not None and run_id != only:
            continue
        capsule = store / run_id
        if not capsule.is_dir() or capsule.is_symlink():
            continue  # a lock with no capsule: its run finished or was removed
        if (capsule / RECOVERED_NAME).exists():
            outcomes.append(Outcome(run_id, "already"))
            continue
        if not holds_unredacted_streams(capsule):
            continue  # scanned, finished or empty: not this command's case
        if lock is not None and _run_lock.is_held(lock):
            outcomes.append(Outcome(run_id, "running", "a live capture holds its lock"))
            continue
        if lock is None and not legacy:
            outcomes.append(
                Outcome(run_id, "no-lock", "no lock file: started by an older nova; use --legacy")
            )
            continue
        if lock is not None and not legacy and _run_lock.is_detached(lock):
            outcomes.append(Outcome(
                run_id, "detached",
                "its workload ran in a container, pod or batch job, or it started on another "
                "host, and may still be writing; once it has ended, use --legacy",
            ))
            continue
        if lock is not None and not legacy and _run_lock.group_alive(lock):
            outcomes.append(Outcome(
                run_id, "running",
                "its workload's process group is still alive; once it has ended, use --legacy",
            ))
            continue
        outcomes.append(_recover_one(store, run_id, capsule, lock is not None))
    return outcomes


def _recover_one(store: Path, run_id: str, capsule: Path, had_lock: bool) -> Outcome:
    fd = _run_lock.take(store, run_id)
    if fd is None and _run_lock.supported():
        return Outcome(
            run_id, "failed",
            "could not lock it: another process holds it, or the store is not writable",
        )
    try:
        outcome = _redact_capsule(run_id, capsule)
    except BaseException:
        _let_go(store, run_id, fd, keep=had_lock)
        raise
    # A failure leaves the lock as it was found: a "no lock" capsule stays one.
    _let_go(store, run_id, fd, keep=had_lock and outcome.status == "failed")
    return outcome


def _let_go(store: Path, run_id: str, fd: int | None, *, keep: bool) -> None:
    if not keep:
        _run_lock.release(store, run_id, fd)
    elif fd is not None:
        os.close(fd)


def redact_after_failed_finalise(run_id: str, capsule: Path) -> Outcome:
    """For the capture itself, which still holds the run's lock: redact before it exits."""
    return _redact_capsule(run_id, capsule, reason=FAILED_REASON)


def _redact_capsule(run_id: str, capsule: Path, *, reason: str = REASON) -> Outcome:
    # Asked again under the lock: another recovery, or the run itself, may have got there first.
    if (capsule / RECOVERED_NAME).exists():
        return Outcome(run_id, "already")
    if not holds_unredacted_streams(capsule):
        return Outcome(run_id, "finished", "the run finished; nothing was changed")
    try:
        scanner = SecretScannerV0(capsule, run_id)
        proof = scanner.residual_scan(scanner.scan_and_redact())
        atomic_write_bytes(
            capsule / PROOF_NAME,
            (json.dumps(proof, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8"),
        )
        # The scanner's own fsync-before-rename covers each file; this covers the notes.
        note = {
            "reason": reason,
            "run_id": run_id,
            "recovered_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "findings": proof.get("findings_count", {}).get("total", 0),
            "sealed": False,
        }
        atomic_write_bytes(
            capsule / RECOVERED_NAME,
            (json.dumps(note, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        _fsync_dir(capsule)
    except Exception as exc:  # noqa: BLE001 -- any failure keeps the raw files and is reported
        return Outcome(run_id, "failed", f"{type(exc).__name__}: {exc}")
    return Outcome(run_id, "recovered", f"{note['findings']} finding(s) redacted")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def warning_for(store: Path) -> str | None:
    """The one line ``nova capture`` prints when a killed run is waiting; ``None`` if none.

    Names the command and the runs; rewrites nothing.
    """
    waiting = unrecovered_capsules(store)
    if not waiting:
        return None
    shown = ", ".join(waiting[:3]) + (f" (+{len(waiting) - 3} more)" if len(waiting) > 3 else "")
    return (
        f"a previous capture was killed before it finished and its streams are not redacted yet "
        f"({shown}); run `{RECOVER_COMMAND}` to redact them. Nothing was changed."
    )
