"""Redact the files of a capture that was killed before finalize (``nova doctor --recover``).

``nova capture`` appends raw records and redacts them when the run ends. A run killed before
that leaves them raw, in a capsule directory only its owner can enter (``capture/capsule.py``).
This module redacts such a capsule with the same scanner finalize uses.

What it promises, each pinned by ``tests/capture/test_unfinished_capsule_recovery.py`` or
``test_recovery_under_hold.py``:

* **A live run is never touched.** Each capsule has a lock beside it (``_run_lock.py``); while
  anything still holds it, the capsule is skipped, and recovery holds it while it rewrites.
  Where the lock cannot prove the run is dead -- there is none (an older ``nova`` started it),
  the workload ran in a container, pod or batch job that cannot hold it, the run started on
  another host, or its workload's process group is still alive -- the capsule is skipped too,
  unless ``legacy=True`` is passed on purpose.
* **Every file is scanned**: the main pass, then the same residual pass finalize runs. As at
  finalize, a binary file that holds a secret is dropped, not rewritten.
* **No file is kept on the built-in rules alone where maskers apply.** Recovery runs no
  masker: where the run had maskers or ``--pii-subject`` (it left a ``.capture.masked``
  record beside the capsule), every file they read is withheld instead. A run that
  recorded that it had none is only redacted, wherever recovery is run from. A run that
  recorded neither is withheld where this project has maskers or a masking config that
  cannot be read.
* **A raw file is replaced only by a redacted one that is already on disk.** The scanner writes
  each file through ``replace_capsule_file``: a temporary file, ``fsync``, then an atomic
  rename. A failure at any step leaves the raw file as it was, and is reported.
* **The evidence is kept.** A killed capsule stays incomplete: it has no ``capsule.yaml``, which
  is written only after the main scan (so a capsule with one was already redacted).
  ``recovered.json`` beside its streams records that they were redacted, when, and why.
* **A legal hold or WORM lock keeps the capsule as it is** (status ``held``). Recovery replaces
  the raw streams, and may withhold whole files: that is what a hold forbids, and it cannot be
  undone. No note is added beside them either, because ``recovered.json`` says the files were
  redacted. Until the hold is released the files stay raw, in a directory only its owner can
  enter. The capture itself is not stopped by a hold when it redacts its own streams as it ends.
* **Each recovery is in the audit log**: one ``capsule.rewrite`` entry. When the log cannot take
  it, nothing is changed (``failed``); when it fails after the change, the entry is in the
  message (``unrecorded``).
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
from typing import TYPE_CHECKING, Any

from novafabric._capsule_incomplete import (
    RECOVERED_IDENTITY_KEY,
    RECOVERED_NAME,
    holds_unredacted_streams,
    incomplete_capsule_kind,
    unfinished_call,
)
from novafabric._safe_path import (
    UnsafePathSegmentError,
    atomic_write_bytes,
    require_path_segment,
)
from novafabric.capture import _run_lock
from novafabric.capture.secrets import SecretScannerV0, recompute_chain_hash

if TYPE_CHECKING:
    from novafabric.retention.holds import HoldLocations
    from novafabric.server.capsule_delete import DeleteBlockedError

REASON = "killed before finalize; streams redacted at recovery"
FAILED_REASON = "finalize failed; streams redacted when it did"
#: The same two, where maskers apply and the files were withheld.
MASKED_REASON = "killed before finalize; files withheld at recovery (maskers configured)"
MASKED_FAILED_REASON = "finalize failed; files withheld when it did (maskers configured)"
_WITHHELD_WHY = "capture did not finish with maskers configured"
_RUN_HAD_MASKERS = "maskers are configured and are not run here"
_UNKNOWN_RUN = (
    "the run left no record of its maskers and this directory's masking config applies"
)
PROOF_NAME = "redaction-proof.json"

#: What the command is called in messages.
RECOVER_COMMAND = "nova doctor --recover"


@dataclass(frozen=True)
class Outcome:
    """What happened to one capsule."""

    run_id: str
    #: ``recovered`` | ``running`` | ``no-lock`` | ``detached`` | ``already`` | ``finished``
    #: | ``unfinished`` | ``failed`` | ``held`` (a legal hold or WORM lock) | ``unrecorded``
    #: (redacted, and the audit log did not take the entry, which is in ``detail``)
    status: str
    detail: str = ""
    #: The files were replaced because maskers apply (also on ``failed``).
    withheld: bool = False
    #: Files that could be neither replaced nor removed, so they are as they were.
    kept: tuple[str, ...] = ()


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


def unreadable_capsules(store: Path) -> list[str]:
    """Names of the directories in *store* that cannot be looked into.

    :func:`recover_capsules` skips them, and an unreadable store has no capsule at all
    to it, so a caller that reports "nothing to recover" asks here first. Raises
    ``OSError`` when *store* itself cannot be listed.
    """
    return [
        entry.name
        for entry in sorted(store.iterdir())
        if not entry.name.startswith(".")
        and not entry.is_symlink()
        and entry.is_dir()
        and not os.access(entry, os.R_OK | os.X_OK)
    ]


def recover_capsules(
    store: Path, *, legacy: bool = False, only: str | None = None
) -> list[Outcome]:
    """Recover every killed capsule in *store* that is safe to; one :class:`Outcome` each."""
    from novafabric._paths import default_capsule_dir  # noqa: PLC0415
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415 - read here only

    outcomes: list[Outcome] = []
    locations = HoldLocations(default_capsule_dir(), store)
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
            # Scanned, finished or empty: nothing to redact. A run that died before it wrote
            # a record, or could write none (a full store), is named all the same, when its
            # lock says which call it was.
            if lock is not None and _died_empty(store, run_id, lock):
                outcomes.append(Outcome(
                    run_id, "unfinished",
                    "it stopped, or its store was full, before it recorded anything; "
                    "nothing to redact",
                ))
            continue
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
        try:
            outcome = _recover_one(store, run_id, capsule, lock is not None, locations)
        except Exception as exc:  # noqa: BLE001 - the capsules after it still hold raw files
            outcome = Outcome(run_id, "failed", f"{type(exc).__name__}: {exc}")
        outcomes.append(outcome)
    return outcomes


def _died_empty(store: Path, run_id: str, lock: Path) -> bool:
    return (
        incomplete_capsule_kind(store / run_id) == "no-manifest"
        and _run_lock.identity_of(store, run_id) is not None
        and not _run_lock.is_held(lock)
        and not _run_lock.is_detached(lock)
        and not _run_lock.group_alive(lock)
    )


def _recover_one(
    store: Path, run_id: str, capsule: Path, had_lock: bool, locations: HoldLocations
) -> Outcome:
    fd = _run_lock.take(store, run_id)
    if fd is None and _run_lock.supported():
        return Outcome(
            run_id, "failed",
            "could not lock it: another process holds it, or the store is not writable",
        )
    try:
        outcome = _nothing_to_redact(run_id, capsule) or _held(run_id, capsule, locations)
        if outcome is None:
            outcome = _redact_recorded(run_id, capsule, _masked(store, run_id), locations)
    except BaseException:
        _let_go(store, run_id, fd, keep=had_lock)
        raise
    # Not recovered: the lock is left as it was found (a "no lock" capsule stays one), and so
    # is the record that the run had maskers.
    raw = outcome.status in ("failed", "held")
    _let_go(store, run_id, fd, keep=had_lock and raw)
    if not raw:
        _run_lock.unmark_masked(store, run_id)
    return outcome


def _nothing_to_redact(run_id: str, capsule: Path) -> Outcome | None:
    """Asked again under the lock: another recovery, or the run itself, may have got there first."""
    if (capsule / RECOVERED_NAME).exists():
        return Outcome(run_id, "already")
    if not holds_unredacted_streams(capsule):
        return Outcome(run_id, "finished", "the run finished; nothing was changed")
    return None


def _held(run_id: str, capsule: Path, locations: HoldLocations) -> Outcome | None:
    """The ``held`` outcome when a legal hold or WORM lock covers *capsule*, or may do so."""
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        check_rewritable,
    )

    try:
        check_rewritable(capsule, locations=locations, unfinished=True)
    except DeleteBlockedError as exc:
        return _held_outcome(run_id, exc)
    return None


def _held_outcome(run_id: str, exc: DeleteBlockedError) -> Outcome:
    from novafabric.retention.binding_holds import BINDING_HOLD_PREFIX  # noqa: PLC0415

    how = ""
    ids = exc.details.get("hold_ids")
    if isinstance(ids, list) and ids and str(ids[0]).startswith(BINDING_HOLD_PREFIX):
        how = (
            " A killed capture has no manifest to match, so every retention binding "
            "with legal_hold covers it. To recover it: stop deletes and retention runs, "
            "set `enabled: false` on every such binding, run this again, then set them back."
        )
    return Outcome(run_id, "held", f"{exc} The raw files were kept.{how}")


class _NotRedactedError(Exception):
    """Ends the recorded block of a redaction that failed, so its entry says so."""


def _redact_recorded(
    run_id: str, capsule: Path, masked_why: str | None, locations: HoldLocations
) -> Outcome:
    """Redact *capsule* and leave one ``capsule.rewrite`` audit entry for it."""
    from novafabric.audit._rewrite import (  # noqa: PLC0415 - nova capture never needs it
        RewriteNotRecordableError,
        RewriteUnrecordedError,
        recorded_rewrite,
    )
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        rewrite_guard,
    )

    outcome: Outcome | None = None
    try:
        with (
            recorded_rewrite(
                capsule, command="nova doctor --recover", actor="cli-user"
            ) as details,
            # A hold may have been placed since the check above: it is read again,
            # and none is placed until the last write.
            rewrite_guard(capsule, locations=locations, unfinished=True),
        ):
            outcome = _redact_capsule(
                run_id,
                capsule,
                masked=masked_why is not None,
                masked_why=masked_why or _RUN_HAD_MASKERS,
            )
            details["files_withheld"] = outcome.withheld
            if outcome.status == "failed":
                raise _NotRedactedError
    except _NotRedactedError:
        pass
    except DeleteBlockedError as exc:
        return _held_outcome(run_id, exc)
    except RewriteNotRecordableError as exc:
        return Outcome(run_id, "failed", str(exc))
    except RewriteUnrecordedError as exc:
        if outcome is None or outcome.status == "failed":
            detail = outcome.detail if outcome else ""
            return Outcome(run_id, "failed", f"{detail}; {exc}", bool(outcome and outcome.withheld))
        return Outcome(run_id, "unrecorded", str(exc), outcome.withheld)
    assert outcome is not None  # every other way out of the block raised
    return outcome


def _let_go(store: Path, run_id: str, fd: int | None, *, keep: bool) -> None:
    if not keep:
        _run_lock.release(store, run_id, fd)
    elif fd is not None:
        os.close(fd)


def redact_after_failed_finalise(
    run_id: str, capsule: Path, *, masked: bool = False
) -> Outcome:
    """For the capture itself, which still holds the run's lock: redact before it exits."""
    outcome = _redact_capsule(run_id, capsule, failed=True, masked=masked)
    if outcome.status != "failed":
        _run_lock.unmark_masked(capsule.parent, run_id)
    return outcome


