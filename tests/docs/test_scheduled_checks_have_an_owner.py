"""Every scheduled workflow has an owner and a first action written down (docs/ci.md).

A scheduled run fails with nobody looking. The table says who acts and what to do first;
this keeps it equal to the workflows that really have a ``schedule:`` trigger.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from docs._workflow_files import public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
HEADING = "## Scheduled checks and their owner (works today)"


def _scheduled_workflow_files() -> set[str]:
    files = set()
    for path in public_workflow_paths(REPO):
        doc: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
        on = doc.get("on", doc.get(True))  # PyYAML reads the bare key `on` as True
        if isinstance(on, dict) and "schedule" in on:
            files.add(path.name)
    return files


def _section() -> str:
    text = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    assert HEADING in text, "docs/ci.md lost the scheduled-checks table"
    return text.split(HEADING, 1)[1].split("\n## ", 1)[0]


def _rows() -> dict[str, str]:
    """Workflow file name to the "first action" cell of its row."""
    rows: dict[str, str] = {}
    for line in _section().splitlines():
        match = re.match(r"\|\s*`([\w.-]+\.yml)`\s*\|[^|]*\|(.*)\|\s*$", line)
        if match:
            assert match.group(1) not in rows, f"two rows for {match.group(1)}"
            rows[match.group(1)] = match.group(2).strip()
    return rows


def test_the_table_lists_exactly_the_scheduled_workflows() -> None:
    scheduled = _scheduled_workflow_files()
    listed = set(_rows())
    assert listed == scheduled, (
        f"no row for: {sorted(scheduled - listed)}; "
        f"row for a workflow without a schedule: {sorted(listed - scheduled)}"
    )


def test_every_row_says_what_to_do() -> None:
    empty = [name for name, action in _rows().items() if not action]
    assert not empty, f"no first action for: {empty}"


def test_the_section_names_the_owner() -> None:
    assert "[MAINTAINERS](../MAINTAINERS.md)" in _section()
