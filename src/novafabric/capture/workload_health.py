"""Carry the workload process's capture-loss counts into ``capture-health.json`` (M14).

Under ``nova capture`` the capture hooks run in the *workload's* Python process,
installed at interpreter start by the runner's ``sitecustomize`` loader
(:mod:`novafabric.runners._sitecustomize`). A fail-open drop there -- a record a
hook could not build or write -- is counted on that process's own
:class:`~novafabric.capture.event_recorder.EventRecorder`, which nothing in the
orchestrator can see. The orchestrator writes ``capture-health.json`` from its
own recorder, so before this module the workload's losses vanished silently.

The hand-off is two halves, both fail-open (ADR-0021):

* **workload side** -- :func:`register_workload_flush` (called by the loader)
  registers an ``atexit`` handler; at interpreter exit :func:`flush_workload_drops`
  writes the process recorder's drop counts to
  ``<capsule>/.capture-health.workload.<pid>.json``, only when something was
  dropped from a capsule stream (a loss under any other name is left out, so it
  cannot get the whole file refused). One file per process, so a workload that starts more Python
  processes (each loads ``sitecustomize``) never has two writers on one file.
  The file is created ``O_CREAT | O_EXCL | O_NOFOLLOW``: a planted link or a
  stale file is never written through.
* **orchestrator side** -- :func:`merge_workload_drops` runs immediately before
  ``capture-health.json`` is written (and therefore before the residual pass and
  the evidence digests). It reads each hand-off file without following a link,
  bounded in count and size, validates it, adds the counts to the orchestrator's
  recorder under the ``workload`` source, and **removes** the file, so the
  hand-off is never left in the capsule as unexplained evidence. Past
  :data:`MAX_HANDOFF_FILES` a file is not read but counts as one lost model call: it
  exists only because something was lost.

The hand-off is written by the process being recorded, so it is untrusted: a
workload can write any hand-off file it likes. The orchestrator therefore
accepts only the capsule's own stream names
(:data:`~novafabric.capture.streams.CAPSULE_STREAMS`) and counts no larger than
:data:`MAX_COUNT` (a file that breaks either rule is ignored and logged), caps
each merged total at :data:`MAX_COUNT`, files the counts under the
``workload`` source -- labelled unverified in ``capture-health.json`` -- and
only ever *adds* them: a hand-off can never lower the orchestrator's own counts.

``nova api-proxy`` inside a capture uses the same files (:class:`ProxyAccounts`): it
writes a count of one *before* it forwards a call and removes it once the call is
recorded, so a call is missing from neither the stream nor the count, even when the
proxy is killed in between. With the answer goes a token that is good for that answer
only: a second, empty file named after it, which the hook that counted the request removes
to take its own count back (:func:`answered_by_own_proxy`). An answer that a gateway
kept and sends again therefore proves nothing, whether or not the proxy still runs.

Known limits: a process that ends with ``os._exit`` (or is killed) runs no
``atexit`` handler, so its drops are still lost; a process forked without
``exec`` inherits the parent's handler and counts, so the handler only writes
from the process that registered it (an inherited count is never written
twice).
"""

from __future__ import annotations

import atexit
import itertools
import json
import logging
import os
import sys
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ulid import ULID

from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_file_for_write,
    read_capsule_file,
)
from novafabric.capture._locks import CaptureBusy, CaptureLock
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import EventRecorder, get_process_recorder
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.capture.workload_hooks import report_active_hooks, update_report

__all__ = [
    "HeldCall",
    "WORKLOAD_HEALTH_PREFIX",
    "WORKLOAD_SOURCE",
    "ProxyAccounts",
    "answered_by_own_proxy",
    "flush_workload_drops",
    "merge_workload_drops",
    "register_workload_flush",
]

_log = logging.getLogger(__name__)

#: File-name prefix of a per-process hand-off file in the capsule root.
WORKLOAD_HEALTH_PREFIX: Final[str] = ".capture-health.workload."
_SUFFIX: Final[str] = ".json"
_MODEL_CALLS: Final[str] = "model-calls.jsonl"