def _masked(store: Path, run_id: str) -> str | None:
    """Why maskers apply to a run, or ``None``: it had them, or nobody can tell.

    This project's config speaks only for a run with no record of its own: it may be
    another project's, and withholding cannot be undone.
    """
    from novafabric.masking._project import project_maskers_configured  # noqa: PLC0415

    if _run_lock.is_masked(store, run_id):
        return _RUN_HAD_MASKERS
    if _run_lock.had_no_maskers(store, run_id) or not project_maskers_configured():
        return None
    return _UNKNOWN_RUN


def _redact_capsule(
    run_id: str, capsule: Path, *, failed: bool = False, masked: bool = False,
    masked_why: str = _RUN_HAD_MASKERS,
) -> Outcome:
    nothing = _nothing_to_redact(run_id, capsule)
    if nothing is not None:
        return nothing
    withheld: list[dict[str, Any]] = []
    try:
        if masked:
            # Maskers are not run here, and the built-in rules alone would keep what
            # only they catch. Withheld first, so no later failure leaves it behind.
            from novafabric.masking._pipeline import withhold_streams  # noqa: PLC0415

            withheld = withhold_streams(capsule, why=_WITHHELD_WHY)
        scanner = SecretScannerV0(capsule, run_id)
        proof = scanner.scan_and_redact()
        if masked:
            proof["masker_findings"] = []
            proof["masker_errors"] = withheld
            proof = recompute_chain_hash(proof)
        from novafabric.capture.finalize import settle_masked_media  # noqa: PLC0415

        proof = settle_masked_media(capsule, scanner, proof)
        proof = scanner.residual_scan(proof)
        atomic_write_bytes(
            capsule / PROOF_NAME,
            (json.dumps(proof, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8"),
        )
        # The scanner's own fsync-before-rename covers each file; this covers the notes.
        note = {
            "reason": (MASKED_FAILED_REASON if failed else MASKED_REASON) if masked
            else (FAILED_REASON if failed else REASON),
            "run_id": run_id,
            "recovered_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "findings": proof.get("findings_count", {}).get("total", 0),
            "sealed": False,
        }
        call = unfinished_call(capsule)
        if call is not None:  # the lock that says so is removed after this
            note[RECOVERED_IDENTITY_KEY] = call
        atomic_write_bytes(
            capsule / RECOVERED_NAME,
            (json.dumps(note, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        _fsync_dir(capsule)
    except Exception as exc:  # noqa: BLE001 -- any failure keeps the raw files and is reported
        from novafabric.masking._pipeline import UnmaskedFileError  # noqa: PLC0415

        replaced, kept = bool(withheld), tuple[str, ...]()
        if isinstance(exc, UnmaskedFileError):  # raised after the others were withheld
            replaced, kept = bool(exc.done), tuple(exc.refs)
        return Outcome(run_id, "failed", f"{type(exc).__name__}: {exc}", replaced, kept)
    detail = f"{note['findings']} finding(s) redacted"
    if masked:
        detail = f"{len(withheld)} file(s) withheld ({masked_why}); {detail}"
    return Outcome(run_id, "recovered", detail, bool(withheld))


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
    action = "redact them"
    if any(_masked(store, run_id) for run_id in waiting):
        action += "; where maskers apply, it withholds the files instead"
    return (
        f"a previous capture was killed before it finished and its streams are not redacted yet "
        f"({shown}); run `{RECOVER_COMMAND}` to {action}. Nothing was changed."
    )
