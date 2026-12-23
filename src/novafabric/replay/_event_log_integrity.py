"""Whether the replay event log holds every line its writers tried to write.

The replayed process writes what the dispatchers and observers did to the event log, and
the engine scores the replay from it alone. A write never raises into the workload, so a
failed write (a full disk, a log made read-only, an interrupted append) used to lose its
line silently: a lost ``model_live`` read as no live call. Each writer
(``ReplayEventLog``, the child observer's ``EventLog``) now stamps every line with its
writer id (:data:`WRITER_KEY`) and a per-writer sequence number (:data:`SEQ_KEY`), and
keeps a *ledger* beside the log, ``<log>.<pid>.<writer>.ledger``: opened at the writer's
first event in a process and then overwritten in place, after each line is written or
fails, with the first and last number it tried to write. So the engine needs no later
line to see a loss, and :func:`missing_events` counts:

* a number the ledger holds that the log lacks, or a gap between two numbers one
  process wrote under one writer id -- the last line too, with the log never writable
  again;
* numbered lines whose writer left no ledger (it could not be created), and a ledger
  that does not read (empty after a failed first write, torn, malformed): at least one
  line each.

Any loss is the divergence :data:`EVENT_LOG_INCOMPLETE`, under every policy: the log
cannot show what was not written, so the replay is not ``faithful``. A forked child
keeps its parent's writer id and counter but opens its own ledger, so a process's
numbers may start anywhere. Lines without a number (an event log from before the
numbering, the generated ``sitecustomize``'s stdlib-only install-failure line) are not
judged and need no ledger. Limits: the ledger follows the line, so a process killed
between a failed line and its ledger update hides that line; a writer that can write
neither a line nor its ledger leaves nothing -- its process is then missing from the
log, which the observation checks already refuse as evidence; on a copy-on-write file
system a rewrite in place may itself need space. Pure functions besides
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
    "read_replay_file",
    "unreadable_log_entry",
    "UNREADABLE_KEY",
]

#: The per-writer sequence number of a line (1, 2, ...).
SEQ_KEY = LOG_SEQ_KEY
#: The id of the writer object that wrote a line.
WRITER_KEY = LOG_WRITER_KEY
#: The event :func:`read_ledgers` makes of one ledger (``first_seq``, ``last_seq``).
LEDGER_EVENT = "event_log_ledger"
#: Set on the :data:`LEDGER_EVENT` of a ledger that exists but does not read.
UNREADABLE_KEY = "unreadable"
#: A ledger is one short line; anything longer is not one.
_LEDGER_MAX_BYTES = 256
#: The divergence kind.
EVENT_LOG_INCOMPLETE = "event_log_incomplete"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _ledger_key(ledger: Path, log_name: str) -> tuple[Any, str]:
    """``(pid, writer)`` from ``<log>.<pid>.<writer>.ledger``; the pid an int if it is one."""
    middle = ledger.name[len(log_name) + 1 : -len(LOG_LEDGER_SUFFIX)]
    raw_pid, _, writer = middle.partition(".")
    # ASCII only: "\u00b2".isdigit() is true and int() refuses it. The name is the replayed
    # command's to choose; an odd one keys no line, so the ledger reads as unreadable.
    numeric = raw_pid.isascii() and raw_pid.isdigit()
    return (int(raw_pid) if numeric else raw_pid), writer


def _parse_ledger(raw: bytes, key: tuple[Any, str]) -> tuple[int, int] | None:
    """``(first, last)`` of a well-formed ledger whose pid and writer match its name."""
    if len(raw) > _LEDGER_MAX_BYTES or not raw.endswith(b"\n"):
        return None
    try:
        pid, writer, raw_first, raw_last = raw.decode("ascii").split()
        first, last = int(raw_first), int(raw_last)
    except (UnicodeDecodeError, ValueError):
        return None
    if (int(pid) if pid.isdigit() else pid, writer) != key or not 0 < first <= last:
        return None
    return first, last


def read_replay_file(path: Path, *, limit: int | None = None) -> bytes:
    """Read a file of the replay's temp dir, which the replayed command can write:
    a link at the file, or in place of that directory, is never followed.

    Raises:
        FileNotFoundError: there is no such file.
        CapsuleEntryError: it is a link or not a regular file.
    """
    from novafabric._capsule_fs import read_capsule_file

    return read_capsule_file(
        path.parent.parent, f"{path.parent.name}/{path.name}", limit=limit,
        operation="nova replay",
    )


def unreadable_log_entry() -> dict[str, Any]:
    """The event standing for a log that is there but is not read: lines are lost."""
    return {"event": LEDGER_EVENT, "pid": None, WRITER_KEY: None, UNREADABLE_KEY: True}


def read_ledgers(events_path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """One :data:`LEDGER_EVENT` per ledger beside *events_path*, in name order. A ledger
    that exists but does not read -- empty (its first write failed), torn, malformed --
    is one with :data:`UNREADABLE_KEY` set, never skipped. Never raises."""
    path = Path(events_path)
    out: list[dict[str, Any]] = []
    try:
        names = sorted(path.parent.glob(f"{path.name}.*{LOG_LEDGER_SUFFIX}"))
    except OSError:
        return out
    for ledger in names:
        key = _ledger_key(ledger, path.name)
        entry: dict[str, Any] = {"event": LEDGER_EVENT, "pid": key[0], WRITER_KEY: key[1]}
        from novafabric._capsule_fs import CapsuleEntryError

        try:
            raw = read_replay_file(ledger, limit=_LEDGER_MAX_BYTES + 1)
            span = _parse_ledger(raw, key)
        except (CapsuleEntryError, OSError):
            span = None
        if span is None:
            entry[UNREADABLE_KEY] = True
        else:
            entry["first_seq"], entry["last_seq"] = span
        out.append(entry)
    return out


def missing_events(events: Iterable[Any]) -> int:
    """How many lines the log is known to lack, per process and writer: the numbers from
    the lowest to the highest one seen or held in a ledger, less those the log has; and
    at least one for numbered lines whose writer left no ledger, or a ledger that does
    not read. Lines without a number (an older log) are not judged."""
    seen: dict[tuple[Any, Any], set[int]] = {}
    spans: dict[tuple[Any, Any], list[int]] = {}
    ledgered: set[tuple[Any, Any]] = set()
    unreadable: set[tuple[Any, Any]] = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        key = (ev.get("pid"), ev.get(WRITER_KEY))
        if ev.get("event") == LEDGER_EVENT:
            first, last = _int(ev.get("first_seq")), _int(ev.get("last_seq"))
            if ev.get(UNREADABLE_KEY) or first is None or last is None or not 0 < first <= last:
                unreadable.add(key)
            else:
                ledgered.add(key)
                spans.setdefault(key, []).extend((first, last))
            continue
        seq = _int(ev.get(SEQ_KEY))
        if seq is not None:
            seen.setdefault(key, set()).add(seq)
            spans.setdefault(key, []).append(seq)
    missing = 0
    for key in spans.keys() | unreadable:
        span = spans.get(key)
        gaps = max(span) - min(span) + 1 - len(seen.get(key, ())) if span else 0
        unaccounted = key in unreadable or key not in ledgered
        missing += max(gaps, 1) if unaccounted else gaps
    return missing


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