#: The ``capture-health.json`` ``sources`` key the merged counts are filed under.
WORKLOAD_SOURCE: Final[str] = "workload"

#: Bounds on what the orchestrator will read: hand-off files per capsule, bytes
#: per file, streams per file, characters per stream name, and one count. A
#: count is a number of records one process failed to write; a billion is far
#: beyond any real run, and the merged total per stream is capped at it too.
MAX_HANDOFF_FILES: Final[int] = 1024
MAX_HANDOFF_BYTES: Final[int] = 64 * 1024
MAX_STREAMS: Final[int] = len(CAPSULE_STREAMS)
MAX_STREAM_NAME: Final[int] = 128
MAX_COUNT: Final[int] = 10**9


class InvalidWorkloadHealthError(ValueError):
    """A hand-off file is not a well-formed ``{"dropped_events": {stream: n}}``."""


def _handoff_name(pid: int) -> str:
    return f"{WORKLOAD_HEALTH_PREFIX}{pid}{_SUFFIX}"


def flush_workload_drops(capsule_dir: Path, recorder: EventRecorder | None) -> Path | None:
    """Write *recorder*'s drop counts to this process's hand-off file.

    Returns the file written, or ``None`` when there was nothing to write or the
    write failed. Never raises: it runs at interpreter exit in the user's
    workload.

    Only the capsule's own streams (:data:`CAPSULE_STREAMS`) are written, each
    count capped at :data:`MAX_COUNT` -- exactly what :func:`merge_workload_drops`
    accepts. The process recorder also counts losses that are not a capsule
    stream (an ``@agent`` or framework adapter run inside the captured workload
    notes ``capsule``, ``hooks`` or ``process-invocation`` on it); the
    orchestrator refuses a whole hand-off that names one, so writing them threw
    away the process's real stream drops too. Those other losses were already
    logged where they happened.
    """
    try:
        counts = recorder.drop_counts if recorder is not None else {}
        drops = {
            stream: min(n, MAX_COUNT)
            for stream, n in counts.items()
            if stream in CAPSULE_STREAMS and type(n) is int and n > 0
        }
        if not drops:
            return None
        name = _handoff_name(os.getpid())
        _write_handoff(capsule_dir, name, drops)
        return capsule_dir / name
    except Exception as exc:  # noqa: BLE001 -- fail-open at workload exit
        _log.warning(
            "capture_workload_health_not_written",
            extra={"capsule": str(capsule_dir), "error_type": type(exc).__name__},
        )
        return None


def _flush_at_exit(
    capsule_dir: Path, registered_pid: int, hooks_report: Path | None = None
) -> None:
    if os.getpid() != registered_pid:
        return  # a fork() child: its counts include the parent's; never double-count
    # Imported by the time a process that installed the hooks exits; if not, none wait.
    hooks = sys.modules.get("novafabric.capture.hooks")
    if hooks is not None:
        hooks.note_unpatched_sdks()
        if hooks_report is not None:  # with --fast-emit, hooks came with the imports
            update_report(hooks_report, hooks.active_hooks())
    flush_workload_drops(capsule_dir, get_process_recorder())


def register_workload_flush(capsule_dir: Path) -> None:
    """Flush this process's drop counts into *capsule_dir* at interpreter exit, and say
    now which hooks are active (:mod:`novafabric.capture.workload_hooks`).

    Both start here because the loader calls this one function: its text comes from the
    submitting host, and an older NovaFabric in a container image has no other to call.
    """
    report = None
    try:
        from novafabric.capture.hooks import active_hooks

        report = report_active_hooks(Path(capsule_dir), active_hooks())
    except Exception as exc:  # noqa: BLE001 -- the drop counts are still flushed
        _log.warning("capture_hooks_not_reported", extra={"error_type": type(exc).__name__})
    atexit.register(_flush_at_exit, Path(capsule_dir), os.getpid(), report)


