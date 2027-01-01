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
``nova diff`` report it. A whole line that is not a JSON object (a writer outside the
capture writers glued its record onto a partial one, or an interrupted record a
later append moved off the final line by starting a new line after it) is
counted by :func:`unparseable_whole_lines`. ``nova validate`` fails it in a
:data:`STRICT_STREAM_FILES` stream (the score and comment readers refuse a
file holding one; :func:`scan_whole_lines` also says when a stream could not be
read) and warns about it in every other capsule-root ``*.jsonl`` stream
(:func:`capsule_jsonl_streams`).
"""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Callable, Iterable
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
#: What a report says beside evidence it does not accept from an incomplete capsule.
CAPTURE_INCOMPLETE_REASON = f"{CAPTURE_INCOMPLETE_KEY}: the capture stopped before it finished"

#: The ``metadata`` key of a finished capsule whose capture lost records (or met
#: tampering) and then could not write ``capture-health.json``. Without it the absent
#: report reads as a clean run. The capsule is otherwise whole, so this is not
#: :data:`CAPTURE_INCOMPLETE_KEY`, which says finalization never completed.
HEALTH_UNWRITTEN_KEY = "capture_health_not_written"
_DROPPED_LABEL = "dropped events: "


def health_unwritten_value(error_type: str, dropped: dict[str, int]) -> str:
    """The value of :data:`HEALTH_UNWRITTEN_KEY`: the counts the lost report held."""
    counts = ", ".join(f"{name}={n}" for name, n in sorted(dropped.items())) or "none"
    return f"capture-health.json could not be written ({error_type}); {_DROPPED_LABEL}{counts}"


def health_report_unwritten(manifest: Any) -> dict[str, int] | None:
    """The drop counts of an unwritten health report; None when *manifest* names none."""
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get(HEALTH_UNWRITTEN_KEY) if isinstance(metadata, dict) else None
    if not value:
        return None
    dropped: dict[str, int] = {}
    for part in str(value).partition(_DROPPED_LABEL)[2].split(", "):
        name, _, count = part.partition("=")
        if count.isascii() and count.isdigit() and len(count) <= 18:
            dropped[name] = int(count)
    return dropped


#: The streams ``nova capture`` creates in a capsule before the workload starts
#: (``CapsuleWriter.open``). A directory holding one of them but no
#: ``capsule.yaml`` is a capsule whose capture never reached its manifest.
CAPSULE_STREAM_FILES: tuple[str, ...] = (
    "trace.jsonl",
    "model-calls.jsonl",
    "tool-calls.jsonl",
    "assets.jsonl",
)

#: Written by ``nova doctor --recover`` beside the streams it redacted.
RECOVERED_NAME = "recovered.json"

#: Why a capsule is incomplete: ``"no-manifest"`` (streams but no ``capsule.yaml``)
#: or ``"marker"`` (``capsule.yaml`` still carries the key).
IncompleteKind = Literal["no-manifest", "marker"]

#: Largest ``capsule.yaml`` searched for the marker. A marked manifest is the
#: pre-digest one (no ``evidence_digests`` map), so it is small; a larger file is a
#: finalized manifest and is not read at all.
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024

#: Most capsule-root ``*.jsonl`` streams :func:`torn_jsonl_streams` inspects.
_MAX_STREAMS_CHECKED = 64
_NOT_LOOKED_AT = "were not looked at"

#: Longest final line :func:`partial_final_line` reads back to parse. A longer
#: unterminated final line is not judged (the check never reads a whole stream):
#: :func:`torn_final_line` does not report it, and a strict append refuses it.
MAX_TAIL_BYTES = 16 * 1024 * 1024
_TAIL_CHUNK = 64 * 1024

#: Capsule streams whose readers reject a whole line that is not JSON. An append
#: to one never follows a partial final record (it is refused); see
#: :mod:`novafabric.capture._line_append`.
STRICT_STREAM_FILES: tuple[str, ...] = (
    "scores.jsonl",
    "comments.jsonl",
    "attestations.jsonl",
    "lineage.jsonl",
)

#: Most line numbers named for one stream; the count always covers all of them.
MAX_LINE_NUMBERS = 10

#: The marker as ``yaml.dump`` writes it: a two-space key under ``metadata:``. A
#: cheap byte pre-filter so a list of finished capsules is never YAML-parsed for it.
_MARKER_BYTES = f"\n  {CAPTURE_INCOMPLETE_KEY}:".encode()


#: ``io.novafabric.capture_method`` of the records a proxy writes, and the command.
_PROXY_COMMANDS = {"api-proxy": "nova api-proxy", "proxy": "nova mcp-proxy"}
#: The streams a proxy records into.
_PROXY_STREAMS = ("model-calls.jsonl", "tool-calls.jsonl")
_MAX_FIRST_RECORD_BYTES = 16 * 1024 * 1024


def proxy_only_recorder(capsule_dir: Path) -> str | None:
    """The proxy command whose records are what a manifest-less *capsule_dir* holds, else None.

    ``nova api-proxy`` and ``nova mcp-proxy`` on their own write record streams and no
    ``capsule.yaml``: nothing was killed and nothing failed, so a message must not say so.
    Told apart from a stopped capture by the first record of each stream, and by the run's
    lock, in which a capture names its workload. Only words a refusal; never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file  # noqa: PLC0415
    from novafabric.capture import _run_lock  # noqa: PLC0415

    commands: list[str] = []
    try:
        real = capsule_dir.resolve()
        if os.path.lexists(real / "capsule.yaml") or _run_lock.names_a_workload(
            _run_lock.lock_path(real.parent, real.name)
        ):
            return None
        for name in _PROXY_STREAMS:
            if not os.path.lexists(real / name):
                continue
            with open_capsule_file(real, name, operation="incomplete-capsule check") as handle:
                line = handle.readline(_MAX_FIRST_RECORD_BYTES)
            if not line.strip():
                continue
            method = json.loads(line)["extensions"]["io.novafabric.capture_method"]
            commands.append(_PROXY_COMMANDS[method])
    except (OSError, CapsuleEntryError, ValueError, KeyError, TypeError,
            RecursionError, RuntimeError):
        return None
    return " and ".join(f"`{c}`" for c in commands) or None


