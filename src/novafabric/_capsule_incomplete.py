"""Tell a capsule whose capture stopped part way from a finished one.

``nova capture`` writes ``capsule.yaml`` once before finalization (lineage, the C2PA
marker and the OTel spans read it) and replaces it with the final manifest at the
end. The first write carries ``metadata.capture_incomplete``
(:data:`CAPTURE_INCOMPLETE_KEY`); only the final manifest drops it. So a capture
stopped in between -- its process killed, or a write that failed with the disk
full -- leaves either no ``capsule.yaml`` at all (it stopped before the manifest)
or one that still carries the key.

This module is the one definition every reader uses (``nova validate``,
``nova verify``, ``nova replay``, ``nova diff``, ``nova serve``'s run list and run
detail). It has no heavy imports, and every function here never raises.

A JSONL stream can be cut short on its own, too: a record whose append failed
part way (the disk filled) once left its first bytes behind with no newline.
The capture writers now remove such a partial record
(:mod:`novafabric.capture._line_append`), but a capsule written before that, or
by a process killed mid-write, can still end in one. :func:`torn_jsonl_streams`
finds such a final line, and ``nova validate``, ``nova replay`` and
``nova diff`` report it. A whole line that does not parse (a writer outside the
capture writers glued its record onto a partial one) is counted by
:func:`unparseable_whole_lines`, which ``nova validate`` warns about.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

#: The ``metadata`` key ``capsule.yaml`` carries until finalization writes the
#: final manifest. ``metadata`` values are free-form strings in the run-capsule
#: schema, so the key is no format change.
CAPTURE_INCOMPLETE_KEY = "capture_incomplete"
CAPTURE_INCOMPLETE_NOTE = (
    "capsule finalization had not completed when this manifest was written; "
    "a capsule whose capture finished never carries this key"
)

#: The streams ``nova capture`` creates in a capsule before the workload starts
#: (``CapsuleWriter.open``). A directory holding one of them but no
#: ``capsule.yaml`` is a capsule whose capture never reached its manifest.
CAPSULE_STREAM_FILES: tuple[str, ...] = (
    "trace.jsonl",
    "model-calls.jsonl",
    "tool-calls.jsonl",
    "assets.jsonl",
)

#: Why a capsule is incomplete: ``"no-manifest"`` (streams but no ``capsule.yaml``)
#: or ``"marker"`` (``capsule.yaml`` still carries the key).
IncompleteKind = Literal["no-manifest", "marker"]

#: Largest ``capsule.yaml`` searched for the marker. A marked manifest is the
#: pre-digest one (no ``evidence_digests`` map), so it is small; a larger file is a
#: finalized manifest and is not read at all.
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024

#: Most capsule-root ``*.jsonl`` streams :func:`torn_jsonl_streams` inspects.
_MAX_STREAMS_CHECKED = 64

#: Longest final line :func:`torn_jsonl_streams` reads back to parse. A longer
#: unterminated final line is not reported (the check never reads a whole stream).
_MAX_TAIL_BYTES = 16 * 1024 * 1024

#: The marker as ``yaml.dump`` writes it: a two-space key under ``metadata:``. A
#: cheap byte pre-filter so a list of finished capsules is never YAML-parsed for it.
_MARKER_BYTES = f"\n  {CAPTURE_INCOMPLETE_KEY}:".encode()


def capture_incomplete_note(manifest: Any) -> str | None:
    """``metadata.capture_incomplete`` of *manifest*, or None for a finished capsule."""
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get(CAPTURE_INCOMPLETE_KEY) if isinstance(metadata, dict) else None
    return str(value) if value else None


def capsule_streams_present(capsule_dir: Path) -> bool:
    """True when *capsule_dir* holds any capsule stream (a link counts; never followed)."""
    return any(os.path.lexists(capsule_dir / name) for name in CAPSULE_STREAM_FILES)


def manifest_marks_incomplete(capsule_dir: Path, *, prefilter: bool = False) -> bool:
    """True when ``capsule.yaml`` in *capsule_dir* carries the in-progress marker.

    The file is opened without following a link and bounded in size; a missing,
    linked, special or malformed manifest answers False (other checks report it).
    *prefilter* skips the YAML parse unless the marker appears as ``yaml.dump``
    writes it -- for a run list that checks many capsules; a single-capsule
    command parses every time, so a hand-reformatted manifest is still caught.
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415

    try:
        raw = read_capsule_file(
            capsule_dir, "capsule.yaml", operation="incomplete-capsule check",
            max_bytes=_MAX_MANIFEST_BYTES,
        )
    except (OSError, CapsuleEntryError, ValueError):
        return False
    if prefilter and _MARKER_BYTES not in raw:
        return False
    try:
        import yaml  # noqa: PLC0415

        return capture_incomplete_note(yaml.safe_load(raw.decode("utf-8", "replace"))) is not None
    except Exception:  # noqa: BLE001 -- a malformed manifest is not this check's to report
        return False