def _write_handoff(capsule_dir: Path, name: str, drops: dict[str, int]) -> None:
    payload = json.dumps({"pid": os.getpid(), "dropped_events": drops}) + "\n"
    with open_capsule_file_for_write(
        capsule_dir, name, mode="x", operation="the capture-health hand-off"
    ) as handle:
        handle.write(payload.encode("utf-8"))


#: Names of the proxy's files. The next two count nothing; any other is a call it held.
_PROXY_FILE: Final[str] = f"{WORKLOAD_HEALTH_PREFIX}proxy-"
_PROXY_MARKER: Final[str] = f"{WORKLOAD_HEALTH_PREFIX}proxy-running-"
_ANSWER_MARKER: Final[str] = f"{WORKLOAD_HEALTH_PREFIX}proxy-answer-"
#: How long an answer's token is kept for a client that has not used it; one without hooks
#: never does. A client may read a long stream, or be busy, before it looks at the token.
_UNUSED_ANSWER_KEPT_S: Final[float] = 3600.0
#: The most unused tokens kept (one small file each). Dropping one earlier than its time
#: makes a missing call uncertain: :data:`_ANSWERS_FORGOTTEN`.
_MAX_UNUSED_ANSWERS: Final[int] = 10_000
#: Key in the proxy's own file: how many tokens it dropped over that limit.
_ANSWERS_FORGOTTEN: Final[str] = "answers_forgotten"


def _answer_marker(token: str) -> str:
    return f"{_ANSWER_MARKER}{token}{_SUFFIX}"


@dataclass(frozen=True)
class HeldCall:
    """One call the proxy forwards, counted as missing until :meth:`release`."""

    _accounts: ProxyAccounts
    _count: Path

    def vouch(self) -> str | None:
        """A token to send with the answer to this call (:func:`answered_by_own_proxy`),
        or ``None`` when the client's own count has to stand. Never raises."""
        return self._accounts._vouch()

    def release(self) -> None:
        """The record was written: forget the count. Never raises."""
        try:
            self._count.unlink(missing_ok=True)
        except OSError:
            _log.warning("capture_proxy_call_not_released")


