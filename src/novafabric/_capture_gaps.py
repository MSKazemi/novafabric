"""What a capsule's manifest says was not captured.

Without it a call count of 0 from a runner that cannot record calls reads as "no
call was made". Only fixed words are returned, never the recorded reason.
"""

from __future__ import annotations

import os
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

from novafabric._capsule_incomplete import health_report_unwritten

#: Additive optional field of a run summary and of the run detail.
CAPTURE_GAPS_FIELD: Final[str] = "capture_gaps"
#: Additive optional fields of an answer that sums runs, each present only when not
#: zero: runs that may lack call records, and runs whose manifest was not checked.
GAP_RUNS_FIELD: Final[str] = "runs_with_capture_gaps"
GAP_UNCHECKED_FIELD: Final[str] = "capture_gaps_unchecked_runs"
#: Most capsules one summed answer reads.
MAX_GAP_CHECKS: Final[int] = 10_000
_CACHE_ENTRIES: Final[int] = 2 * MAX_GAP_CHECKS

#: ``wire_capture`` values under which every record the run counted is in the capsule.
_WIRE_CAPTURE_WHOLE: Final[frozenset[str]] = frozenset(
    {"installed", "installed-contended", "scoped-concurrent"}
)
#: ``wire_capture`` values that say calls may be missing from the capsule.
_WIRE_CAPTURE_GAPS: Final[frozenset[str]] = frozenset(
    {"unavailable", "not-reported", "none-active", "skipped-concurrent", "scoped-truncated"}
)
#: The keys that mean model or tool call records may be missing.
_CALL_GAPS: Final[tuple[str, ...]] = (
    "wire_capture", "in_pod_capsule_sync", "capture_health", "manifest",
)
#: Streams of a lost health report that leave the model and tool call records short.
_CALL_STREAMS: Final[frozenset[str]] = frozenset({"model-calls.jsonl", "tool-calls.jsonl"})
#: What a listed run says when its manifest could not be checked.
_NOT_CHECKED: Final[dict[str, str]] = {"manifest": "not-checked"}

#: A gap key, plain or quoted, in YAML or JSON: a manifest without one is not parsed.
_MAYBE_GAP: Final[re.Pattern[bytes]] = re.compile(
    rb"""wire_capture["']?[ \t]*:(?![ \t]*(?:installed|installed-contended|scoped-concurrent)\s)"""
    rb"""|in_pod_capsule_sync["']?[ \t]*:|workload_output["']?[ \t]*:"""
    rb"""|capture_health_not_written["']?[ \t]*:"""
)
#: ``tool_call_count`` as a manifest writes it. A complete manifest has it, and
#: ``yaml.dump`` puts it after ``metadata``, ``status`` and ``tags``: a file without it
#: may have been cut before what would name a gap.
_FINAL_FIELD: Final[re.Pattern[bytes]] = re.compile(
    rb"""(?m)^tool_call_count[ \t]*:|(?:^|[{,])[ \t]*"tool_call_count"[ \t]*:"""
)


def capture_gaps(manifest: Any) -> dict[str, str]:
    """``{key: fixed word}`` for what *manifest* says was not captured; empty if nothing."""
    if not isinstance(manifest, dict):
        return {}
    metadata = manifest.get("metadata")
    tags = manifest.get("tags")
    metadata = metadata if isinstance(metadata, dict) else {}
    tags = tags if isinstance(tags, dict) else {}
    gaps: dict[str, str] = {}
    # Command capture and the SDK write ``metadata``; framework adapters write ``tags``.
    state = metadata.get("wire_capture", tags.get("wire_capture"))
    if state is not None and not (isinstance(state, str) and state in _WIRE_CAPTURE_WHOLE):
        known = isinstance(state, str) and state in _WIRE_CAPTURE_GAPS
        gaps["wire_capture"] = state if known else "unrecognised"
    sync = metadata.get("in_pod_capsule_sync")
    if sync in ("failed", "damaged"):
        gaps["in_pod_capsule_sync"] = sync
    if metadata.get("workload_output") == "incomplete":
        gaps["workload_output"] = "incomplete"
    # Counts that name only other streams leave the call records whole; no counts
    # (tampering only, or a value nothing here wrote) does not show that they are.
    lost = health_report_unwritten(manifest)
    if lost is not None and (not lost or _CALL_STREAMS & lost.keys()):
        gaps["capture_health"] = "not-written"
    return gaps


def call_record_gaps(manifest: Any) -> dict[str, str]:
    """:func:`capture_gaps` without the entries that leave the call records whole."""
    return {key: word for key, word in capture_gaps(manifest).items() if key in _CALL_GAPS}