def capture_incomplete_note(manifest: Any) -> str | None:
    """``metadata.capture_incomplete`` of *manifest*, or None for a finished capsule."""
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get(CAPTURE_INCOMPLETE_KEY) if isinstance(metadata, dict) else None
    return str(value) if value else None


def capsule_streams_present(capsule_dir: Path) -> bool:
    """True when *capsule_dir* holds any capsule stream (a link counts; never followed)."""
    return any(os.path.lexists(capsule_dir / name) for name in CAPSULE_STREAM_FILES)


#: Why a scan of many capsules leaves a folder out. Only a running capture is no fault.
NO_MANIFEST = "no capsule.yaml"
UNREADABLE = "cannot be read"
RUNNING = "capture running"


def left_out_reason(folder: Path) -> str | None:
    """Why a scan leaves *folder* out without a manifest to pick it by; None if it need not say.

    A scan picks capsules by their ``capsule.yaml``. It names a folder that holds capsule
    records or a seal and none, or that cannot be read, rather than leaving it out unsaid.
    A dot-named folder is staging and ``lost+found`` belongs to the file system. A folder with
    ``capsule.json``, no seal and no capture stream is a whole distributed capsule
    (``capsule/writer.py``), not one that lost its manifest; with either, ``capsule.json`` may be
    that manifest renamed.
    """
    if folder.name.startswith(".") or folder.name == "lost+found":
        return None
    try:
        os.lstat(folder / "capsule.yaml")
        return None
    except FileNotFoundError:
        marks = (*CAPSULE_STREAM_FILES, *STRICT_STREAM_FILES, ".seal")
        if not any(os.path.lexists(folder / name) for name in marks):
            return None
        json_manifest = folder / "capsule.json"
        if (
            os.path.isfile(json_manifest)
            and not os.path.islink(json_manifest)
            and not os.path.lexists(folder / ".seal")
            and not capsule_streams_present(folder)
        ):
            return None
        reason = NO_MANIFEST
    except PermissionError:
        reason = UNREADABLE
    except OSError:
        return None
    # A capture that finished between the two looks has a manifest by now.
    if _capture_running(folder) or os.path.lexists(folder / "capsule.yaml"):
        return RUNNING
    return reason


