"""Say how many lines of a capsule file a report left out, in one wording.

A report skips a line that holds no record, so that one damaged line does not cost the
whole report. Without a word about it the result looks complete.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from novafabric._capsule_fs import read_capsule_text_or_none
from novafabric._lines import parse_jsonl_text


def count_skipped_lines(capsule_dir: Path, *names: str) -> dict[str, int]:
    """For each capsule file in *names*, how many lines hold no record.

    Files with none are not in the answer. Counts by the rule the readers skip by
    (:func:`~novafabric._lines.parse_jsonl_text`). A file that is missing or cannot
    be used counts as none: the report itself refuses that one.
    """
    counts: dict[str, int] = {}
    for name in names:
        try:
            text = read_capsule_text_or_none(
                capsule_dir, name, operation="counting unreadable lines"
            )
        except OSError:
            continue
        if text is not None and (skipped := parse_jsonl_text(text)[1]):
            counts[name] = skipped
    return counts


def skipped_lines_notes(skipped: Mapping[str, int], missing_from: str) -> list[str]:
    """One sentence per file in *skipped*: what is not in *missing_from*, and why."""
    notes = []
    for name, count in skipped.items():
        if count:
            lines, are = ("line", "is") if count == 1 else ("lines", "are")
            notes.append(
                f"{count} {lines} of {name} could not be read and {are} not in {missing_from}"
            )
    return notes
