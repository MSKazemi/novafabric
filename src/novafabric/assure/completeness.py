"""What in a capsule shows that its evidence is incomplete.

Finding nothing does not show that the evidence is complete: an event that was never
written leaves no mark. So this returns gaps, never a verdict of completeness.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric._capsule_fs import (
    CapsuleEntryError,
    list_capsule_dir_names,
    open_capsule_file,
)
from novafabric._capsule_incomplete import incomplete_capsule_kind, incomplete_capsule_message
from novafabric._oneline import PATH_LIMIT, one_line
from novafabric.assure.models import AssuranceResult, CheckStatus

#: Most record streams named one by one; the rest are counted.
_MAX_GAPS = 10


def completeness_gaps(capsule_dir: Path, results: list[AssuranceResult]) -> list[str]:
    """One line per sign that evidence is missing or unreadable."""
    gaps: list[str] = []
    kind = incomplete_capsule_kind(capsule_dir)
    if kind is not None:
        gaps.append(incomplete_capsule_message(kind, capsule_dir))
    for name in _stream_names(capsule_dir):
        gap = _stream_gap(capsule_dir, name)
        if gap is not None:
            gaps.append(gap)
    # A check that found fewer records than the manifest counts found a gap too.
    gaps.extend(
        r.message
        for r in results
        if r.status == CheckStatus.FAIL and r.evidence.get("missing") == "tool-calls.jsonl"
    )
    if len(gaps) > _MAX_GAPS:
        gaps[_MAX_GAPS:] = [f"and {len(gaps) - _MAX_GAPS} more"]
    return gaps


def _stream_names(capsule_dir: Path) -> list[str]:
    """Every ``*.jsonl`` entry of the capsule, of any kind: a link there is a gap too."""
    try:
        names = list_capsule_dir_names(capsule_dir, ".", operation="nova assure")
    except OSError:
        return []
    return [n for n in names if n.endswith(".jsonl")]


def _stream_gap(capsule_dir: Path, name: str) -> str | None:
    """Why the JSON Lines file *name* is not whole, or None."""
    shown = one_line(name, PATH_LIMIT)
    unreadable = 0
    try:
        with open_capsule_file(capsule_dir, name, operation="nova assure") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    record = None
                unreadable += not isinstance(record, dict)
    except (OSError, ValueError, CapsuleEntryError):
        return f"{shown} cannot be read"
    return f"{shown} has {unreadable} unreadable line(s)" if unreadable else None