def capsule_capture_gaps(capsule_dir: Path) -> dict[str, str] | None:
    """:func:`capture_gaps` of ``capsule.yaml`` in *capsule_dir*. Never raises.

    The file is read without following a link, up to the size a manifest may have.
    ``None`` means the manifest was not checked, which is not the same as a manifest
    that records no gap: it is missing, unreadable or too large, or it names no gap
    and lacks ``tool_call_count`` (empty or cut short), or it holds a gap key and
    cannot be parsed. A manifest without a gap key is not parsed.
    """
    from novafabric._capsule_fs import (  # noqa: PLC0415
        MAX_CAPSULE_MANIFEST_BYTES,
        read_capsule_file,
    )

    try:
        raw = read_capsule_file(
            capsule_dir, "capsule.yaml", operation="capture-gap check",
            max_bytes=MAX_CAPSULE_MANIFEST_BYTES,
        )
        gaps: dict[str, str] = {}
        if _MAYBE_GAP.search(raw):
            from novafabric import _bounded_yaml  # noqa: PLC0415

            manifest = _bounded_yaml.safe_load(raw.decode("utf-8", "replace"))
            if not isinstance(manifest, dict):
                return None
            gaps = capture_gaps(manifest)
        return gaps if gaps or _FINAL_FIELD.search(raw) else None
    except Exception:  # noqa: BLE001 -- whatever the cause, the answer is "not checked"
        return None


def call_gap_text(gaps: dict[str, str]) -> str | None:
    """``key=word`` for the gaps that concern call records, for a report cell."""
    return "; ".join(f"{key}={gaps[key]}" for key in _CALL_GAPS if key in gaps) or None


def mark_capture_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``capture_gaps`` to each row whose capsule records one. Never raises.

    For rows from the runs cache, which holds no ``metadata``. A row whose manifest
    was not checked says so, rather than looking like a run with nothing missing.
    """
    for row in rows:
        path = row.get("capsule_path")
        if CAPTURE_GAPS_FIELD in row or not isinstance(path, str) or not path:
            continue
        gaps = capsule_capture_gaps(Path(path))
        if gaps is None:
            row[CAPTURE_GAPS_FIELD] = dict(_NOT_CHECKED)
        elif gaps:
            row[CAPTURE_GAPS_FIELD] = gaps
    return rows


def _manifest_state(capsule_dir: Path) -> tuple[int, ...] | None:
    try:
        st = os.lstat(capsule_dir / "capsule.yaml")
    except OSError:
        return None
    return (st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class CaptureGapCounter:
    """How many of some runs may lack call records. Thread-safe; never raises.

    A summed answer is polled, so what a manifest said is kept and reused while the
    file is unchanged.
    """

    def __init__(self) -> None:
        self._kept: OrderedDict[str, tuple[tuple[int, ...], bool | None]] = OrderedDict()
        self._lock = threading.Lock()

    def _gapped(self, path: str) -> bool | None:
        """Whether calls may be missing from the capsule; ``None`` when not checked."""
        state = _manifest_state(Path(path))
        if state is None:
            return None
        with self._lock:
            kept = self._kept.get(path)
        if kept is not None and kept[0] == state:
            return kept[1]
        gaps = capsule_capture_gaps(Path(path))
        answer = None if gaps is None else call_gap_text(gaps) is not None
        with self._lock:
            self._kept[path] = (state, answer)
            self._kept.move_to_end(path)
            while len(self._kept) > _CACHE_ENTRIES:
                self._kept.popitem(last=False)
        return answer

    def fields(self, paths: Iterable[str]) -> dict[str, int]:
        """The response fields for the runs at *paths*, newest first; a zero adds none."""
        gapped = unchecked = 0
        for position, path in enumerate(paths):
            answer = None if position >= MAX_GAP_CHECKS else self._gapped(path)
            if answer is None:
                unchecked += 1
            elif answer:
                gapped += 1
        counts = {GAP_RUNS_FIELD: gapped, GAP_UNCHECKED_FIELD: unchecked}
        return {name: count for name, count in counts.items() if count}


def capsule_dirs_written_since(dirs: Iterable[Path], since: float) -> list[str]:
    """The capsules of *dirs* whose manifest was written after *since*, newest first.

    A capsule whose manifest cannot be looked at is kept, so that it is counted as
    not checked rather than left out.
    """
    found: list[tuple[float, str]] = []
    for capsule_dir in dirs:
        try:
            written = os.lstat(capsule_dir / "capsule.yaml").st_mtime
        except OSError:
            written = since
        if written >= since:
            found.append((written, str(capsule_dir)))
    return [path for _, path in sorted(found, reverse=True)]