def looks_damaged(folder: Path) -> bool:
    """True for a folder with no usable manifest that may be a capsule all the same."""
    return not folder.is_symlink() and left_out_reason(folder) in (NO_MANIFEST, UNREADABLE)


def counts_as_capsule(folder: Path) -> bool:
    """True for a folder a count of capsules includes.

    One with ``capsule.yaml``, or one that :func:`looks_damaged`: losing the manifest or the
    permission to read a capsule does not make it one capsule fewer.
    """
    try:
        if not folder.is_dir():
            return False
        if (folder / "capsule.yaml").exists():
            return True
    except OSError:
        pass  # cannot tell
    return looks_damaged(folder)


def _capture_running(folder: Path) -> bool:
    """True while the capture of *folder* holds its run lock. A sealed capsule runs no more."""
    from novafabric.capture import _run_lock  # noqa: PLC0415

    lock = _run_lock.lock_path(folder.parent, folder.name)
    return (
        _run_lock.supported()
        and not os.path.lexists(folder / ".seal")
        and os.path.isfile(lock)
        and _run_lock.is_held(lock)
    )


def folders_without_manifest(root: Path) -> dict[str, str]:
    """``name -> reason`` of the folders directly under *root* with a :func:`left_out_reason`.

    A linked entry is not listed: a scan never follows one.
    """
    return {
        child.name: reason
        for child in sorted(root.iterdir())
        if not child.is_symlink() and child.is_dir() and (reason := left_out_reason(child))
    }


def shown_folder_name(name: str) -> str:
    """*name* for text or JSON: a byte that is not UTF-8 is spelled, as ``\\xff``."""
    return os.fsencode(name).decode("utf-8", "backslashreplace")


def left_out_message(name: str, reason: str) -> str:
    """One line on a folder of :func:`folders_without_manifest`, for a command's warning."""
    from novafabric._oneline import one_line  # noqa: PLC0415

    shown = one_line(shown_folder_name(name), 255)
    if reason == RUNNING:
        return f"{shown}: {RUNNING}; skipped"
    if reason == UNREADABLE:
        return f"{shown} {UNREADABLE}"
    return f"{shown} holds capsule records but no capsule.yaml"


def left_out_fields(folders: dict[str, str]) -> dict[str, list[str]]:
    """*folders* as the report fields ``POST /api/lineage/import`` names; empty ones left out."""
    fields = {
        "folders_without_capsule_yaml": NO_MANIFEST,
        "folders_unreadable": UNREADABLE,
        "folders_with_running_capture": RUNNING,
    }
    return {
        key: names
        for key, reason in fields.items()
        if (names := [shown_folder_name(n) for n, why in folders.items() if why == reason])
    }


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
    return manifest_bytes_mark_incomplete(raw)


def manifest_bytes_mark_incomplete(raw: bytes) -> bool:
    """:func:`manifest_marks_incomplete` for ``capsule.yaml`` bytes already in hand."""
    if len(raw) > _MAX_MANIFEST_BYTES:
        return False
    try:
        from novafabric import _bounded_yaml  # noqa: PLC0415

        manifest = _bounded_yaml.safe_load(raw.decode("utf-8", "replace"))
        return capture_incomplete_note(manifest) is not None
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


def holds_unredacted_streams(capsule_dir: Path) -> bool:
    """True for a capsule whose capture was killed before its files were scanned.

    ``nova capture`` and the in-process capsules write ``capsule.yaml`` (with the
    in-progress marker) only after the main secret scan has redacted every stream, so a
    capsule that holds bytes but no manifest was stopped before that, and what it holds is
    raw. ``nova doctor --recover`` redacts it and writes ``recovered.json``.
    A command that would print, export, bundle or serve such a capsule's content refuses it.
    A directory is a capsule here if it has one of :data:`CAPSULE_STREAM_FILES`; a capsule
    whose files are all empty holds nothing to leak and does not count.
    """
    for done in (RECOVERED_NAME, "capsule.yaml"):
        if os.path.lexists(capsule_dir / done):
            return False
    return capsule_streams_present(capsule_dir) and _holds_bytes(capsule_dir)


