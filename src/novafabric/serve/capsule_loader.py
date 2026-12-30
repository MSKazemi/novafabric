"""Walks `.novafabric/runs/` and parses capsule.yaml files.

The CLI never centralised this logic — each command did its own parsing.
The dashboard needs it as a single, typed entry point.

Every capsule file is read through :mod:`novafabric._capsule_fs`, so a link
planted in a capsule (``capsule.yaml -> ~/.kube/config``) is never followed: the
manifest reads as missing, a JSONL stream reads as empty (logged), and the
``inputs``/``outputs`` listings leave links out.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    iter_capsule_dirs,
    list_capsule_dir_files,
    read_capsule_file,
)
from novafabric._capsule_incomplete import (
    _MAX_MANIFEST_BYTES,
    capture_incomplete_note,
    manifest_marks_incomplete,
)
from novafabric._capture_gaps import CAPTURE_GAPS_FIELD, capture_gaps
from novafabric._counts import stored_count
from novafabric._decode_error import decode_utf8
from novafabric._time_bounds import stored_time
from novafabric._utf8 import encodable
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capsule._unseal import has_kept_seal
from novafabric.capture.record_roles import split_model_calls

if TYPE_CHECKING:
    from novafabric.query.cache import RunDateStore

_log = logging.getLogger(__name__)
_OPERATION = "the dashboard"


def discover_capsule_dirs(base: Path) -> list[Path]:
    """Return every directory under `base` that contains a capsule.yaml.

    Delegates to :func:`novafabric._capsule_fs.iter_capsule_dirs`: an entry
    that is itself a link (to a directory inside *or* outside `base`) is never
    listed, and neither is one whose ``capsule.yaml`` is a link.
    """
    if not base.exists() or not base.is_dir():
        return []
    return iter_capsule_dirs(base)


def confined_capsule_root(candidate: Path, capsule_dir: Path) -> Path | None:
    """*candidate* (an entry of *capsule_dir*), or ``None`` if ``nova serve`` must refuse it.

    A real directory is returned as is. A link is returned *resolved* when its
    target lies inside the server's read roots (the capsule dir itself, so an
    alias such as ``latest -> 01J...`` works, ``$NOVAFABRIC_HOME`` minus its
    secrets, and any ``NOVAFABRIC_SERVE_PATH_ROOTS`` entry), and is ``None``
    otherwise: a link to a directory elsewhere would put that directory behind
    every ``{run_id}`` route. Returning the resolved path means a link swapped
    after this check is not followed by the read.
    """
    if not candidate.is_symlink():
        return candidate
    from novafabric.serve import paths as serve_paths  # noqa: PLC0415

    try:
        return serve_paths.confine_read(candidate, capsule_dir)
    except serve_paths.PathConfinementError as exc:
        _log.warning(
            "capsule_root_link_refused",
            extra={"capsule": str(candidate), "reason": str(exc)[:200]},
        )
        return None


# Event files KG ingest reads; a dir is "ingestable" if it has any of them.
_KG_EVENT_FILES = ("model-calls.jsonl", "tool-calls.jsonl", "events.jsonl")


def discover_ingestable_dirs(base: Path) -> list[Path]:
    """Return subdirs of *base* containing a KG-ingestable event file.

    Unlike :func:`discover_capsule_dirs` (which requires capsule.yaml), this
    finds any directory holding ``model-calls.jsonl`` / ``tool-calls.jsonl`` /
    ``events.jsonl`` — the files KG ingest actually reads. Real capsules (which
    always carry a manifest) are a subset of what this returns, so KG bulk
    ingest no longer skips event-only capture directories.
    """
    if not base.exists() or not base.is_dir():
        return []
    return iter_capsule_dirs(base, markers=_KG_EVENT_FILES)


class ManifestFormatError(yaml.YAMLError, ValueError):
    """``capsule.yaml`` is not UTF-8, nests too deeply, or is not a YAML mapping.

    A ``yaml.YAMLError`` so every caller that already skips an unparsable
    manifest (``except (FileNotFoundError, yaml.YAMLError)``: the run list, the
    watcher, the content index) skips this one too, and a ``ValueError`` for the
    callers that catch that instead. Before, ``- a`` or ``42`` parsed to a list or
    an int and the first ``m.get`` raised ``AttributeError``, and non-UTF-8 bytes
    raised ``UnicodeDecodeError``: one such capsule turned the whole run list into
    a 500.
    """


#: Reads the named manifest file of a capsule, raising what ``read_capsule_file`` does.
ManifestReader = Callable[[Path, str], bytes]


def load_capsule_manifest(
    capsule_dir: Path, read: ManifestReader | None = None
) -> dict[str, Any]:
    """Parse capsule.yaml and return its dict.

    An empty manifest is ``{}``. *read* replaces the plain file read, for a caller
    that bounds it.

    Raises:
        FileNotFoundError: missing, or not a regular file (a link is never followed).
        yaml.YAMLError: not valid YAML; :class:`ManifestFormatError` when it is not
            UTF-8, nests too deeply, holds an impossible date or number, or is valid
            YAML but not a mapping.
    """
    try:
        if read is None:
            raw = read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
        else:
            raw = read(capsule_dir, "capsule.yaml")
    except CapsuleFileTooLargeError as exc:
        raise ManifestFormatError(str(exc)) from exc
    except CapsuleEntryError as exc:
        # A linked or special manifest is unreadable, never followed.
        raise FileNotFoundError(
            f"capsule.yaml in {capsule_dir} is not a regular file: {exc}"
        ) from exc
    except FileNotFoundError:
        raise FileNotFoundError(f"capsule.yaml not found in {capsule_dir}") from None
    try:
        text = decode_utf8(raw)
    except UnicodeDecodeError:
        raise ManifestFormatError(f"capsule.yaml in {capsule_dir} is not UTF-8") from None
    try:
        manifest = _bounded_yaml.safe_load_capsule(text)
    except RecursionError:
        raise ManifestFormatError(
            f"capsule.yaml in {capsule_dir} nests too deeply to parse"
        ) from None
    except ValueError as exc:
        raise ManifestFormatError(
            f"capsule.yaml in {capsule_dir} holds an impossible value: {exc}"
        ) from None
    if manifest is None:
        return {}
    if not isinstance(manifest, dict):
        raise ManifestFormatError(
            f"capsule.yaml in {capsule_dir} is a YAML {type(manifest).__name__}, not a mapping"
        )
    return manifest


#: Largest ``capsule.yaml`` the runs index and the content index parse.
DEFAULT_INDEX_MAX_MANIFEST_BYTES = _MAX_MANIFEST_BYTES
#: ``status`` of a listed run whose ``capsule.yaml`` the runs index did not read.
UNREADABLE_STATUS = "unreadable"


class ManifestTooLargeError(Exception):
    """``capsule.yaml`` is over the byte limit of the indexes."""


def index_max_manifest_bytes() -> int:
    """``NOVA_INDEX_MAX_MANIFEST_KB`` in bytes; the default when unset or unusable."""
    raw = os.environ.get("NOVA_INDEX_MAX_MANIFEST_KB")
    if raw:
        try:
            return max(1, int(raw)) * 1024
        except ValueError:
            pass
    return DEFAULT_INDEX_MAX_MANIFEST_BYTES


def _read_manifest_for_index(capsule_dir: Path, name: str) -> bytes:
    limit = index_max_manifest_bytes()
    raw = read_capsule_file(capsule_dir, name, limit=limit + 1, operation=_OPERATION)
    if len(raw) > limit:
        raise ManifestTooLargeError(f"{name} is larger than {limit} bytes")
    return raw


def load_manifest_for_index(capsule_dir: Path) -> dict[str, Any]:
    """:func:`load_capsule_manifest` for the indexes, with a byte limit.

    A manifest over the limit is not parsed. The run is still listed, under its
    directory name, by the stand-in returned here: status ``unreadable`` and no
    counts, so it does not read as a run that made no calls.
    """
    try:
        return load_capsule_manifest(capsule_dir, _read_manifest_for_index)
    except ManifestTooLargeError as exc:
        _log.warning(
            "runs index: capsule %s listed as unreadable: %s"
            " (NOVA_INDEX_MAX_MANIFEST_KB)",
            capsule_dir.name,
            exc,
        )
        return {
            "status": UNREADABLE_STATUS,
            "model_call_count": None,
            "tool_call_count": None,
            "mutating_tool_count": None,
        }


def load_jsonl(capsule_dir: Path, filename: str) -> list[dict[str, Any]]:
    """Parse a JSONL file relative to the capsule directory; empty list if missing.

    A line that is not UTF-8 JSON (a record cut short by a full disk, say) is
    skipped and logged, never raised: see :func:`load_jsonl_counted`.
    """
    return load_jsonl_counted(capsule_dir, filename)[0]


def load_jsonl_counted(capsule_dir: Path, filename: str) -> tuple[list[dict[str, Any]], int]:
    """Records of a capsule JSONL file, and how many non-blank lines were skipped.

    A line is skipped when it is not UTF-8, not JSON, or JSON that is not an
    object. It used to raise, so one partial record (an append cut short by a
    full disk) turned ``GET /api/runs/{run_id}`` into a 500. The count is
    returned so the caller can say records were left out
    (:data:`UNPARSED_LINES_FIELD`).
    """
    try:
        raw = read_capsule_file(capsule_dir, filename, operation=_OPERATION)
    except FileNotFoundError:
        return [], 0
    except CapsuleEntryError as exc:
        _log.warning(
            "capsule_file_not_followed",
            extra={"capsule": str(capsule_dir), "file": filename, "reason": str(exc)},
        )
        return [], 0
    out: list[dict[str, Any]] = []
    skipped = 0
    # Split on bytes: only \n / \r end a record (a JSON string may carry U+2028).
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            # Not UTF-8, not JSON, or nested too deeply to parse.
            skipped += 1
            continue
        if isinstance(record, dict):
            out.append(record)
        else:
            skipped += 1
    if skipped:
        _log.warning(
            "capsule_jsonl_lines_skipped",
            extra={"capsule": str(capsule_dir), "file": filename, "count": skipped},
        )
    return out, skipped


#: Additive optional field of the run detail: ``{file: count}`` of the JSONL
#: lines that could not be parsed and were left out. Absent when none were.
UNPARSED_LINES_FIELD = "unparsed_lines"


#: Additive optional field of a run summary and of the run detail: present (and
#: ``true``) only for a capsule whose capture stopped part way, so a run whose
#: manifest says ``status: success`` is not shown as a finished success.
CAPTURE_INCOMPLETE_FIELD = "capture_incomplete"


#: Additive optional field of a run summary: present (and ``true``) only for a
#: capsule carrying a seal, so the console can disable actions that rewrite it.
SEALED_FIELD = "sealed"
UNSEALED_FIELD = "unsealed"


def mark_sealed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``sealed: true`` to each row whose capsule has a ``.seal``, else
    ``unsealed: true`` where a seal was removed from it. Never raises."""
    for row in rows:
        path = row.get("capsule_path")
        if not isinstance(path, str) or not path:
            continue
        if is_sealed(Path(path)):
            row[SEALED_FIELD] = True
        elif has_kept_seal(Path(path)):
            row[UNSEALED_FIELD] = True
    return rows


