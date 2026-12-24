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
  hand-off is never left in the capsule as unexplained evidence.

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
proxy is killed in between. An empty hand-off file marks the proxy itself, which is how
a hook knows that the answer to its request came from a proxy of its own capsule.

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
from pathlib import Path
from typing import Final

from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_file_for_write,
    read_capsule_file,
)
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import EventRecorder, get_process_recorder
from novafabric.capture.streams import CAPSULE_STREAMS

__all__ = [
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


def _flush_at_exit(capsule_dir: Path, registered_pid: int) -> None:
    if os.getpid() != registered_pid:
        return  # a fork() child: its counts include the parent's; never double-count
    flush_workload_drops(capsule_dir, get_process_recorder())


def register_workload_flush(capsule_dir: Path) -> None:
    """Flush this process's drop counts into *capsule_dir* at interpreter exit."""
    atexit.register(_flush_at_exit, Path(capsule_dir), os.getpid())


def _write_handoff(capsule_dir: Path, name: str, drops: dict[str, int]) -> None:
    payload = json.dumps({"pid": os.getpid(), "dropped_events": drops}) + "\n"
    with open_capsule_file_for_write(
        capsule_dir, name, mode="x", operation="the capture-health hand-off"
    ) as handle:
        handle.write(payload.encode("utf-8"))


def _proxy_marker(token: str) -> str:
    return f"{WORKLOAD_HEALTH_PREFIX}proxy-{token}{_SUFFIX}"


class ProxyAccounts:
    """The calls ``nova api-proxy`` answers for, in the capsule of the capture it runs in.

    Every method is fail-open. When a file cannot be written, :meth:`hold` returns
    ``None`` and the proxy does not vouch for the call, so the client's hook counts it.
    """

    def __init__(self, capsule_dir: Path) -> None:
        self._capsule_dir = capsule_dir
        self._numbers = itertools.count(1)
        #: Sent with each answer the proxy vouches for (:func:`answered_by_own_proxy`).
        self.token = new_ulid()
        try:
            _write_handoff(capsule_dir, _proxy_marker(self.token), {})
        except Exception as exc:  # noqa: BLE001 -- hold() then finds no marker
            _log.warning(
                "capture_proxy_marker_not_written",
                extra={"capsule": str(capsule_dir), "error_type": type(exc).__name__},
            )

    def hold(self, stream: str) -> Path | None:
        """Count one record of *stream* as lost until :meth:`release`."""
        # Without the marker the capture is finished, and its capsule takes no more files.
        if not answered_by_own_proxy(self._capsule_dir, self.token):
            return None
        name = f"{WORKLOAD_HEALTH_PREFIX}proxy-{self.token}-{next(self._numbers)}{_SUFFIX}"
        try:
            _write_handoff(self._capsule_dir, name, {stream: 1})
        except Exception as exc:  # noqa: BLE001 -- the call is forwarded either way
            _log.warning(
                "capture_proxy_call_not_held",
                extra={"capsule": str(self._capsule_dir), "error_type": type(exc).__name__},
            )
            return None
        return self._capsule_dir / name

    @staticmethod
    def release(held: Path | None) -> None:
        """The record was written: forget the count :meth:`hold` returned."""
        if held is not None:
            try:
                held.unlink(missing_ok=True)
            except OSError:
                _log.warning("capture_proxy_call_not_released")


def answered_by_own_proxy(capsule_dir: Path, token: object) -> bool:
    """Whether *token* is that of a proxy that accounts for its calls in *capsule_dir*.

    The proof is the marker in the capsule directory itself, which no other server can
    have made: an address (a loopback one, say) or a name would prove nothing.
    """
    if not (isinstance(token, str) and len(token) == 26 and token.isascii() and token.isalnum()):
        return False  # any server may send this, and it becomes part of a file name
    return os.path.isfile(capsule_dir / _proxy_marker(token))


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


def _handoff_names(capsule_dir: Path) -> list[str]:
    names: list[str] = []
    try:
        with os.scandir(capsule_dir) as entries:
            for entry in entries:
                if entry.name.startswith(WORKLOAD_HEALTH_PREFIX) and entry.name.endswith(_SUFFIX):
                    names.append(entry.name)
    except OSError:
        return []
    names.sort()
    if len(names) > MAX_HANDOFF_FILES:
        _log.warning(
            "capture_workload_health_truncated",
            extra={"capsule": str(capsule_dir), "files": len(names), "read": MAX_HANDOFF_FILES},
        )
    return names


def _read_one(capsule_dir: Path, name: str) -> dict[str, int]:
    try:
        raw = read_capsule_file(
            capsule_dir, name, max_bytes=MAX_HANDOFF_BYTES,
            operation="the capture-health merge",
        )
        return _validated_counts(raw)
    except (OSError, CapsuleEntryError, InvalidWorkloadHealthError) as exc:
        _log.warning(
            "capture_workload_health_ignored",
            extra={"capsule": str(capsule_dir), "file": name, "reason": str(exc)[:200]},
        )
        return {}


def merge_workload_drops(capsule_dir: Path, recorder: EventRecorder) -> dict[str, int]:
    """Fold every workload hand-off file into *recorder*, then remove the files.

    Returns the merged workload counts (empty when there were none). Every
    hand-off file found is removed, a malformed or refused one included, so
    none is left in the capsule. Never raises.
    """
    merged: dict[str, int] = {}
    try:
        names = _handoff_names(capsule_dir)
        for index, name in enumerate(names):
            if index < MAX_HANDOFF_FILES:
                for stream, n in _read_one(capsule_dir, name).items():
                    merged[stream] = min(MAX_COUNT, merged.get(stream, 0) + n)
            try:
                os.unlink(capsule_dir / name)  # removes a link itself, never its target
            except OSError:
                pass
        if merged:
            recorder.merge_drops(merged, source=WORKLOAD_SOURCE)
    except Exception as exc:  # noqa: BLE001 -- capture health is fail-open
        _log.warning(
            "capture_workload_health_merge_failed",
            extra={"capsule": str(capsule_dir), "error_type": type(exc).__name__},
        )
    return merged