def _holds_bytes(capsule_dir: Path) -> bool:
    """True when any regular file under *capsule_dir* is not empty (links are not followed)."""
    for dirpath, _dirnames, filenames in os.walk(capsule_dir, followlinks=False):
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size > 0:
                return True
    return False


def is_unfinished_capture(capsule_dir: Path) -> bool:
    """:func:`holds_unredacted_streams`, for a capsule a capture made (its lock is beside it).

    For the readers that also accept a directory with records and no manifest that no
    capture wrote: ``nova graph agent``, ``nova kg ingest``, ``nova cost estimate``,
    ``nova eval offline``. A capture killed by a version that took no lock is not told apart
    from such a directory.
    """
    if not holds_unredacted_streams(capsule_dir):
        return False
    from novafabric.capture._run_lock import lock_path  # noqa: PLC0415

    real = capsule_dir.resolve()
    return os.path.lexists(lock_path(real.parent, real.name))


class UnredactedCapsuleError(ValueError):
    """A reader was handed a capsule :func:`is_unfinished_capture` is true for."""

    def __init__(self, command: str, capsule_dir: Path) -> None:
        super().__init__(unredacted_capsule_message(command, capsule_dir))


def unredacted_capsule_message(command: str, capsule_dir: Path) -> str:
    """The one line a command prints when it refuses an unredacted capsule.

    It names ``--legacy`` for a run that recovery skips without it: one with no lock file
    (v0.122.0 and earlier wrote none), with a lock that cannot prove the run dead, or whose
    workload outlives its killed capture. A capture that still runs is not one of them. It
    does not say "try again": recovery writes no ``capsule.yaml``, so most commands still
    refuse the capsule afterwards.
    """
    recover = "`nova doctor --recover`"
    if recovery_needs_legacy(capsule_dir):
        recover = "`nova doctor --recover --legacy`, once nothing writes to it any more,"
    proxy = proxy_only_recorder(capsule_dir)
    if proxy is not None:
        return (
            f"this capsule has no capsule.yaml (its records are from {proxy}, and a proxy "
            f"writes none) and was not scanned for secrets as a whole, so `{command}` will "
            f"not read it. {recover} scans it; the capsule stays incomplete, and a command "
            "that needs a finished one still refuses it."
        )
    return (
        f"this capsule's capture stopped before it was finished and its streams are not "
        f"redacted, so `{command}` will not read it. {recover} redacts them; the capsule "
        "stays incomplete, and a command that needs a finished one still refuses it."
    )


def recovery_needs_legacy(capsule_dir: Path) -> bool:
    """True when ``nova doctor --recover`` skips *capsule_dir* unless ``--legacy`` is passed."""
    from novafabric.capture._run_lock import (  # noqa: PLC0415
        group_alive,
        is_detached,
        is_held,
        lock_path,
    )

    try:
        real = capsule_dir.resolve()
        lock = lock_path(real.parent, real.name)
        if not os.path.lexists(lock):
            return True
        # A detached run needs it once it has ended, also while its lock is still held.
        return is_detached(lock) or (not is_held(lock) and group_alive(lock))
    except (OSError, RuntimeError, ValueError):
        return False


#: The key of ``recovered.json`` that keeps what the run's lock said about its call.
RECOVERED_IDENTITY_KEY = "call"
_MAX_RECOVERED_BYTES = 64 * 1024