def mark_capture_incomplete(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``capture_incomplete: true`` to each row whose capsule carries the marker.

    For rows from the runs cache, which holds no ``metadata``: each row's
    ``capsule_path`` is checked with a byte pre-filter, so a page of finished
    capsules costs one bounded read each and no YAML parse. A row that already
    says, or names no capsule, is left as it is. Never raises.
    """
    for row in rows:
        if CAPTURE_INCOMPLETE_FIELD in row:
            continue
        path = row.get("capsule_path")
        if isinstance(path, str) and path and manifest_marks_incomplete(
            Path(path), prefilter=True
        ):
            row[CAPTURE_INCOMPLETE_FIELD] = True
    return rows


#: Most ``capsule.yaml`` files one :meth:`IncompleteRunCounter.count` call reads.
#: ``/api/stats`` is recomputed every few seconds; a store with more capsules than
#: this is counted over several refreshes and reports ``None`` until it is.
INCOMPLETE_COUNT_READS_PER_PASS = 2000

#: Most manifest bytes one :meth:`IncompleteRunCounter.count` call reads (by the
#: files' ``lstat`` sizes). With the read cap it bounds how long a call holds its
#: lock, and the stats cache's lock when a request computes the stats.
INCOMPLETE_COUNT_BYTES_PER_PASS = 64 * 1024 * 1024


class IncompleteRunCounter:
    """How many capsules still carry ``metadata.capture_incomplete``, for ``/api/stats``.

    The runs-index path of ``/api/stats`` uses this; it applies the runs-index run
    list's check (:func:`manifest_marks_incomplete` with the byte pre-filter, as
    :func:`mark_capture_incomplete` does), so the count agrees with the rows that
    list reads as *Capture incomplete*. (The filesystem fallback counts the
    parsed summaries instead, which agree with its own run list.)

    Each manifest's answer is kept against its ``lstat`` signature (inode, size,
    mtime), so a refresh re-reads only manifests that changed: finalization
    replaces ``capsule.yaml``, which changes the signature. Every call still
    costs one ``lstat`` per listed capsule (the listing that precedes it already
    makes two). At most *max_reads* manifests and *max_bytes* bytes are read
    per call (a first read is always made, so a call makes progress); when a
    call could not check every capsule it answers ``None`` (not counted yet;
    absent is not zero) and the next call continues, so a store of N capsules
    reaches a number after about N / *max_reads* refreshes.

    A ``capsule.yaml`` that is not a regular file (a link) is not counted, as
    the run list does not list it. One larger than the shared helper's bound
    (4 MiB) is not read: the helper defines it as a final manifest (a marked
    manifest is the small pre-digest one), and every run list reads it so too.
    Thread-safe; never raises.
    """

    def __init__(
        self,
        max_reads: int = INCOMPLETE_COUNT_READS_PER_PASS,
        max_bytes: int = INCOMPLETE_COUNT_BYTES_PER_PASS,
    ) -> None:
        self._max_reads = max_reads
        self._max_bytes = max_bytes
        self._seen: dict[Path, tuple[tuple[int, int, int], bool]] = {}
        self._lock = threading.Lock()

    def count(self, capsule_dirs: list[Path]) -> int | None:
        """Incomplete captures among *capsule_dirs*, or ``None`` when not all were checked."""
        with self._lock:
            kept: dict[Path, tuple[tuple[int, int, int], bool]] = {}
            reads = 0
            bytes_read = 0
            every_capsule_checked = True
            total = 0
            for d in capsule_dirs:
                try:
                    st = os.lstat(d / "capsule.yaml")
                except (OSError, ValueError):
                    continue  # gone since the listing: no longer a listed run
                if not stat.S_ISREG(st.st_mode):
                    continue  # a link or special file: the run list does not list it
                signature = (st.st_ino, st.st_size, st.st_mtime_ns)
                previous = self._seen.get(d)
                if previous is not None and previous[0] == signature:
                    marked = previous[1]
                elif st.st_size > _MAX_MANIFEST_BYTES:
                    marked = False  # a final manifest by the helper's rule; never read
                elif reads and (
                    reads >= self._max_reads or bytes_read + st.st_size > self._max_bytes
                ):
                    every_capsule_checked = False
                    continue
                else:
                    reads += 1
                    bytes_read += st.st_size
                    marked = manifest_marks_incomplete(d, prefilter=True)
                kept[d] = (signature, marked)
                total += int(marked)
            self._seen = kept  # capsules no longer listed are forgotten
            return total if every_capsule_checked else None


def summarize_manifest(capsule_dir: Path, m: dict[str, Any]) -> dict[str, Any]:
    """The one-line run summary the dashboard list renders, from one manifest."""
    summary = _summary_fields(capsule_dir, m)
    if capture_incomplete_note(m) is not None:
        summary[CAPTURE_INCOMPLETE_FIELD] = True
    if gaps := capture_gaps(m):
        summary[CAPTURE_GAPS_FIELD] = gaps
    return mark_sealed([summary])[0]


def _summary_fields(capsule_dir: Path, m: dict[str, Any]) -> dict[str, Any]:
    from novafabric.registry.runs_cache import manifest_run_id  # noqa: PLC0415

    run_id = m.get("run_id")
    created_at = stored_time(m.get("created_at"))
    named = manifest_run_id(m, capsule_dir.name)
    if named is None:  # a surrogate is replaced below; anything else gives way to the name
        named = run_id if isinstance(run_id, str) else capsule_dir.name
    fields = {
        # Text, as the index stores it: a bare number here broke the text search.
        "run_id": named,
        "status": m.get("status"),
        # A list or mapping is no time: one such capsule broke the sort of every list.
        "created_at": created_at if isinstance(created_at, str) else None,
        "finished_at": stored_time(m.get("finished_at")),
        "duration_ms": m.get("duration_ms"),
        "exit_code": m.get("exit_code"),
        "model_call_count": stored_count(m.get("model_call_count", 0)),
        "tool_call_count": stored_count(m.get("tool_call_count", 0)),
        "mutating_tool_count": stored_count(m.get("mutating_tool_count", 0)),
        "command": (
            [str(t) for t in encodable(c)]
            if isinstance(c := m.get("command", []), list) else c
        ),
        "novafabric_version": m.get("novafabric_version"),
    }
    # What no answer can carry is replaced. The path stays: it names a directory.
    return {**encodable(fields), "capsule_path": str(capsule_dir.resolve())}


#: The most capsules one request reads when no index answers it.
MAX_FALLBACK_CAPSULES = 2000


@dataclass(frozen=True)
class Truncation:
    """What a run list read without an index left out."""

    read: int
    on_disk: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "read": self.read,
            "on_disk": self.on_disk,
            "reason": (
                f"there is no runs index, so only {self.read} of the {self.on_disk} "
                "capsules on disk were read (those with the latest run ids); the "
                "other runs are not listed, counted or searched"
            ),
            "remedy": "rebuild the runs index: Infra → Maintenance → reindex runs",
        }


class TooManyCapsulesError(Exception):
    """More capsules would have to be read than one request reads."""

    def __init__(self, capsules: int, limit: int) -> None:
        super().__init__(f"{capsules} capsules to read, over the limit of {limit}")
        self.capsules = capsules
        self.limit = limit


def fallback_capsules_since(
    dirs: list[Path], filename: str, since: float, dates: RunDateStore
) -> list[Path]:
    """The capsules of *dirs* to read for a total over records made after *since*.

    At most ``MAX_FALLBACK_CAPSULES`` of them: all of *dirs* when that few, else
    those that :func:`ended_before` does not leave out.

    Raises:
        TooManyCapsulesError: more than the limit are left. Reading some of them
            would give a smaller total, so none is chosen.
    """
    if len(dirs) <= MAX_FALLBACK_CAPSULES:
        return dirs
    over = ended_before(dirs, filename, since, dates)
    recent = [d for d in dirs if d not in over]
    if len(recent) > MAX_FALLBACK_CAPSULES:
        raise TooManyCapsulesError(len(recent), MAX_FALLBACK_CAPSULES)
    return recent


def ended_before(
    dirs: list[Path], filename: str, since: float, dates: RunDateStore
) -> set[Path]:
    """Those of *dirs*, all in one directory, that hold no record made after *since*.

    The manifest has to say that the run ended before: a copy or a restore can give
    *filename* any date. A file written later than that may still hold a later record.
    """
    old = [d for d in dirs if _written_at(d / filename) < since]
    if not old:
        return set()
    found = dates.of(old[0].parent, [d.name for d in old])
    return {
        d
        for d in old
        if (run := found.get(d.name)) is not None
        and run.finished is not None
        and max(run.created, run.finished) < since
    }


def _written_at(path: Path) -> float:
    """Modification time of *path* itself; unknown counts as recent."""
    try:
        return path.lstat().st_mtime
    except OSError:
        return float("inf")


def list_run_summaries(base: Path) -> list[dict[str, Any]]:
    """Compact one-line-per-run summary of every run under *base*."""
    return _summaries_of(discover_capsule_dirs(base))


def fallback_truncation(dirs: list[Path]) -> Truncation | None:
    """What a read of *dirs* without an index leaves out, or ``None`` for nothing."""
    if len(dirs) <= MAX_FALLBACK_CAPSULES:
        return None
    return Truncation(read=MAX_FALLBACK_CAPSULES, on_disk=len(dirs))


def list_run_summaries_bounded(
    base: Path,
) -> tuple[list[dict[str, Any]], Truncation | None]:
    """:func:`list_run_summaries` over at most ``MAX_FALLBACK_CAPSULES`` capsules.

    The capsules read are the last by directory name, which for run ids (ULIDs) are
    the newest. The second value is ``None`` when every capsule was read.
    """
    dirs = discover_capsule_dirs(base)
    cut = fallback_truncation(dirs)
    return _summaries_of(dirs if cut is None else dirs[-cut.read :]), cut


def _cannot_be_listed(capsule_dir: Path) -> bool:
    """Whether no answer can carry the path of *capsule_dir*; the log names it.

    Such a run is left out of a list, as the runs index leaves it out.
    """
    try:
        capsule_dir.name.encode()
    except UnicodeEncodeError:  # %r: the name itself cannot be written
        _log.warning("run list: skipped %r: the directory name is not UTF-8", capsule_dir.name)
        return True
    return False


def _listed_manifest(capsule_dir: Path) -> dict[str, Any] | None:
    """The manifest of one run of a list, or ``None`` for a run the list leaves out.

    One that the file system will not give is listed with status ``unreadable``,
    rather than fail the whole list or vanish from it.
    """
    try:
        return load_capsule_manifest(capsule_dir)
    except (FileNotFoundError, yaml.YAMLError):
        return None
    except OSError as exc:
        _log.warning(
            "run list: capsule %s listed as unreadable: %s",
            capsule_dir.name, type(exc).__name__,
        )
        return {
            "status": UNREADABLE_STATUS,
            "model_call_count": None,
            "tool_call_count": None,
            "mutating_tool_count": None,
        }


def _summaries_of(dirs: list[Path]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for d in dirs:
        if _cannot_be_listed(d):
            continue
        m = _listed_manifest(d)
        if m is None:
            continue
        summaries.append(summarize_manifest(d, m))
    # Newest first
    summaries.sort(key=lambda s: s.get("created_at") or "", reverse=True)
    return summaries


def run_summaries_for(base: Path, run_ids: list[str]) -> list[dict[str, Any]]:
    """Summaries for exactly *run_ids*, in the order given, in one directory pass.

    A run id with no readable capsule is omitted rather than invented — the
    caller reports how many it asked for, so a gap is visible, not papered over.
    """
    from novafabric.registry.runs_cache import manifest_run_id  # noqa: PLC0415

    wanted = set(run_ids)
    found: dict[str, dict[str, Any]] = {}
    for d in discover_capsule_dirs(base):
        if len(found) == len(wanted):
            break
        if _cannot_be_listed(d):
            continue
        m = _listed_manifest(d)
        if m is None:
            continue
        rid = (manifest_run_id(m, d.name) if m.get("run_id") else None) or d.name
        if rid in wanted and rid not in found:
            found[rid] = summarize_manifest(d, m)
    return [found[r] for r in run_ids if r in found]


def _list_dir_files(capsule_dir: Path, subdir: str) -> list[dict[str, Any]]:
    """Return [{name, size_bytes}] for files directly inside a capsule subdirectory."""
    listed = list_capsule_dir_files(capsule_dir, subdir, operation="nova serve")
    return [{"name": name, "size_bytes": size} for name, size in listed]


#: Reads one JSONL file of a capsule: its records and the lines skipped.
RecordReader = Callable[[Path, str], tuple[list[dict[str, Any]], int]]
#: Reads ``model-calls.jsonl``: logical records, transport records, lines skipped.
ModelCallReader = Callable[
    [Path], tuple[list[dict[str, Any]], list[dict[str, Any]], int]
]


def load_full_capsule(
    capsule_dir: Path,
    read_manifest: ManifestReader | None = None,
    read_records: RecordReader | None = None,
    read_model_calls: ModelCallReader | None = None,
) -> dict[str, Any]:
    """Manifest + every parsed sub-file. Used by /api/runs/{run_id}.

    The readers replace the plain ones, for a caller that bounds or pages them.
    """
    manifest = load_capsule_manifest(capsule_dir, read_manifest)
    # ADR-0305: ``model_calls`` holds one record per logical call; the wire
    # hook's transport records (HTTP attempts under an SDK call) are kept,
    # additively, under ``transport_model_calls``.
    unparsed: dict[str, int] = {}

    def _load(filename: str) -> list[dict[str, Any]]:
        records, skipped = (read_records or load_jsonl_counted)(capsule_dir, filename)
        if skipped:
            unparsed[filename] = skipped
        return records

    if read_model_calls is None:
        model_calls, transport = split_model_calls(_load("model-calls.jsonl"))
    else:
        model_calls, transport, skipped = read_model_calls(capsule_dir)
        if skipped:
            unparsed["model-calls.jsonl"] = skipped
    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    detail: dict[str, Any] = {
        "run_id": run_id_of(manifest, capsule_dir.name),
        "capsule_path": str(capsule_dir.resolve()),
        "manifest": manifest,
        "trace": _load("trace.jsonl"),
        "model_calls": model_calls,
        "transport_model_calls": transport,
        "tool_calls": _load("tool-calls.jsonl"),
        "lineage": _load("lineage.jsonl"),
        "assets": _load("assets.jsonl"),
        "inputs": _list_dir_files(capsule_dir, "inputs"),
        "outputs": _list_dir_files(capsule_dir, "outputs"),
    }
    if capture_incomplete_note(manifest) is not None:
        detail[CAPTURE_INCOMPLETE_FIELD] = True
    if gaps := capture_gaps(manifest):
        detail[CAPTURE_GAPS_FIELD] = gaps
    if unparsed:
        detail[UNPARSED_LINES_FIELD] = unparsed
    return detail
