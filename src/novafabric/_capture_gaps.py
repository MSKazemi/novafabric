"""What a capsule's manifest says was not captured.

Without it a call count of 0 from a runner that cannot record calls reads as "no
call was made". Only fixed words are returned, never the recorded reason.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

#: Additive optional field of a run summary and of the run detail.
CAPTURE_GAPS_FIELD: Final[str] = "capture_gaps"

#: ``wire_capture`` values under which every record the run counted is in the capsule.
_WIRE_CAPTURE_WHOLE: Final[frozenset[str]] = frozenset(
    {"installed", "installed-contended", "scoped-concurrent"}
)
#: ``wire_capture`` values that say calls may be missing from the capsule.
_WIRE_CAPTURE_GAPS: Final[frozenset[str]] = frozenset(
    {"unavailable", "not-reported", "none-active", "skipped-concurrent", "scoped-truncated"}
)
#: The keys that mean model or tool call records may be missing.
_CALL_GAPS: Final[tuple[str, ...]] = ("wire_capture", "in_pod_capsule_sync")

#: As ``yaml.dump`` writes a gap: a manifest without it is not parsed.
_MAYBE_GAP: Final[re.Pattern[bytes]] = re.compile(
    rb"wire_capture: (?!(?:installed|installed-contended|scoped-concurrent)\s)"
    rb"|in_pod_capsule_sync: |workload_output: "
)
#: Larger manifests are not read, as for the incomplete-capture check.
_MAX_MANIFEST_BYTES: Final[int] = 4 * 1024 * 1024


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
    if metadata.get("in_pod_capsule_sync") == "failed":
        gaps["in_pod_capsule_sync"] = "failed"
    if metadata.get("workload_output") == "incomplete":
        gaps["workload_output"] = "incomplete"
    return gaps


def capsule_capture_gaps(capsule_dir: Path) -> dict[str, str]:
    """:func:`capture_gaps` of ``capsule.yaml`` in *capsule_dir*. Never raises.

    The file is read without following a link and bounded in size; a missing or
    malformed manifest answers empty (other checks report it).
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415

    try:
        raw = read_capsule_file(
            capsule_dir, "capsule.yaml", operation="capture-gap check",
            max_bytes=_MAX_MANIFEST_BYTES,
        )
        if len(raw) > _MAX_MANIFEST_BYTES or not _MAYBE_GAP.search(raw):
            return {}
        from novafabric import _bounded_yaml  # noqa: PLC0415

        return capture_gaps(_bounded_yaml.safe_load(raw.decode("utf-8", "replace")))
    except (OSError, CapsuleEntryError, ValueError):
        return {}
    except Exception:  # noqa: BLE001 -- a malformed manifest is not this check's to report
        return {}


def call_gap_text(gaps: dict[str, str]) -> str | None:
    """``key=word`` for the gaps that concern call records, for a report cell."""
    return "; ".join(f"{key}={gaps[key]}" for key in _CALL_GAPS if key in gaps) or None


def mark_capture_gaps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``capture_gaps`` to each row whose capsule records one. Never raises.

    For rows from the runs cache, which holds no ``metadata``.
    """
    for row in rows:
        path = row.get("capsule_path")
        if CAPTURE_GAPS_FIELD in row or not isinstance(path, str) or not path:
            continue
        if gaps := capsule_capture_gaps(Path(path)):
            row[CAPTURE_GAPS_FIELD] = gaps
    return rows
