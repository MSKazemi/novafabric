"""Whether the replay event log holds every line its writers tried to write.

The replayed process writes what the dispatchers and observers did to the event log, and
the engine scores the replay from it alone. A write never raises into the workload, so a
failed write (a full disk, a log made read-only, an interrupted append) used to lose its
line silently: a lost ``model_live`` read as no live call. Each writer
(``ReplayEventLog``, the child observer's ``EventLog``) now stamps every line with its
writer id (:data:`WRITER_KEY`) and a per-writer sequence number (:data:`SEQ_KEY`):

* a gap in the numbers one process wrote under one writer id is a lost line;
* a writer whose write failed also leaves :data:`WRITE_FAILED_EVENT` at interpreter exit
  (``atexit``), which shows a lost *last* line no later line could reveal;
* either one is the divergence :data:`EVENT_LOG_INCOMPLETE`, under every policy: the log
  cannot show what was not written, so the replay is not ``faithful``.

A forked child keeps the writer id and counter of its parent, so a process's numbers may
start anywhere; only gaps between its own lowest and highest number count. Lines without
a number (the generated ``sitecustomize``'s stdlib-only install-failure line) are not
judged. Limits: a process that loses every line, or loses its last line and then exits
without running ``atexit`` (``os._exit``, a signal), leaves nothing to compare -- its
dispatcher and observers are then missing from the log, which the observation and
outcome checks already refuse as evidence. Pure functions; no import-time IO.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from novafabric.replay._child_observer import (
    LOG_SEQ_KEY,
    LOG_WRITE_FAILED_EVENT,
    LOG_WRITER_KEY,
)

__all__ = [
    "EVENT_LOG_INCOMPLETE",
    "SEQ_KEY",
    "WRITER_KEY",
    "WRITE_FAILED_EVENT",
    "incomplete_divergence",
    "missing_events",
]

#: The per-writer sequence number of a line (1, 2, ...).
SEQ_KEY = LOG_SEQ_KEY
#: The id of the writer object that wrote a line.
WRITER_KEY = LOG_WRITER_KEY
#: Left at interpreter exit by a writer some of whose writes failed (``failed``: how many).
WRITE_FAILED_EVENT = LOG_WRITE_FAILED_EVENT
#: The divergence kind.
EVENT_LOG_INCOMPLETE = "event_log_incomplete"


def missing_events(events: Iterable[Any]) -> int:
    """How many lines the log is known to lack: the larger of the gaps in the sequence
    numbers and the failures writers reported at exit."""
    seen: dict[tuple[Any, Any], set[int]] = {}
    reported = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == WRITE_FAILED_EVENT:
            failed = ev.get("failed")
            if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
                reported += failed
        seq = ev.get(SEQ_KEY)
        if isinstance(seq, int) and not isinstance(seq, bool):
            seen.setdefault((ev.get("pid"), ev.get(WRITER_KEY)), set()).add(seq)
    gaps = sum(max(s) - min(s) + 1 - len(s) for s in seen.values())
    return max(gaps, reported)


def incomplete_divergence(events: Iterable[Any]) -> dict[str, Any] | None:
    """The ``event_log_incomplete`` divergence, or ``None`` when no line is known lost."""
    missing = missing_events(events)
    if not missing:
        return None
    return {
        "kind": EVENT_LOG_INCOMPLETE,
        "message": (
            f"the replay event log lost at least {missing} line"
            f"{'' if missing == 1 else 's'} the replayed process tried to write, so what it "
            "did cannot be read from the log in full (a live call may be among them)"
        ),
        "missing": missing,
    }