class ProxyAccounts:
    """The calls ``nova api-proxy`` answers for, in the capsule of the capture it runs in.

    Every method is fail-open. When a file cannot be written, :meth:`hold` returns
    ``None`` and the proxy does not vouch for the call, so the client's hook counts it.
    """

    def __init__(self, capsule_dir: Path) -> None:
        self._capsule_dir = capsule_dir
        self._numbers = itertools.count(1)
        self._id = new_ulid()
        #: While this file exists the capture runs. Its finalisation removes it, and the
        #: capsule takes no more files after that.
        self._running = capsule_dir / f"{_PROXY_MARKER}{self._id}{_SUFFIX}"
        #: When each answer was vouched for, oldest first, and its file.
        self._answers: deque[tuple[float, Path]] = deque()
        self._answers_lock = CaptureLock()
        #: Look which answers are still unused when there are more than this.
        self._look_at = _MAX_UNUSED_ANSWERS
        self._forgotten = 0
        try:
            _write_handoff(capsule_dir, self._running.name, {})
        except Exception as exc:  # noqa: BLE001 -- hold() then finds no marker
            _log.warning(
                "capture_proxy_marker_not_written",
                extra={"capsule": str(capsule_dir), "error_type": type(exc).__name__},
            )

    def hold(self) -> HeldCall | None:
        """Count one model call as lost until its :meth:`HeldCall.release`."""
        if not os.path.isfile(self._running):
            return None
        name = f"{WORKLOAD_HEALTH_PREFIX}proxy-{self._id}-{next(self._numbers)}{_SUFFIX}"
        try:
            _write_handoff(self._capsule_dir, name, {_MODEL_CALLS: 1})
        except Exception as exc:  # noqa: BLE001 -- the call is forwarded either way
            _log.warning(
                "capture_proxy_call_not_held",
                extra={"capsule": str(self._capsule_dir), "error_type": type(exc).__name__},
            )
            return None
        return HeldCall(self, self._capsule_dir / name)

    def _vouch(self) -> str | None:
        if not os.path.isfile(self._running):
            return None
        token = new_ulid()
        proof = self._capsule_dir / _answer_marker(token)
        try:
            _write_handoff(self._capsule_dir, proof.name, {})
            with self._answers_lock as held:
                if not held:
                    raise CaptureBusy("proxy answers")
                self._drop_old_answers(proof)
        except Exception as exc:  # noqa: BLE001 -- the answer goes out either way
            with suppress(OSError):
                proof.unlink(missing_ok=True)
            _log.warning(
                "capture_proxy_answer_not_vouched",
                extra={"capsule": str(self._capsule_dir), "error_type": type(exc).__name__},
            )
            return None
        return token

    def _drop_old_answers(self, newest: Path) -> None:
        answers, now = self._answers, time.monotonic()
        answers.append((now, newest))
        while now - answers[0][0] > _UNUSED_ANSWER_KEPT_S:
            answers.popleft()[1].unlink(missing_ok=True)
        if len(answers) <= self._look_at:
            return
        unused = [answer for answer in answers if answer[1].exists()]
        over = max(0, len(unused) - _MAX_UNUSED_ANSWERS)
        self._answers = deque(unused[over:])
        self._look_at = len(self._answers) + _MAX_UNUSED_ANSWERS // 10
        if over:
            # Said first: a call must not read as missing because its token went.
            self._forgotten += over
            self._say_forgotten()
            for _, path in unused[:over]:
                path.unlink(missing_ok=True)

    def _say_forgotten(self) -> None:
        """Write the number into the proxy's own file. It must be there: making it again
        would open a capsule that was finalised in the meantime."""
        payload = {
            "pid": os.getpid(), "dropped_events": {}, _ANSWERS_FORGOTTEN: self._forgotten,
        }
        fd = os.open(self._running, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            # Longer than what was there, so one write replaces it.
            os.write(fd, (json.dumps(payload) + "\n").encode())
        finally:
            os.close(fd)


def now_ms() -> int:
    """The clock a token's time is read from (:func:`answered_by_own_proxy`)."""
    return time.time_ns() // 1_000_000


def answered_by_own_proxy(capsule_dir: Path, token: object, asked_at_ms: int) -> bool:
    """Whether *token* came with the answer of a proxy that accounts for its calls in
    *capsule_dir* to a request sent at *asked_at_ms*. **True once per token.**

    The proof is a file in the capsule directory itself, which no other server can have
    made: an address (a loopback one, say) or a name would prove nothing. Removing the
    file uses it up. A token older than the request belongs to another call, one whose
    client has no hook that would have used it. Never raises.
    """
    if not (isinstance(token, str) and len(token) == 26 and token.isascii() and token.isalnum()):
        return False  # any server may send this, and it becomes part of a file name
    try:
        if ULID.from_str(token).milliseconds < asked_at_ms:
            return False
        os.unlink(capsule_dir / _answer_marker(token))
    except (OSError, ValueError):
        return False
    return True


def _validated_counts(raw: bytes) -> dict[str, int]:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidWorkloadHealthError("not UTF-8 JSON") from exc
    counts = doc.get("dropped_events") if isinstance(doc, dict) else None
    if not isinstance(counts, dict) or len(counts) > MAX_STREAMS:
        raise InvalidWorkloadHealthError("dropped_events is not a bounded mapping")
    out: dict[str, int] = {}
    for stream, n in counts.items():
        if not isinstance(stream, str) or not stream or len(stream) > MAX_STREAM_NAME:
            raise InvalidWorkloadHealthError("invalid stream name")
        if stream not in CAPSULE_STREAMS:
            raise InvalidWorkloadHealthError("not a capsule stream name")
        # bool is an int subclass; a JSON true is not a count.
        if type(n) is not int or not 0 <= n <= MAX_COUNT:
            raise InvalidWorkloadHealthError(f"invalid count for {stream!r}")
        if n:
            out[stream] = n
    return out


def _counts_nothing(name: str) -> bool:
    return name.startswith((_PROXY_MARKER, _ANSWER_MARKER))


def _handoff_names(capsule_dir: Path) -> list[str]:
    names: list[str] = []
    try:
        with os.scandir(capsule_dir) as entries:
            for entry in entries:
                if entry.name.startswith(WORKLOAD_HEALTH_PREFIX) and entry.name.endswith(_SUFFIX):
                    names.append(entry.name)
    except OSError:
        return []
    # What a proxy says about its answers first, the answers themselves last.
    names.sort(key=lambda name: (
        name.startswith(_ANSWER_MARKER), not name.startswith(_PROXY_MARKER), name
    ))
    if sum(not _counts_nothing(name) for name in names) > MAX_HANDOFF_FILES:
        _log.warning(
            "capture_workload_health_truncated",
            extra={"capsule": str(capsule_dir), "files": len(names), "read": MAX_HANDOFF_FILES},
        )
    return names


def _read_one(capsule_dir: Path, name: str) -> tuple[dict[str, int], int]:
    """The counts in one hand-off file, and the tokens a proxy says it forgot."""
    try:
        raw = read_capsule_file(
            capsule_dir, name, max_bytes=MAX_HANDOFF_BYTES,
            operation="the capture-health merge",
        )
        counts = _validated_counts(raw)
        forgotten = json.loads(raw).get(_ANSWERS_FORGOTTEN, 0)
        valid = type(forgotten) is int and 0 <= forgotten <= MAX_COUNT
        return counts, forgotten if valid else 0
    except (OSError, CapsuleEntryError, InvalidWorkloadHealthError) as exc:
        _log.warning(
            "capture_workload_health_ignored",
            extra={"capsule": str(capsule_dir), "file": name, "reason": str(exc)[:200]},
        )
        return {}, 0


def merge_workload_drops(capsule_dir: Path, recorder: EventRecorder) -> dict[str, int]:
    """Fold every workload hand-off file into *recorder*, then remove the files.

    Returns the merged workload counts (empty when there were none). Every
    hand-off file found is removed, a malformed or refused one included, so
    none is left in the capsule. Never raises.
    """
    merged: dict[str, int] = {}
    uncertain = lost_for_certain = 0
    try:
        names = _handoff_names(capsule_dir)
        for index, name in enumerate(names):
            # The names that count nothing are last, so they take no other file's place.
            if index < MAX_HANDOFF_FILES:
                counts, forgotten = _read_one(capsule_dir, name)
                uncertain += forgotten
            else:
                counts = {} if _counts_nothing(name) else {_MODEL_CALLS: 1}
            for stream, n in counts.items():
                merged[stream] = min(MAX_COUNT, merged.get(stream, 0) + n)
            if name.startswith(_PROXY_FILE):  # the proxy knows that it wrote no record
                lost_for_certain += counts.get(_MODEL_CALLS, 0)
            try:
                os.unlink(capsule_dir / name)  # removes a link itself, never its target
            except OSError:
                pass
        if merged:
            # Each forgotten token stands for at most one call its client could not take back.
            uncertain = min(uncertain, max(0, merged.get(_MODEL_CALLS, 0) - lost_for_certain))
            recorder.merge_drops(
                merged, source=WORKLOAD_SOURCE,
                uncertain={_MODEL_CALLS: uncertain} if uncertain else None,
            )
    except Exception as exc:  # noqa: BLE001 -- capture health is fail-open
        _log.warning(
            "capture_workload_health_merge_failed",
            extra={"capsule": str(capsule_dir), "error_type": type(exc).__name__},
        )
    return merged