def unfinished_call(capsule_dir: Path) -> dict[str, str] | None:
    """Which call an unfinished capsule belongs to (experimental); None: not known.

    Read from the lock beside it, or from ``recovered.json`` once it was recovered. The keys
    are those of ``_run_lock.IDENTITY_KEYS``. It is what the recording process claimed, and
    is never derived from anything else in the capsule. Never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415
    from novafabric.capture._run_lock import checked_identity, identity_of  # noqa: PLC0415

    try:
        real = capsule_dir.resolve()
        found = identity_of(real.parent, real.name)
        if found is not None or not os.path.lexists(real / RECOVERED_NAME):
            return found
        note = json.loads(
            read_capsule_file(
                real, RECOVERED_NAME, operation="incomplete-capsule check",
                max_bytes=_MAX_RECOVERED_BYTES,
            )
        )
    except (OSError, CapsuleEntryError, ValueError, RecursionError, RuntimeError):
        return None
    call = note.get(RECOVERED_IDENTITY_KEY) if isinstance(note, dict) else None
    return checked_identity(call) if isinstance(call, dict) else None


def unfinished_call_text(capsule_dir: Path) -> str | None:
    """:func:`unfinished_call` in one line, or None when it is not known."""
    call = unfinished_call(capsule_dir)
    return None if call is None else ", ".join(f"{k} {v}" for k, v in call.items())


def incomplete_capsule_message(kind: IncompleteKind, capsule_dir: Path | None = None) -> str:
    """The one-line explanation every command prints for *kind*.

    With *capsule_dir* it also names the call, when the capture recorded which it was.
    """
    call = None if capsule_dir is None else unfinished_call_text(capsule_dir)
    if call is not None:
        return f"{incomplete_capsule_message(kind)}; the call recorded at its start: {call}"
    if kind == "no-manifest":
        proxy = None if capsule_dir is None else proxy_only_recorder(capsule_dir)
        if proxy is not None:
            return (
                f"incomplete capsule: no capsule.yaml — its records are from {proxy}, and a "
                "proxy writes no manifest (only a `nova capture` that finishes does)"
            )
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
        reason = incomplete_capsule_message(kind, capsule_dir)
    else:
        torn = torn_jsonl_streams(capsule_dir)
        if not torn:
            return None
        reason = "; ".join(torn_stream_message(n) for n in torn)
    return (
        f"warning: {capsule_dir}: {reason}; "
        f"{command} reads what was recorded, which may be incomplete"
    )


def read_at_fd(fd: int) -> Callable[[int, int], bytes]:
    """A ``read_at(offset, n)`` over *fd*: ``os.pread``, or ``lseek`` + ``read`` without it."""
    pread = getattr(os, "pread", None)
    if pread is not None:
        return lambda offset, n: pread(fd, n, offset)

    def _seek_read(offset: int, n: int) -> bytes:  # pragma: no cover - no pread (Windows)
        os.lseek(fd, offset, os.SEEK_SET)
        return os.read(fd, n)

    return _seek_read


def partial_final_line(read_at: Callable[[int, int], bytes], size: int) -> bool | None:
    """Whether a stream of *size* bytes ends in a partial record -- the one shared rule.

    *read_at(offset, n)* returns *n* bytes at *offset*. True: the final line has
    no newline after it and is a partial record (:func:`is_partial_record`).
    False: the stream is empty, ends in a newline, or its unterminated final line
    is whole JSON. None: the unterminated final line is longer than
    :data:`MAX_TAIL_BYTES`, so it is not judged. Reads backwards in 64 KiB
    chunks. Raises what *read_at* raises, and ``OSError`` when the stream
    shrinks while it is read.
    """
    if size <= 0 or read_at(size - 1, 1) == b"\n":
        return False
    chunks: list[bytes] = []
    pos = size
    read = 0
    while pos > 0:
        if read >= MAX_TAIL_BYTES:
            return None
        n = min(_TAIL_CHUNK, pos, MAX_TAIL_BYTES - read)
        pos -= n
        chunk = read_at(pos, n)
        if len(chunk) != n:
            raise OSError(errno.EIO, "the stream changed while its final line was read")
        read += n
        cut = chunk.rfind(b"\n")
        if cut >= 0:
            chunks.append(chunk[cut + 1 :])
            break
        chunks.append(chunk)
    return is_partial_record(b"".join(reversed(chunks)))


def _final_line_state(capsule_dir: Path, name: str) -> bool | None:
    """:func:`partial_final_line` of capsule stream *name*, opened without a link. Raises."""
    from novafabric._capsule_fs import open_capsule_file  # noqa: PLC0415

    with open_capsule_file(capsule_dir, name, operation="torn-line check") as f:
        fd = f.fileno()
        return partial_final_line(read_at_fd(fd), os.fstat(fd).st_size)


def torn_final_line(capsule_dir: Path, name: str) -> bool:
    """True when JSONL stream *name* ends in a partial record.

    A partial record is a final line with no newline after it that does not
    parse as JSON: what an append cut short leaves behind, since every capture
    writer ends each record with a newline. A final line without a newline that
    *does* parse (a hand-written stream) is not partial. Opened without following
    a link; a missing, linked or special file, or a final line longer than
    :data:`MAX_TAIL_BYTES`, answers False. Never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415

    try:
        return _final_line_state(capsule_dir, name) is True
    except (OSError, CapsuleEntryError, ValueError):
        return False


