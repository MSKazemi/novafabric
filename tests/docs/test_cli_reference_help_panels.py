"""Guard: the help-panel table in docs/cli-reference.md matches ``nova --help``.

``docs/cli-reference.md`` shows how ``nova --help`` groups the top-level
commands. The source of truth is ``HELP_PANELS`` in
``src/novafabric/cli/help_panels.py``; this keeps the documented panels, their
order and the commands in each (in order) identical to it.
"""

from __future__ import annotations

import re
from pathlib import Path

from novafabric.cli.help_panels import HELP_PANELS

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_REFERENCE = REPO_ROOT / "docs" / "cli-reference.md"

_START = "<!-- nova-help-panels:start"
_END = "<!-- nova-help-panels:end -->"
_NAME = re.compile(r"`([a-z0-9][a-z0-9-]*)`")


def documented_panels(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """``(panel, commands)`` rows between the table markers, in document order."""
    start, end = text.find(_START), text.find(_END)
    assert 0 <= start < end, "help-panel table markers missing from docs/cli-reference.md"
    rows: list[tuple[str, tuple[str, ...]]] = []
    for line in text[start:end].splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2 or cells[0] in {"Panel", "---"} or set(cells[0]) <= {"-"}:
            continue
        rows.append((cells[0], tuple(_NAME.findall(cells[1]))))
    return rows


def test_the_parser_reads_a_table() -> None:
    """Guard the guard: an unparsed table would make the comparison vacuous."""
    sample = f"{_START} -->\n| Panel | Commands |\n|---|---|\n| A & b | `x` · `y-z` |\n{_END}"
    assert documented_panels(sample) == [("A & b", ("x", "y-z"))]


def test_documented_panels_match_the_cli() -> None:
    documented = documented_panels(CLI_REFERENCE.read_text(encoding="utf-8"))
    expected = [(title, tuple(names)) for title, names in HELP_PANELS]
    assert documented == expected, (
        "docs/cli-reference.md 'How `nova --help` groups the commands' is out of date "
        "with src/novafabric/cli/help_panels.py — same panels, same order, same commands."
    )
