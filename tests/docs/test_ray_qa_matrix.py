"""docs/integrations/ray-qa-matrix.md: every test it names exists and can be run by that name."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "integrations" / "ray-qa-matrix.md"
_CITED = re.compile(r"`(tests/[\w/]+\.py)::(test_\w+)`")


def _functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_every_row_of_a_case_table_names_a_test() -> None:
    cases = PAGE.read_text(encoding="utf-8").split("\n## Cost")[0]
    rows = [line for line in cases.splitlines() if line.startswith("| ")]
    without = [row for row in rows if not row.startswith("| Case ") and not _CITED.search(row)]
    assert len(rows) > 20
    assert without == []


def test_every_named_test_can_be_run_by_that_name() -> None:
    cited = _CITED.findall(PAGE.read_text(encoding="utf-8"))
    missing = [
        f"{file}::{name}" for file, name in cited if name not in _functions(ROOT / file)
    ]
    assert missing == []