def strict_append_refused(capsule_dir: Path, name: str) -> bool:
    """True when a strict append to stream *name* would be refused.

    The same rule as ``append_line(..., strict=True)``: the stream ends in a
    partial record, or in an unterminated final line longer than
    :data:`MAX_TAIL_BYTES`, or that final line cannot be read. A missing stream
    answers False. Never raises.
    """
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415

    try:
        return _final_line_state(capsule_dir, name) is not False
    except FileNotFoundError:
        return False
    except (OSError, CapsuleEntryError, ValueError):
        return True


def is_partial_record(line: bytes | str) -> bool:
    """True when *line* -- a stream's final line, with no newline after it -- is a partial record.

    The one rule every reader applies to an unterminated final line: it is a
    partial record when it is not blank and does not parse as JSON (not UTF-8
    counts as not parsing). An unterminated final line that parses is a whole
    record (a hand-written stream). Never raises.
    """
    if not line.strip():
        return False
    try:
        json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: nested deeper than the decoder allows -- not a record.
        return True
    return False


def capsule_jsonl_streams(capsule_dir: Path) -> list[str]:
    """Names of the capsule-root ``*.jsonl`` regular files (no link), sorted.

    At most :data:`_MAX_STREAMS_CHECKED` names. Never raises (an unreadable
    directory answers ``[]``). A caller that says something about *every* stream
    needs :func:`streams_to_check`, which also says what was left out.
    """
    return streams_to_check(capsule_dir)[0]


def streams_to_check(capsule_dir: Path) -> tuple[list[str], str | None]:
    """:func:`capsule_jsonl_streams`, and what is not in that list, or None.

    The second value is a statement for a report: ``*.jsonl`` names over the limit,
    ones that are no regular file (a link, FIFO or directory: no reader opens it), or
    a directory that cannot be listed. It holds counts only, never a name. A capsule
    directory that does not exist leaves nothing out. Never raises.
    """
    names: list[str] = []
    special = 0
    try:
        with os.scandir(capsule_dir) as it:
            for entry in it:
                if not entry.name.endswith(".jsonl"):
                    continue
                if entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
                else:
                    special += 1
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError):
        return [], "the capsule directory could not be listed"
    left_out = []
    if special:
        left_out.append(f"{special} stream(s) are not regular files and were not read")
    if len(names) > _MAX_STREAMS_CHECKED:
        left_out.append(
            f"{len(names) - _MAX_STREAMS_CHECKED} stream file(s) {_NOT_LOOKED_AT} "
            f"(at most {_MAX_STREAMS_CHECKED} are)"
        )
    return sorted(names)[:_MAX_STREAMS_CHECKED], "; ".join(left_out) or None


def torn_jsonl_streams(capsule_dir: Path) -> list[str]:
    """Names of the capsule-root ``*.jsonl`` streams that end in a partial record.

    Sorted; at most :data:`_MAX_STREAMS_CHECKED` streams are inspected
    (:func:`capsule_jsonl_streams`). Never raises.
    """
    return [n for n in capsule_jsonl_streams(capsule_dir) if torn_final_line(capsule_dir, n)]


def torn_stream_message(name: str) -> str:
    """The one-line explanation every command prints for a torn stream *name*."""
    return (
        f"{name}: the last line is a partial record (no newline at its end, not "
        "valid JSON): a write was cut short, e.g. with the disk full, and that "
        "record is lost"
    )


def unparseable_whole_lines(capsule_dir: Path, name: str) -> tuple[int, int | None]:
    """``(count, first line number)`` of the lines of *name* that are not JSON objects.

    Blank lines are not counted, and neither is an unterminated final line that does
    not parse (:func:`torn_final_line` reports that one). A line nested deeper than
    the JSON decoder allows counts as not parsing. The stream is read line by line,
    never followed through a link. A missing or unreadable stream answers
    ``(0, None)`` (:func:`scan_whole_lines` tells the two apart). Never raises.
    """
    count, first, _unreadable = scan_whole_lines(capsule_dir, name)
    return count, first