def incomplete_capsule_kind(capsule_dir: Path) -> IncompleteKind | None:
    """Why *capsule_dir* is an incomplete capsule, or None when nothing says it is."""
    try:
        if not os.path.lexists(capsule_dir / "capsule.yaml"):
            return "no-manifest" if capsule_streams_present(capsule_dir) else None
    except (OSError, ValueError):
        return None
    return "marker" if manifest_marks_incomplete(capsule_dir) else None


def incomplete_capsule_message(kind: IncompleteKind) -> str:
    """The one-line explanation every command prints for *kind*."""
    if kind == "no-manifest":
        return (
            "incomplete capsule: no capsule.yaml — the capture stopped before it "
            "wrote the manifest (its process was killed, or a write failed)"
        )
    return (
        "incomplete capsule: the capture did not finish writing it "
        "(metadata.capture_incomplete) — it stopped before the final manifest was "
        "written (its process was killed, or a write failed, e.g. with the disk full)"
    )


def incomplete_capsule_warning(capsule_dir: Path, command: str) -> str | None:
    """A one-line warning for a command that reads *capsule_dir*, or None.

    ``nova replay`` and ``nova diff`` still run on an incomplete capsule (what
    was recorded may be all there is), but their result rests on incomplete
    evidence, so they say so first. A capsule whose manifest is final but one of
    whose streams ends in a partial record (:func:`torn_jsonl_streams`) is
    warned about the same way: the partial record is not read.
    """
    kind = incomplete_capsule_kind(capsule_dir)
    if kind is not None:
        reason = incomplete_capsule_message(kind)
    else:
        torn = torn_jsonl_streams(capsule_dir)
        if not torn:
            return None
        reason = "; ".join(torn_stream_message(n) for n in torn)
    return (
        f"warning: {capsule_dir}: {reason}; "
        f"{command} reads what was recorded, which may be incomplete"
    )


def torn_final_line(capsule_dir: Path, name: str) -> bool:
    """True when JSONL stream *name* ends in a partial record.

    A partial record is a final line with no newline after it that does not
    parse as JSON: what an append cut short leaves behind, since every capture
    writer ends each record with a newline. A final line without a newline that
    *does* parse (a hand-written stream) is not partial. Opened without following
    a link; a missing, linked or special file, or a final line longer than
    :data:`_MAX_TAIL_BYTES`, answers False. Never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file  # noqa: PLC0415

    try:
        with open_capsule_file(capsule_dir, name, operation="torn-line check") as f:
            size = os.fstat(f.fileno()).st_size
            if size == 0:
                return False
            f.seek(size - 1)
            if f.read(1) == b"\n":
                return False
            start = max(0, size - _MAX_TAIL_BYTES)
            f.seek(start)
            tail = f.read(size - start)
    except (OSError, CapsuleEntryError, ValueError):
        return False
    cut = tail.rfind(b"\n")
    if cut < 0 and start > 0:
        return False  # the final line is longer than the bound: not judged
    last = tail[cut + 1 :]
    if not last.strip():
        return False
    try:
        json.loads(last.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return True
    return False


def torn_jsonl_streams(capsule_dir: Path) -> list[str]:
    """Names of the capsule-root ``*.jsonl`` streams that end in a partial record.

    Sorted; at most :data:`_MAX_STREAMS_CHECKED` streams are inspected. Never
    raises (an unreadable directory answers ``[]``).
    """
    try:
        with os.scandir(capsule_dir) as it:
            names = sorted(
                e.name for e in it
                if e.name.endswith(".jsonl") and e.is_file(follow_symlinks=False)
            )
    except (OSError, ValueError):
        return []
    return [n for n in names[:_MAX_STREAMS_CHECKED] if torn_final_line(capsule_dir, n)]


def torn_stream_message(name: str) -> str:
    """The one-line explanation every command prints for a torn stream *name*."""
    return (
        f"{name}: the last line is a partial record (no newline at its end, not "
        "valid JSON): a write was cut short, e.g. with the disk full, and that "
        "record is lost"
    )


def unparseable_whole_lines(capsule_dir: Path, name: str) -> tuple[int, int | None]:
    """``(count, first line number)`` of newline-terminated lines of *name* that do not parse.

    Blank lines are not counted, and neither is an unterminated final line
    (:func:`torn_final_line` reports that one). The stream is read line by line,
    never followed through a link. A missing or unreadable stream answers
    ``(0, None)``. Never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file  # noqa: PLC0415

    count = 0
    first: int | None = None
    try:
        with open_capsule_file(capsule_dir, name, operation="unparseable-line check") as f:
            for number, raw in enumerate(f, start=1):
                if not raw.endswith(b"\n") or not raw.strip():
                    continue
                try:
                    json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    count += 1
                    if first is None:
                        first = number
    except (OSError, CapsuleEntryError, ValueError):
        return 0, None
    return count, first
