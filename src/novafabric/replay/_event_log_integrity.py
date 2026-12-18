"""Whether the replay event log holds every line its writers tried to write.

The replayed process writes what the dispatchers and observers did to the event log, and
the engine scores the replay from it alone. A write never raises into the workload, so a
failed write (a full disk, a log made read-only, an interrupted append) used to lose its
line silently: a lost ``model_live`` read as no live call. Each writer
(``ReplayEventLog``, the child observer's ``EventLog``) now stamps every line with its
writer id (:data:`WRITER_KEY`) and a per-writer sequence number (:data:`SEQ_KEY`), and
keeps a *ledger* beside the log, ``<log>.<pid>.<writer>.ledger``: opened at the writer's
first event in a process and then overwritten in place with the first and last number it
tried to write. So the engine needs no later line to see a loss:

* a number the ledger holds that the log lacks, or a gap between two numbers one
  process wrote under one writer id, is a lost line -- the last one too, with the log
  never writable again;
* any loss is the divergence :data:`EVENT_LOG_INCOMPLETE`, under every policy: the log
  cannot show what was not written, so the replay is not ``faithful``.

A forked child keeps its parent's writer id and counter but opens its own ledger, so a
process's numbers may start anywhere. Lines without a number (the generated
``sitecustomize``'s stdlib-only install-failure line) are not judged. Limits: a writer
whose ledger cannot be created or first written (no inode or block left, the directory
unwritable) at its first event is judged by gaps alone; on a copy-on-write file system a
rewrite in place may itself need space. A process that loses every line and its ledger
leaves nothing -- its dispatcher and observers are then missing from the log, which the
observation checks already refuse as evidence. Pure functions besides
:func:`read_ledgers`; no import-time IO.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from novafabric.replay._child_observer import (
    LOG_LEDGER_SUFFIX,
    LOG_SEQ_KEY,
    LOG_WRITER_KEY,
)

__all__ = [
    "EVENT_LOG_INCOMPLETE",
    "SEQ_KEY",
    "WRITER_KEY",
    "LEDGER_EVENT",
    "incomplete_divergence",
    "missing_events",
    "read_ledgers",
]

#: The per-writer sequence number of a line (1, 2, ...).
SEQ_KEY = LOG_SEQ_KEY
#: The id of the writer object that wrote a line.
WRITER_KEY = LOG_WRITER_KEY
#: The event :func:`read_ledgers` makes of one ledger (``first_seq``, ``last_seq``).
LEDGER_EVENT = "event_log_ledger"
#: A ledger is one short line; anything longer is not one.
_LEDGER_MAX_BYTES = 256
#: The divergence kind.
EVENT_LOG_INCOMPLETE = "event_log_incomplete"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def read_ledgers(events_path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """One :data:`LEDGER_EVENT` per readable ledger beside *events_path*, in name order.
    A ledger that does not parse is skipped. Never raises."""
    path = Path(events_path)
    out: list[dict[str, Any]] = []
    try:
        names = sorted(
            p for p in path.parent.glob(f"{path.name}.*{LOG_LEDGER_SUFFIX}") if p.is_file()
        )
    except OSError:
        return out
    for ledger in names:
        try:
            raw = ledger.read_bytes()[: _LEDGER_MAX_BYTES + 1]
            pid, writer, raw_first, raw_last = raw.decode("ascii").split()
            first, last = int(raw_first), int(raw_last)
            entry = {
                "event": LEDGER_EVENT, "pid": int(pid), WRITER_KEY: writer,
                "first_seq": first, "last_seq": last,
            }
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if len(raw) <= _LEDGER_MAX_BYTES and 0 < first <= last:
            out.append(entry)
    return out


def missing_events(events: Iterable[Any]) -> int:
    """How many lines the log is known to lack, per process and writer: the numbers from
    the lowest to the highest one seen or held in a ledger, less those the log has."""
    seen: dict[tuple[Any, Any], set[int]] = {}
    spans: dict[tuple[Any, Any], list[int]] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        key = (ev.get("pid"), ev.get(WRITER_KEY))
        if ev.get("event") == LEDGER_EVENT:
            first, last = _int(ev.get("first_seq")), _int(ev.get("last_seq"))
            if first is not None and last is not None and 0 < first <= last:
                spans.setdefault(key, []).extend((first, last))
            continue
        seq = _int(ev.get(SEQ_KEY))
        if seq is not None:
            seen.setdefault(key, set()).add(seq)
            spans.setdefault(key, []).append(seq)
    return sum(
        max(span) - min(span) + 1 - len(seen.get(key, ())) for key, span in spans.items()
    )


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