def scan_whole_lines(capsule_dir: Path, name: str) -> tuple[int, int | None, str | None]:
    """:func:`unparseable_whole_lines` plus why a present stream could not be read.

    Answers ``(count, first line number, None)`` for a stream read to its end
    and for a missing one, and ``(0, None, reason)`` for a stream that is present
    but could not be opened or read (permissions, a link or special file, an I/O
    error) -- what ``nova validate`` fails for a strict stream. Never raises.
    """
    count, numbers, unreadable = scan_lines(capsule_dir, name, torn_too=False)
    return count, numbers[0] if numbers else None, unreadable


def scan_lines(
    capsule_dir: Path, name: str, *, torn_too: bool
) -> tuple[int, list[int], str | None]:
    """:func:`scan_whole_lines` with the first :data:`MAX_LINE_NUMBERS` line numbers.

    With *torn_too* a final line that is a partial record is counted as well.
    """
    from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file  # noqa: PLC0415

    try:
        with open_capsule_file(capsule_dir, name, operation="unparseable-line check") as f:
            return (*not_json_lines(f, torn_too=torn_too), None)
    except FileNotFoundError:
        return 0, [], None
    except (OSError, CapsuleEntryError, ValueError) as exc:
        return 0, [], str(exc) or type(exc).__name__


def not_json_lines(lines: Iterable[bytes], *, torn_too: bool) -> tuple[int, list[int]]:
    """How many of *lines* are not JSON objects, and the numbers of the first of them.

    Every record is an object, and readers skip any other value (``null``, ``7``), so
    such a line holds no record either. A blank line is not counted. A final line with
    no newline that does not parse is counted only with *torn_too*. Raises only what
    reading *lines* raises.
    """
    count = 0
    numbers: list[int] = []
    for number, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            broken = not isinstance(json.loads(raw.decode("utf-8")), dict)
        except (UnicodeDecodeError, ValueError, RecursionError):
            broken = torn_too or raw.endswith(b"\n")
        if broken:
            count += 1
            if len(numbers) < MAX_LINE_NUMBERS:
                numbers.append(number)
    return count, numbers


def record_incomplete_reason(capsule_dir: Path) -> str | None:
    """Why no report may call the record of *capsule_dir* complete, or None.

    The capture stopped part way; or a capsule-root stream holds a line that is not a
    JSON object (a torn final line counts), which is lost to every reader; or a stream
    could not be read or was not looked at, so nobody knows what it holds. The text
    holds counts only, never a name from the capsule. None does not mean that the
    record is complete. Reads at most :data:`_MAX_STREAMS_CHECKED` streams; never raises.
    """
    if incomplete_capsule_kind(capsule_dir) is not None:
        return CAPTURE_INCOMPLETE_REASON
    return unreadable_record_reason(capsule_dir)


def unreadable_record_reason(capsule_dir: Path, *, count_unlooked: bool = True) -> str | None:
    """The stream half of :func:`record_incomplete_reason`: the manifest is not asked.

    For a caller that looks while the capture is still running. With *count_unlooked*
    False, streams past the :data:`_MAX_STREAMS_CHECKED` limit are no reason by
    themselves: nothing is known to be wrong with them.
    """
    names, left_out = streams_to_check(capsule_dir)
    scans = [scan_lines(capsule_dir, name, torn_too=True) for name in names]
    found = []
    if files := sum(1 for count, _, _ in scans if count):
        lines = sum(count for count, _, _ in scans)
        found.append(f"{lines} line(s) in {files} stream file(s) are not valid JSON objects")
    if unread := sum(1 for _, _, unreadable in scans if unreadable is not None):
        found.append(f"{unread} stream file(s) could not be read")
    if left_out is not None:
        reasons = left_out.split("; ")
        if not count_unlooked:
            reasons = [r for r in reasons if _NOT_LOOKED_AT not in r]
        found.extend(reasons)
    if not found:
        return None
    return f"unreadable_lines: {'; '.join(found)}, so the record of this run is not complete"
