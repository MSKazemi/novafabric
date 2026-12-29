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

#: A gap key, plain or quoted, in YAML or JSON: a manifest without one is not parsed.
_MAYBE_GAP: Final[re.Pattern[bytes]] = re.compile(
    rb"""wire_capture["']?[ \t]*:(?![ \t]*(?:installed|installed-contended|scoped-concurrent)\s)"""
    rb"""|in_pod_capsule_sync["']?[ \t]*:|workload_output["']?[ \t]*:"""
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
    if metadata.get("in_pod_capsule_sync") == "failed":
        gaps["in_pod_capsule_sync"] = "failed"
    if metadata.get("workload_output") == "incomplete":
        gaps["workload_output"] = "incomplete"
    return gaps


def capsule_capture_gaps(capsule_dir: Path) -> dict[str, str] | None:
    """:func:`capture_gaps` of ``capsule.yaml`` in *capsule_dir*. Never raises.

    The file is read without following a link, up to the size a manifest may have.
    ``None`` means the manifest was not checked (missing, unreadable, too large or
    malformed), which is not the same as a manifest that records no gap.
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
        if not _MAYBE_GAP.search(raw):
            return {}
        from novafabric import _bounded_yaml  # noqa: PLC0415

        manifest = _bounded_yaml.safe_load(raw.decode("utf-8", "replace"))
        return capture_gaps(manifest) if isinstance(manifest, dict) else None
    except Exception:  # noqa: BLE001 -- whatever the cause, the answer is "not checked"
        return None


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
